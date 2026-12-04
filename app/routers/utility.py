"""
FastAPI router for simulated Nigerian utility payments (/api/utilities).
All endpoints require JWT authentication and are scoped to current_user.
"""

import re
import secrets
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.security import verify_password
from app.models.user import User
from app.models.user_bank_account import UserBankAccount
from app.models.utility_purchase import UtilityPurchase
from app.services.biller_service import (
    DATA_BUNDLES,
    METER_TYPES,
    NETWORKS,
    TV_PLANS,
    biller_service,
)
from app.schemas.utility import (
    UtilityCatalogResponse,
    UtilityPurchaseItem,
    UtilityPurchaseRequest,
    UtilityPurchaseResponse,
)

router = APIRouter(prefix="/api/utilities", tags=["Utilities"])


def _to_purchase_item(row: UtilityPurchase) -> UtilityPurchaseItem:
    return UtilityPurchaseItem(
        id=row.id,
        reference=row.reference,
        user_id=row.user_id,
        account_id=row.account_id,
        type=row.type,
        provider=row.provider,
        target=row.target,
        item=row.item,
        amount=round(row.amount, 2),
        formatted_amount=f"₦{row.amount:,.2f}",
        token=row.token,
        status=row.status,
        created_at=row.created_at.isoformat() if row.created_at else None,
    )


@router.get("/catalog", response_model=UtilityCatalogResponse, summary="Get Simulated Utilities Catalog")
def get_catalog(
    current_user: User = Depends(get_current_user),
):
    """Return available networks, data bundles, TV plans, and meter types (simulated)."""
    return UtilityCatalogResponse(
        networks=NETWORKS,
        data_bundles=DATA_BUNDLES,
        tv_plans=TV_PLANS,
        meter_types=METER_TYPES,
    )


@router.post("/purchase", response_model=UtilityPurchaseResponse, summary="Purchase Utility (Simulated Biller)")
def purchase_utility(
    payload: UtilityPurchaseRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Purchase airtime, data, electricity, or cable TV using the user's PIN for authorisation.
    Simulated biller: debits the selected linked account atomically on success.
    """
    # 1. Verify user's PIN first (never log PIN)
    if not payload.pin or not verify_password(payload.pin, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid PIN. Transaction not authorised.",
        )

    util_type = (payload.type or "").strip().lower()
    if util_type not in ("airtime", "data", "electricity", "cable"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Utility type must be one of: airtime, data, electricity, cable.",
        )

    # 2. Validate type-specific fields & compute amount
    provider = ""
    target = ""
    item = ""
    amount = 0.0

    if util_type == "airtime":
        network = (payload.network or "").strip()
        if network not in NETWORKS:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid network.")
        phone = (payload.phone or "").strip()
        if not re.fullmatch(r"\d{11}", phone):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Phone number must be 11 digits.")
        if payload.amount is None or payload.amount < 50 or payload.amount > 50000:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Airtime amount must be between ₦50 and ₦50,000.")
        provider = network
        target = phone
        item = f"{network} Airtime"
        amount = round(float(payload.amount), 2)

    elif util_type == "data":
        network = (payload.network or "").strip()
        if network not in NETWORKS:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid network.")
        phone = (payload.phone or "").strip()
        if not re.fullmatch(r"\d{11}", phone):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Phone number must be 11 digits.")
        bundle = (payload.bundle or "").strip()
        if bundle not in DATA_BUNDLES:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid data bundle.")
        provider = network
        target = phone
        item = f"{network} {bundle}"
        amount = round(float(DATA_BUNDLES[bundle]), 2)

    elif util_type == "electricity":
        meter_type = (payload.meter_type or "").strip()
        if meter_type not in METER_TYPES:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Meter type must be Prepaid or Postpaid.")
        meter_number = (payload.meter_number or "").strip()
        if not re.fullmatch(r"\d{11,13}", meter_number):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Meter number must be 11 to 13 digits.")
        if payload.amount is None or payload.amount < 500 or payload.amount > 500000:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Electricity amount must be between ₦500 and ₦500,000.")
        provider = f"Electricity ({meter_type})"
        target = meter_number
        item = f"{meter_type} Power"
        amount = round(float(payload.amount), 2)

    elif util_type == "cable":
        decoder_number = (payload.decoder_number or "").strip()
        if not re.fullmatch(r"\d{10}", decoder_number):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Decoder number must be 10 digits.")
        plan = (payload.plan or "").strip()
        if plan not in TV_PLANS:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid TV plan.")
        provider = "Cable TV"
        target = decoder_number
        item = f"TV {plan}"
        amount = round(float(TV_PLANS[plan]), 2)

    # 3. Lock and validate source account ownership & balance
    acct_query = db.query(UserBankAccount).filter(
        UserBankAccount.id == payload.account_id,
        UserBankAccount.user_id == current_user.id,
        UserBankAccount.is_active == True,
    )
    if db.bind and db.bind.dialect.name != "sqlite":
        acct_query = acct_query.with_for_update()
    account = acct_query.first()

    if not account:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source bank account not found or inactive.")

    if round(account.balance, 2) < amount:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Insufficient balance in {account.bank_name}. Available: ₦{account.balance:,.2f}, Required: ₦{amount:,.2f}.",
        )

    # 4. Debit account & call simulated biller
    account.balance = round(account.balance - amount, 2)
    biller_res = biller_service.purchase(
        utility_type=util_type,
        provider=provider,
        target=target,
        item=item,
        amount=amount,
    )

    reference = f"UTL{secrets.token_hex(5).upper()}"
    purchase = UtilityPurchase(
        reference=reference,
        user_id=current_user.id,
        account_id=account.id,
        type=util_type,
        provider=provider,
        target=target,
        item=item,
        amount=amount,
        token=biller_res.get("token"),
        status="SUCCESS",
    )
    db.add(purchase)
    db.commit()
    db.refresh(purchase)
    db.refresh(account)

    return UtilityPurchaseResponse(
        success=True,
        message=f"Simulated {item} purchase of ₦{amount:,.2f} succeeded.",
        purchase=_to_purchase_item(purchase),
        remaining_balance=round(account.balance, 2),
        formatted_remaining_balance=f"₦{account.balance:,.2f}",
    )


@router.get("/history", response_model=List[UtilityPurchaseItem], summary="List Utility Purchases")
def list_utility_history(
    limit: int = Query(5, ge=1, le=50, description="Number of recent purchases to return"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return the authenticated user's recent simulated utility purchases (newest first)."""
    rows = (
        db.query(UtilityPurchase)
        .filter(UtilityPurchase.user_id == current_user.id)
        .order_by(UtilityPurchase.id.desc())
        .limit(limit)
        .all()
    )
    return [_to_purchase_item(r) for r in rows]

