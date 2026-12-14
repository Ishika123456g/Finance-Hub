"""
FastAPI router providing payment, simulated bank authorisation lifecycle,
name verification, risk nudges, and beneficiary management endpoints.
All endpoints require JWT authentication and are strictly scoped to current_user.
"""

from datetime import datetime, timedelta, timezone
import re
import secrets
import uuid
from typing import Any, Dict, List, Optional, Tuple
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_user
from app.models.user import User
from app.models.user_bank_account import UserBankAccount
from app.models.beneficiary import Beneficiary
from app.models.transfer import Transfer
from app.services.lookup_service import lookup_service, name_match
from app.services.risk_service import assess_risk
from app.schemas.payment import (
    AccountSummary,
    BankSessionInfo,
    BeneficiaryCreate,
    BeneficiaryDeleteResponse,
    BeneficiaryResponse,
    PayeeSummary,
    PaymentActionResponse,
    PaymentAuthoriseRequest,
    PaymentInitiateRequest,
    PaymentInitiateResponse,
    PaymentRecordResponse,
    PaymentReviewRequest,
    PaymentReviewResponse,
    RiskAssessmentResponse,
    SendMoneyRequest,
    SendMoneyResponse,
    TransferItemResponse,
    TransferListResponse,
    VerifyAccountRequest,
    VerifyAccountResponse,
)

router = APIRouter(prefix="/api/payments", tags=["Payments"])

AUTH_EXPIRATION_MINUTES = 10


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _extract_initials(name: Optional[str]) -> str:
    """Helper to extract up to 2 uppercase initials from a name."""
    if not name:
        return "B"
    parts = name.strip().split()
    if len(parts) >= 2:
        return f"{parts[0][0]}{parts[1][0]}".upper()
    return name[:2].upper()


def _generate_mh_reference() -> str:
    """Generate unique reference 'MH' + 10 uppercase hex chars."""
    return f"MH{secrets.token_hex(5).upper()}"


def _verify_account_or_400(account_number: str, intended_name: str) -> str:
    """Validate 10-digit account number and require simulated name match, else raise 400."""
    acct = (account_number or "").strip()
    if not re.fullmatch(r"\d{10}", acct):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Account number must be exactly 10 digits.",
        )
    registered_name = lookup_service.lookup(acct)
    if not registered_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Simulated lookup: Account could not be verified. Do not continue until confirmed another way.",
        )
    if not name_match(registered_name, intended_name):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Simulated lookup: Name mismatch (registered name is '{registered_name}').",
        )
    return registered_name


def _expire_stale_payments(db: Session, user_id: int) -> None:
    """Lazily mark the user's AWAITING_AUTH payments older than expires_at as EXPIRED."""
    now = _utcnow()
    pending = (
        db.query(Transfer)
        .filter(
            Transfer.user_id == user_id,
            Transfer.status == "AWAITING_AUTH",
            Transfer.expires_at.isnot(None),
        )
        .all()
    )
    changed = False
    for t in pending:
        exp = _as_utc(t.expires_at)
        if exp and now > exp:
            t.status = "EXPIRED"
            t.reason = "Not authorised in time"
            changed = True
    if changed:
        db.commit()


def _to_payment_record(t: Transfer) -> PaymentRecordResponse:
    """Serialize a Transfer ORM row into PaymentRecordResponse."""
    acc = t.account
    dest = t.dest_account
    ben = t.beneficiary

    if t.kind == "own" and dest:
        ben_name = dest.account_name or dest.bank_name or "Own Account"
        ben_bank = dest.bank_name or "Bank"
        ben_acct = dest.account_number or "••••"
    else:
        ben_name = t.beneficiary_name or (ben.name if ben else "Beneficiary")
        ben_bank = t.beneficiary_bank or (ben.bank_name if ben else "Bank")
        ben_acct = t.beneficiary_account or (ben.account_number if ben else "••••")

    return PaymentRecordResponse(
        id=t.id,
        reference=t.reference,
        user_id=t.user_id,
        kind=t.kind or "person",
        account_id=t.account_id,
        dest_account_id=t.dest_account_id,
        from_account_name=acc.account_name if acc else "Linked Account",
        from_bank_name=acc.bank_name if acc else "Bank",
        from_account_number=acc.account_number if acc else None,
        beneficiary_id=t.beneficiary_id,
        beneficiary_name=ben_name,
        beneficiary_bank=ben_bank,
        beneficiary_account=ben_acct,
        amount=round(t.amount, 2),
        currency=t.currency or "NGN",
        currency_symbol="₦" if (t.currency or "NGN") == "NGN" else "$",
        formatted_amount=f"₦{t.amount:,.2f}",
        note=t.note,
        status=t.status,
        tries=t.tries or 0,
        reason=t.reason,
        can_resume=(t.status == "AWAITING_AUTH"),
        expires_at=_as_utc(t.expires_at).isoformat() if t.expires_at else None,
        created_at=_as_utc(t.created_at).isoformat() if t.created_at else None,
        updated_at=_as_utc(t.updated_at).isoformat() if t.updated_at else None,
    )


def _validate_payment_input(
    db: Session,
    user: User,
    payload: PaymentReviewRequest,
) -> Tuple[UserBankAccount, Optional[UserBankAccount], Optional[Beneficiary], PayeeSummary, Dict[str, Any]]:
    """
    Shared validation for /review and /initiate.
    Returns (source_account, dest_account, beneficiary, payee_summary, risk_dict).
    """
    amount = round(float(payload.amount), 2)
    if amount < 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Amount must be at least ₦1.00.",
        )

    kind = (payload.kind or "person").strip().lower()
    if kind not in ("person", "own"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Transfer kind must be 'person' or 'own'.",
        )

    source_account = (
        db.query(UserBankAccount)
        .filter(
            UserBankAccount.id == payload.from_account_id,
            UserBankAccount.user_id == user.id,
            UserBankAccount.is_active == True,
        )
        .first()
    )
    if not source_account:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source bank account with ID {payload.from_account_id} not found or inactive.",
        )

    if round(source_account.balance, 2) < amount:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Insufficient balance in {source_account.bank_name}. Available: ₦{source_account.balance:,.2f}, Required: ₦{amount:,.2f}.",
        )

    dest_account: Optional[UserBankAccount] = None
    beneficiary: Optional[Beneficiary] = None

    if kind == "own":
        active_accounts_count = (
            db.query(UserBankAccount)
            .filter(UserBankAccount.user_id == user.id, UserBankAccount.is_active == True)
            .count()
        )
        if active_accounts_count < 2:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="At least 2 active linked accounts are required for an own-account transfer.",
            )
        if not payload.dest_account_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="dest_account_id is required for own-account transfers.",
            )
        if payload.dest_account_id == source_account.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Source and destination accounts cannot be the same.",
            )
        dest_account = (
            db.query(UserBankAccount)
            .filter(
                UserBankAccount.id == payload.dest_account_id,
                UserBankAccount.user_id == user.id,
                UserBankAccount.is_active == True,
            )
            .first()
        )
        if not dest_account:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Destination bank account with ID {payload.dest_account_id} not found or inactive.",
            )
        payee = PayeeSummary(
            kind="own",
            name=dest_account.account_name or dest_account.bank_name or "Own Account",
            bank_name=dest_account.bank_name or "Bank",
            account_number=dest_account.account_number,
            dest_account_id=dest_account.id,
        )
        risk = {"level": "none", "warnings": []}
        return source_account, dest_account, None, payee, risk

    # Person-to-person transfer
    if payload.beneficiary_id:
        beneficiary = (
            db.query(Beneficiary)
            .filter(
                Beneficiary.id == payload.beneficiary_id,
                Beneficiary.user_id == user.id,
                Beneficiary.is_active == True,
            )
            .first()
        )
        if not beneficiary:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Beneficiary with ID {payload.beneficiary_id} not found.",
            )
        payee = PayeeSummary(
            kind="person",
            name=beneficiary.name,
            bank_name=beneficiary.bank_name,
            account_number=beneficiary.account_number,
            beneficiary_id=beneficiary.id,
        )
        risk = assess_risk(amount=amount, is_new_beneficiary=False, urgent=payload.urgent)
        return source_account, None, beneficiary, payee, risk

    # New beneficiary
    if not payload.beneficiary_name or not payload.beneficiary_account:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Must provide beneficiary_id or new beneficiary_name and beneficiary_account.",
        )
    acct_num = payload.beneficiary_account.strip()
    _verify_account_or_400(acct_num, payload.beneficiary_name)
    payee = PayeeSummary(
        kind="person",
        name=payload.beneficiary_name.strip(),
        bank_name=(payload.beneficiary_bank or "Nigerian Bank").strip(),
        account_number=acct_num,
    )
    risk = assess_risk(amount=amount, is_new_beneficiary=True, urgent=payload.urgent)
    return source_account, None, None, payee, risk


# ---------------------------------------------------------------------------
# 1. Beneficiaries Endpoints
# ---------------------------------------------------------------------------
@router.get("/beneficiaries", response_model=List[BeneficiaryResponse], summary="List Beneficiaries")
def list_beneficiaries(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Fetch all active saved beneficiaries/payees for the authenticated user."""
    items = (
        db.query(Beneficiary)
        .filter(
            Beneficiary.user_id == current_user.id,
            Beneficiary.is_active == True,
        )
        .order_by(Beneficiary.id.asc())
        .all()
    )

    results = []
    for b in items:
        resp = BeneficiaryResponse.model_validate(b)
        resp.initials = _extract_initials(b.name)
        results.append(resp)
    return results


@router.post("/verify-account", response_model=VerifyAccountResponse, summary="Verify Account Name (Simulated Mono Lookup)")
def verify_account(
    payload: VerifyAccountRequest,
    current_user: User = Depends(get_current_user),
):
    """
    Simulated account name lookup (replaces Mono Lookup in demo).
    Checks that account_number is 10 digits and compares intended name against directory.
    """
    acct = (payload.account_number or "").strip()
    if not re.fullmatch(r"\d{10}", acct):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Account number must be exactly 10 digits.",
        )

    registered_name = lookup_service.lookup(acct, bank_code=payload.bank_code)
    if not registered_name:
        return VerifyAccountResponse(
            account_number=acct,
            registered_name=None,
            match=False,
            message="Simulated lookup: Account not found. Do not continue until you have confirmed the account details another way.",
        )

    is_match = name_match(registered_name, payload.name)
    if is_match:
        msg = "Simulated lookup: Account name matched."
    else:
        msg = (
            f"Simulated lookup: Account name '{registered_name}' does not match '{payload.name.strip()}'. "
            "Do not continue until confirmed."
        )

    return VerifyAccountResponse(
        account_number=acct,
        registered_name=registered_name,
        match=is_match,
        message=msg,
    )


@router.post("/beneficiaries", response_model=BeneficiaryResponse, summary="Add Beneficiary")
def add_beneficiary(
    payload: BeneficiaryCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Save a new verified beneficiary / payee (bank name, account number, full name)."""
    acct = payload.account_number.strip()
    _verify_account_or_400(acct, payload.name)

    duplicate = (
        db.query(Beneficiary)
        .filter(
            Beneficiary.user_id == current_user.id,
            Beneficiary.account_number == acct,
            Beneficiary.is_active == True,
        )
        .first()
    )
    if duplicate:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An active beneficiary with this account number already exists.",
        )

    beneficiary = Beneficiary(
        user_id=current_user.id,
        name=payload.name.strip(),
        bank_name=payload.bank_name.strip(),
        bank_code=payload.bank_code,
        account_number=acct,
        verified=True,
        is_active=True,
    )
    db.add(beneficiary)
    db.commit()
    db.refresh(beneficiary)

    resp = BeneficiaryResponse.model_validate(beneficiary)
    resp.initials = _extract_initials(beneficiary.name)
    return resp


@router.delete("/beneficiaries/{beneficiary_id}", response_model=BeneficiaryDeleteResponse, summary="Soft Delete Beneficiary")
def delete_beneficiary(
    beneficiary_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Soft delete an active beneficiary owned by the current user."""
    beneficiary = (
        db.query(Beneficiary)
        .filter(
            Beneficiary.id == beneficiary_id,
            Beneficiary.user_id == current_user.id,
            Beneficiary.is_active == True,
        )
        .first()
    )
    if not beneficiary:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Beneficiary not found.",
        )

    beneficiary.is_active = False
    db.commit()
    return BeneficiaryDeleteResponse(
        success=True,
        message="Beneficiary removed.",
        id=beneficiary_id,
    )


# ---------------------------------------------------------------------------
# 2. Risk Review & Two-Step Simulated Bank Authorisation Lifecycle
# ---------------------------------------------------------------------------
@router.post("/review", response_model=PaymentReviewResponse, summary="Review Payment & Risk Nudges")
def review_payment(
    payload: PaymentReviewRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Validate accounts/beneficiary/balance and compute simulated risk nudges and fee
    without creating any payment record or debiting balance.
    """
    source_account, _, _, payee, risk = _validate_payment_input(db, current_user, payload)
    amount = round(float(payload.amount), 2)

    return PaymentReviewResponse(
        risk=RiskAssessmentResponse(**risk),
        fee=round(float(settings.DEMO_TRANSFER_FEE), 2),
        from_account=AccountSummary(
            id=source_account.id,
            bank_name=source_account.bank_name or "Bank",
            account_number=source_account.account_number,
            account_name=source_account.account_name,
            balance=round(source_account.balance, 2),
            currency=source_account.currency or "NGN",
        ),
        to=payee,
        amount=amount,
    )


@router.post("/initiate", response_model=PaymentInitiateResponse, summary="Initiate Payment (Simulated Bank Session)")
def initiate_payment(
    payload: PaymentInitiateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Create an AWAITING_AUTH payment and return a simulated bank authorisation session.
    Does NOT deduct balance until /authorise succeeds.
    Rejects duplicate AWAITING_AUTH payments created in the last 10 minutes (409).
    """
    source_account, dest_account, beneficiary, payee, risk = _validate_payment_input(db, current_user, payload)
    amount = round(float(payload.amount), 2)
    now = _utcnow()
    cutoff = now - timedelta(minutes=AUTH_EXPIRATION_MINUTES)

    # Duplicate check among active AWAITING_AUTH payments
    recent_pending = (
        db.query(Transfer)
        .filter(
            Transfer.user_id == current_user.id,
            Transfer.account_id == source_account.id,
            Transfer.kind == payee.kind,
            Transfer.amount == amount,
            Transfer.status == "AWAITING_AUTH",
        )
        .all()
    )
    for p in recent_pending:
        p_created = _as_utc(p.created_at)
        if p_created and p_created < cutoff:
            continue
        if payee.kind == "own" and p.dest_account_id == (dest_account.id if dest_account else None):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"A matching payment ({p.reference}) is already awaiting authorisation.",
            )
        if payee.kind == "person":
            same_ben_id = beneficiary and p.beneficiary_id == beneficiary.id
            same_acct = payee.account_number and p.beneficiary_account == payee.account_number
            if same_ben_id or same_acct:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"A matching payment ({p.reference}) is already awaiting authorisation.",
                )

    expires_at = now + timedelta(minutes=AUTH_EXPIRATION_MINUTES)
    narration = (payload.narration or payload.note or "").strip() or None
    reference = _generate_mh_reference()

    transfer = Transfer(
        reference=reference,
        user_id=current_user.id,
        account_id=source_account.id,
        dest_account_id=dest_account.id if dest_account else None,
        beneficiary_id=beneficiary.id if beneficiary else None,
        kind=payee.kind,
        beneficiary_name=payee.name,
        beneficiary_bank=payee.bank_name,
        beneficiary_account=payee.account_number,
        save_beneficiary=bool(payload.save_beneficiary and payee.kind == "person"),
        amount=amount,
        currency=source_account.currency or "NGN",
        note=narration,
        status="AWAITING_AUTH",
        tries=0,
        expires_at=expires_at,
    )
    db.add(transfer)
    db.commit()
    db.refresh(transfer)

    bank_name = source_account.bank_name or "Simulated Bank"
    return PaymentInitiateResponse(
        success=True,
        message=f"Simulated bank session created for {reference}. Authorise with 6-digit code.",
        payment=_to_payment_record(transfer),
        bank_session=BankSessionInfo(
            bank_name=bank_name,
            authorise_url_hint=f"/api/payments/{reference}/authorise",
            expires_at=expires_at.isoformat(),
            simulated=True,
        ),
        risk=RiskAssessmentResponse(**risk),
    )


@router.post("/{reference}/authorise", response_model=PaymentActionResponse, summary="Authorise Payment (Simulated Bank Code)")
def authorise_payment(
    reference: str,
    payload: PaymentAuthoriseRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Simulated bank authorisation step:
    - Code '000000' simulates an incorrect bank code (3 tries -> DECLINED).
    - Any other 6-digit code authorises and atomically moves funds.
    """
    transfer = (
        db.query(Transfer)
        .filter(Transfer.reference == reference, Transfer.user_id == current_user.id)
        .first()
    )
    if not transfer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found.")

    if transfer.status != "AWAITING_AUTH":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Payment cannot be authorised from status '{transfer.status}'.",
        )

    now = _utcnow()
    exp = _as_utc(transfer.expires_at)
    if exp and now > exp:
        transfer.status = "EXPIRED"
        transfer.reason = "Session expired"
        db.commit()
        db.refresh(transfer)
        return PaymentActionResponse(
            success=False,
            message="Simulated bank session expired.",
            status=transfer.status,
            payment=_to_payment_record(transfer),
        )

    code = (payload.code or "").strip()
    if not re.fullmatch(r"\d{6}", code):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Authorisation code must be exactly 6 digits.",
        )

    if code == "000000":
        transfer.tries = (transfer.tries or 0) + 1
        if transfer.tries >= 3:
            transfer.status = "DECLINED"
            transfer.reason = "Too many incorrect codes"
            db.commit()
            db.refresh(transfer)
            return PaymentActionResponse(
                success=False,
                message="Simulated bank declined payment: Too many incorrect codes.",
                status=transfer.status,
                payment=_to_payment_record(transfer),
            )
        db.commit()
        attempts_left = 3 - transfer.tries
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Simulated incorrect authorisation code. {attempts_left} attempt(s) left.",
        )

    # Lock source account row where supported (PostgreSQL)
    acct_query = db.query(UserBankAccount).filter(
        UserBankAccount.id == transfer.account_id,
        UserBankAccount.user_id == current_user.id,
        UserBankAccount.is_active == True,
    )
    if db.bind and db.bind.dialect.name != "sqlite":
        acct_query = acct_query.with_for_update()
    source_account = acct_query.first()

    if not source_account:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source account not found or inactive.")

    if round(source_account.balance, 2) < round(transfer.amount, 2):
        transfer.status = "DECLINED"
        transfer.reason = "Insufficient funds"
        db.commit()
        db.refresh(transfer)
        return PaymentActionResponse(
            success=False,
            message="Simulated bank declined payment: Insufficient funds.",
            status=transfer.status,
            payment=_to_payment_record(transfer),
            remaining_balance=round(source_account.balance, 2),
            formatted_remaining_balance=f"₦{source_account.balance:,.2f}",
        )

    # Execute atomic balance movement
    source_account.balance = round(source_account.balance - transfer.amount, 2)

    if transfer.kind == "own" and transfer.dest_account_id:
        dest_query = db.query(UserBankAccount).filter(
            UserBankAccount.id == transfer.dest_account_id,
            UserBankAccount.user_id == current_user.id,
            UserBankAccount.is_active == True,
        )
        if db.bind and db.bind.dialect.name != "sqlite":
            dest_query = dest_query.with_for_update()
        dest_account = dest_query.first()
        if not dest_account:
            db.rollback()
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Destination account not found or inactive.")
        dest_account.balance = round(dest_account.balance + transfer.amount, 2)

    if transfer.kind == "person" and transfer.save_beneficiary and not transfer.beneficiary_id:
        existing_ben = (
            db.query(Beneficiary)
            .filter(
                Beneficiary.user_id == current_user.id,
                Beneficiary.account_number == transfer.beneficiary_account,
                Beneficiary.is_active == True,
            )
            .first()
        )
        if existing_ben:
            transfer.beneficiary_id = existing_ben.id
        else:
            new_ben = Beneficiary(
                user_id=current_user.id,
                name=transfer.beneficiary_name or "Beneficiary",
                bank_name=transfer.beneficiary_bank or "Nigerian Bank",
                account_number=transfer.beneficiary_account or "0000000000",
                verified=True,
                is_active=True,
            )
            db.add(new_ben)
            db.flush()
            transfer.beneficiary_id = new_ben.id

    transfer.status = "AUTHORISED"
    db.commit()
    db.refresh(transfer)
    db.refresh(source_account)

    return PaymentActionResponse(
        success=True,
        message=f"Simulated payment {transfer.reference} of ₦{transfer.amount:,.2f} authorised successfully.",
        status=transfer.status,
        payment=_to_payment_record(transfer),
        remaining_balance=round(source_account.balance, 2),
        formatted_remaining_balance=f"₦{source_account.balance:,.2f}",
    )


@router.post("/{reference}/decline", response_model=PaymentActionResponse, summary="Decline Payment at Bank")
def decline_payment(
    reference: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Mark an AWAITING_AUTH payment as DECLINED ('Declined at the bank')."""
    transfer = (
        db.query(Transfer)
        .filter(Transfer.reference == reference, Transfer.user_id == current_user.id)
        .first()
    )
    if not transfer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found.")
    if transfer.status != "AWAITING_AUTH":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Payment cannot be declined from status '{transfer.status}'.",
        )

    transfer.status = "DECLINED"
    transfer.reason = "Declined at the bank"
    db.commit()
    db.refresh(transfer)

    return PaymentActionResponse(
        success=True,
        message="Simulated payment declined at the bank.",
        status=transfer.status,
        payment=_to_payment_record(transfer),
    )


@router.post("/{reference}/cancel", response_model=PaymentActionResponse, summary="Cancel Payment Before Authorisation")
def cancel_payment(
    reference: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Mark an AWAITING_AUTH payment as CANCELLED ('Cancelled before authorisation')."""
    transfer = (
        db.query(Transfer)
        .filter(Transfer.reference == reference, Transfer.user_id == current_user.id)
        .first()
    )
    if not transfer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found.")
    if transfer.status != "AWAITING_AUTH":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Payment cannot be cancelled from status '{transfer.status}'.",
        )

    transfer.status = "CANCELLED"
    transfer.reason = "Cancelled before authorisation"
    db.commit()
    db.refresh(transfer)

    return PaymentActionResponse(
        success=True,
        message="Simulated payment cancelled before authorisation.",
        status=transfer.status,
        payment=_to_payment_record(transfer),
    )


# ---------------------------------------------------------------------------
# 3. Legacy Send & Transfer History Endpoints
# ---------------------------------------------------------------------------
@router.post(
    "/send",
    response_model=SendMoneyResponse,
    summary="Send Money (Deprecated - use /initiate + /authorise)",
    deprecated=True,
)
def send_money(
    payload: SendMoneyRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    DEPRECATED: New clients must use POST /api/payments/initiate + POST /api/payments/{reference}/authorise.
    Executes a one-step simulated money transfer for backward compatibility.
    """
    account = (
        db.query(UserBankAccount)
        .filter(
            UserBankAccount.id == payload.from_account_id,
            UserBankAccount.user_id == current_user.id,
            UserBankAccount.is_active == True,
        )
        .first()
    )
    if not account:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source bank account with ID {payload.from_account_id} not found or inactive for user {current_user.id}.",
        )

    if account.balance < payload.amount:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Insufficient balance in {account.bank_name}. Available: ₦{account.balance:,.2f}, Required: ₦{payload.amount:,.2f}.",
        )

    beneficiary = None
    if payload.beneficiary_id:
        beneficiary = (
            db.query(Beneficiary)
            .filter(
                Beneficiary.id == payload.beneficiary_id,
                Beneficiary.user_id == current_user.id,
                Beneficiary.is_active == True,
            )
            .first()
        )
        if not beneficiary:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Beneficiary with ID {payload.beneficiary_id} not found.",
            )
        ben_name = beneficiary.name
        ben_bank = beneficiary.bank_name
        ben_account = beneficiary.account_number
    elif payload.beneficiary_name:
        ben_name = payload.beneficiary_name.strip()
        ben_bank = (payload.beneficiary_bank or "Bank").strip()
        ben_account = (payload.beneficiary_account or "0000000000").strip()

        if payload.save_beneficiary:
            _verify_account_or_400(ben_account, ben_name)
            beneficiary = Beneficiary(
                user_id=current_user.id,
                name=ben_name,
                bank_name=ben_bank,
                account_number=ben_account,
                verified=True,
                is_active=True,
            )
            db.add(beneficiary)
            db.flush()
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Must provide either beneficiary_id or beneficiary_name.",
        )

    account.balance = round(account.balance - payload.amount, 2)
    reference = f"TRF-{uuid.uuid4().hex[:10].upper()}"
    transfer = Transfer(
        reference=reference,
        user_id=current_user.id,
        account_id=account.id,
        beneficiary_id=beneficiary.id if beneficiary else None,
        kind="person",
        beneficiary_name=ben_name,
        beneficiary_bank=ben_bank,
        beneficiary_account=ben_account,
        amount=round(payload.amount, 2),
        currency=account.currency or "NGN",
        note=payload.note.strip() if payload.note else None,
        status="completed",
    )
    db.add(transfer)
    db.commit()
    db.refresh(transfer)
    db.refresh(account)

    item = TransferItemResponse(
        id=transfer.id,
        reference=transfer.reference,
        user_id=current_user.id,
        account_id=account.id,
        from_account_name=account.account_name or "Linked Account",
        from_bank_name=account.bank_name or "Bank",
        from_account_number=account.account_number,
        beneficiary_id=transfer.beneficiary_id,
        beneficiary_name=ben_name,
        beneficiary_bank=ben_bank,
        beneficiary_account=ben_account,
        amount=transfer.amount,
        currency=transfer.currency,
        currency_symbol="₦" if transfer.currency == "NGN" else "$",
        formatted_amount=f"₦{transfer.amount:,.2f}",
        note=transfer.note,
        status=transfer.status,
        created_at=transfer.created_at.isoformat() if transfer.created_at else None,
    )

    return SendMoneyResponse(
        success=True,
        message=f"Simulated transfer of ₦{transfer.amount:,.2f} to {ben_name} completed successfully.",
        transfer=item,
        remaining_balance=account.balance,
        formatted_remaining_balance=f"₦{account.balance:,.2f}",
    )


@router.get("/transfers", response_model=TransferListResponse, summary="List Transfer History")
def list_transfers(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Fetch history of simulated transfers for the authenticated user.
    total_sent_amount sums AUTHORISED (and legacy 'completed') person payments.
    """
    _expire_stale_payments(db, current_user.id)

    transfers = (
        db.query(Transfer)
        .filter(Transfer.user_id == current_user.id)
        .order_by(Transfer.id.desc())
        .all()
    )

    total_sent = sum(
        t.amount
        for t in transfers
        if (t.kind or "person") == "person" and t.status in ("AUTHORISED", "completed")
    )
    items = []

    for t in transfers:
        rec = _to_payment_record(t)
        items.append(
            TransferItemResponse(
                id=rec.id,
                reference=rec.reference,
                user_id=rec.user_id,
                account_id=rec.account_id,
                from_account_name=rec.from_account_name,
                from_bank_name=rec.from_bank_name,
                from_account_number=rec.from_account_number,
                beneficiary_id=rec.beneficiary_id,
                beneficiary_name=rec.beneficiary_name,
                beneficiary_bank=rec.beneficiary_bank,
                beneficiary_account=rec.beneficiary_account,
                amount=rec.amount,
                currency=rec.currency,
                currency_symbol=rec.currency_symbol,
                formatted_amount=rec.formatted_amount,
                note=rec.note,
                status=rec.status,
                created_at=rec.created_at,
            )
        )

    return TransferListResponse(
        status="success",
        total_transfers=len(items),
        total_sent_amount=round(total_sent, 2),
        formatted_total_sent=f"₦{total_sent:,.2f}",
        transfers=items,
    )


@router.get("", response_model=List[PaymentRecordResponse], summary="List Payments")
def list_payments(
    status_filter: Optional[str] = Query(None, alias="status", description="Optional status filter"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    List the authenticated user's payments (newest first).
    Lazily marks expired AWAITING_AUTH payments as EXPIRED.
    """
    _expire_stale_payments(db, current_user.id)

    query = db.query(Transfer).filter(Transfer.user_id == current_user.id)
    if status_filter:
        query = query.filter(Transfer.status == status_filter.strip())

    rows = query.order_by(Transfer.id.desc()).all()
    return [_to_payment_record(t) for t in rows]


@router.get("/{reference}", response_model=PaymentRecordResponse, summary="Get Payment by Reference")
def get_payment(
    reference: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Fetch a single payment by reference for the authenticated user.
    Lazily marks expired AWAITING_AUTH payments as EXPIRED.
    """
    _expire_stale_payments(db, current_user.id)

    transfer = (
        db.query(Transfer)
        .filter(Transfer.reference == reference, Transfer.user_id == current_user.id)
        .first()
    )
    if not transfer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found.")

    return _to_payment_record(transfer)
