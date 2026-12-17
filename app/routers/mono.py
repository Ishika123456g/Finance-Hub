"""
Mono (Sandbox / Live) Open Banking Router.
Handles:
1. Public key distribution for Mobile & Web Mono Connect widgets.
2. Token exchange (auth code -> permanent account_id).
3. Automatic database persistence into PostgreSQL (`user_bank_accounts` table).
4. User Dashboard APIs (fetching all linked accounts, combined balance).
5. Real-time balance and transaction synchronization.
"""

import hmac
import re
import uuid
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import Session
import httpx

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_user
from app.models.consent import Consent
from app.models.user import User
from app.models.user_bank_account import UserBankAccount
from app.models.transfer import Transfer
from app.services.mono_service import MonoClient
 
router = APIRouter(prefix="/api/mono", tags=["Mono (Sandbox)"])
accounts_router = APIRouter(prefix="/api/accounts", tags=["Accounts"])


# ---------------------------------------------------------------------------
# Request & Response Schemas
# ---------------------------------------------------------------------------
class PublicKeyResponse(BaseModel): 
    public_key: str
    environment: str = "sandbox"


class ExchangeCodeRequest(BaseModel):
    code: str
    user_id: Optional[int] = None
    customer_id: Optional[int] = None


class ManualLinkRequest(BaseModel):
    bank_name: str = "Guaranty Trust Bank (GTBank)"
    account_number: str = "0123456789"
    account_name: Optional[str] = None
    balance: Optional[float] = None
    currency: str = "NGN"
    account_type: str = "savings"
 

class LinkRequest(BaseModel):
    name: str
    email: EmailStr
    redirect_url: str = "https://828consultltd.com"


class MonoInitiateRequest(BaseModel):
    redirect_url: str = "https://828consultltd.com/mono-callback"


class DirectPayInitiateRequest(BaseModel):
    amount: float
    description: str = "FinanceHub Payment"
    reference: Optional[str] = None
    redirect_url: str = "https://828consultltd.com/payment-callback"
    account_id: Optional[str] = None
    user_id: Optional[int] = None


DEFAULT_DEMO_BALANCES: Dict[str, float] = {
    "gtb": 450000.00,
    "guaranty": 450000.00,
    "access": 125000.00,
    "fbn": 320000.00,
    "first": 320000.00,
    "zenith": 780000.00,
    "uba": 210000.00,
    "stanbic": 95000.00,
}


def _extract_mono_account_fields(raw_data: Any) -> Dict[str, Any]:
    """
    Normalize Mono v1/v2 account payloads (handles both `data.account` and `account` wrappers,
    plus snake_case `account_number`/`bank_code` and camelCase `accountNumber`/`bankCode`).
    """
    if not isinstance(raw_data, dict):
        return {}
    inner = raw_data.get("data") if isinstance(raw_data.get("data"), dict) else raw_data
    acc = inner.get("account") if isinstance(inner.get("account"), dict) else inner
    if not isinstance(acc, dict):
        return {}

    institution = acc.get("institution") if isinstance(acc.get("institution"), dict) else {}
    raw_bal = acc.get("balance")
    balance = float(raw_bal) / 100.0 if raw_bal is not None else None

    return {
        "account_name": acc.get("name") or acc.get("account_name"),
        "account_number": acc.get("account_number") or acc.get("accountNumber"),
        "bank_name": institution.get("name") or acc.get("bank_name"),
        "bank_code": institution.get("bank_code") or institution.get("bankCode") or acc.get("bank_code"),
        "account_type": acc.get("type") or acc.get("account_type") or "savings",
        "currency": acc.get("currency") or "NGN",
        "balance": balance,
        "bvn": acc.get("bvn"),
    }


def _normalize_bank_name(name: Optional[str]) -> str:
    """Normalize bank name for duplicate comparison by removing common suffixes and punctuation."""
    if not name:
        return ""
    cleaned = name.lower()
    for token in ["(gtbank)", "(uba)", "(fbn)", "bank", "of", "nigeria", "mfb", "plc", "limited", "(", ")", "-", " "]:
        cleaned = cleaned.replace(token, "")
    return cleaned.strip()


def get_demo_balance_for_bank(bank_name: Optional[str]) -> float:
    """Return a realistic demo balance for simulated accounts."""
    key = _normalize_bank_name(bank_name)
    for k, val in DEFAULT_DEMO_BALANCES.items():
        if k in key:
            return val
    return 150000.00


def _is_same_bank(bank1: Optional[str], bank2: Optional[str]) -> bool:
    """Check if two bank name strings refer to the same banking institution."""
    if not bank1 or not bank2:
        return False
    b1_raw = bank1.strip().lower()
    b2_raw = bank2.strip().lower()
    if b1_raw == b2_raw:
        return True
    if b1_raw in b2_raw or b2_raw in b1_raw: 
        return True
    norm1 = _normalize_bank_name(bank1)
    norm2 = _normalize_bank_name(bank2)
    if norm1 and norm2 and (norm1 in norm2 or norm2 in norm1 or norm1 == norm2):
        return True
    return False
 

# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@router.get("/public-key", response_model=Dict[str, Any])
def get_public_key():
    """
    Return the Mono public key to initialize Mono Connect in Android or Web.
    """
    return {
        "public_key": settings.MONO_PUBLIC_KEY,
        "environment": "sandbox" if settings.MONO_PUBLIC_KEY.startswith("test_") else "live",
    }


@router.post("/initiate", response_model=Dict[str, Any])
def initiate_mono_connect(
    payload: Optional[MonoInitiateRequest] = None,
    current_user: User = Depends(get_current_user),
    client: MonoClient = Depends(MonoClient),
):
    """
    Initiate a Mono Connect session for the authenticated user via POST /v2/accounts/initiate.
    Returns `mono_url` and session metadata for WebView / browser linking.
    """
    redirect_url = payload.redirect_url if payload else "https://828consultltd.com/mono-callback"
    customer_name = current_user.full_name or (
        current_user.email.split("@")[0] if current_user.email else f"User {current_user.id}"
    )
    customer_email = current_user.email or f"user{current_user.id}@828consultltd.com"
    ref = f"fh_u{current_user.id}_{uuid.uuid4().hex[:8]}"

    try:
        resp = client.initiate_connect(
            name=customer_name,
            email=customer_email,
            redirect_url=redirect_url,
            ref=ref,
        )
        data = resp.get("data", resp) if isinstance(resp, dict) else {}
        return {
            "status": "success",
            "mono_url": data.get("mono_url") or resp.get("mono_url"),
            "session_id": data.get("id") or resp.get("id"),
            "ref": ref,
            "public_key": settings.MONO_PUBLIC_KEY,
            "raw": resp,
        }
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Mono initiate error: {exc.response.text}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to initiate Mono Connect: {str(exc)}",
        )


@router.post("/auth", response_model=Dict[str, Any])
@router.post("/exchange-token", response_model=Dict[str, Any])
def exchange_auth_code(
    payload: ExchangeCodeRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    client: MonoClient = Depends(MonoClient),
):
    """
    1. Exchange the temporary authorization `code` from Mono widget for a permanent `account_id`.   
    2. Fetch real-time account details and balance from Mono.
    3. Persist the linked bank account into the PostgreSQL `user_bank_accounts` table.
    """
    # 1. Exchange code with Mono server
    try:
        result = client.exchange_token(payload.code)
        account_id = result.get("id") or result.get("account_id")
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Mono API error: {exc.response.text}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to exchange token with Mono: {str(exc)}",
        )

    if not account_id:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Mono did not return a valid account_id.",
        )

    # 2. Fetch live account details from Mono
    acc_data = {}
    try:
        acc_data = client.get_account(account_id)
    except Exception:
        pass

    parsed = _extract_mono_account_fields(acc_data)
    account_name = parsed.get("account_name")
    account_number = parsed.get("account_number")
    bank_name = parsed.get("bank_name")
    bank_code = parsed.get("bank_code")
    account_type = parsed.get("account_type") or "savings"
    currency = parsed.get("currency") or "NGN"
    balance = parsed.get("balance") if parsed.get("balance") is not None else 0.0
    bvn = parsed.get("bvn")

    # 3. Use authenticated user from JWT token
    user = current_user

    saved_account = None
    if user:
        # Check if user already linked this bank or account
        existing_user_accounts = (
            db.query(UserBankAccount)
            .filter(UserBankAccount.user_id == user.id, UserBankAccount.is_active == True)
            .all()
        )
        for acc in existing_user_accounts:
            if _is_same_bank(acc.bank_name, bank_name) or (account_number and acc.account_number == account_number):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"You are already linked this bank ({acc.bank_name or bank_name}).",
                )

        # Check if already exists for this mono_account_id
        existing = db.query(UserBankAccount).filter(
            UserBankAccount.mono_account_id == account_id
        ).first()

        if existing:
            existing.user_id = user.id
            existing.account_name = account_name or existing.account_name
            existing.account_number = account_number or existing.account_number
            existing.bank_name = bank_name or existing.bank_name
            existing.bank_code = bank_code or existing.bank_code
            existing.balance = balance
            existing.currency = currency
            existing.is_active = True
            db.commit() 
            db.refresh(existing)
            saved_account = existing
        else:
            new_acc = UserBankAccount(
                user_id=user.id,
                mono_account_id=account_id,
                account_name=account_name or user.full_name,
                account_number=account_number,
                bank_name=bank_name,
                bank_code=bank_code,
                account_type=account_type or "savings",
                currency=currency or "NGN",
                balance=balance,
                bvn=bvn,
                is_active=True,
            )
            db.add(new_acc)
            db.commit()
            db.refresh(new_acc)
            saved_account = new_acc

    return {
        "status": "success", 
        "account_id": account_id,
        "saved_to_db": bool(saved_account), 
        "db_record": {
            "id": saved_account.id if saved_account else None,
            "user_id": saved_account.user_id if saved_account else None,
            "bank_name": saved_account.bank_name if saved_account else bank_name,
            "account_number": saved_account.account_number if saved_account else account_number,
            "balance": saved_account.balance if saved_account else balance,
            "currency": saved_account.currency if saved_account else currency,
        } if saved_account else None,
        "raw": result,
    }


@router.get("/latest-user", response_model=Dict[str, Any])
def get_latest_registered_user(db: Session = Depends(get_db)):
    """Return the most recently registered user for testing and WebView fallback."""
    user = db.query(User).order_by(User.id.desc()).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No users found.")
    return {
        "user_id": user.id, 
        "full_name": user.full_name,
        "email": user.email,
    }


@router.get("/users/{user_id}/accounts", response_model=Dict[str, Any]) 
def get_user_linked_bank_accounts(
    user_id: int,
    db: Session = Depends(get_db),
):
    """
    Fetch all linked bank accounts for a specific user (e.g. Rahul) from PostgreSQL.
    Computes total combined balance for the user's dashboard.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User with ID {user_id} not found.",
        )

    accounts = (
        db.query(UserBankAccount)
        .filter(UserBankAccount.user_id == user_id, UserBankAccount.is_active == True)
        .all()
    )

    total_balance = sum(acc.balance for acc in accounts)
    primary_currency = accounts[0].currency if accounts else "NGN"

    # Query transfer history for user to compute spend this month & recent transactions
    transfers = (
        db.query(Transfer)
        .filter(Transfer.user_id == user_id)
        .order_by(Transfer.id.desc())
        .all()
    )

    total_transfers = sum(t.amount for t in transfers)
    spend_this_month = round(total_transfers, 2)
    formatted_spend_this_month = f"₦{spend_this_month:,.2f}"

    recent_transactions = []
    for t in transfers:
        ben_name = t.beneficiary.name if t.beneficiary else (t.note or "Beneficiary")
        bank_name = t.account.bank_name if t.account else "Bank"
        date_str = t.created_at.strftime("%d %b") if t.created_at else "Today"
        display_title = ben_name if ben_name.lower().startswith("transfer") else f"Transfer to {ben_name}"

        recent_transactions.append({
            "id": t.id,
            "reference": t.reference,
            "title": display_title,
            "description": t.note or display_title,
            "beneficiary_name": ben_name,
            "account_name": t.account.account_name if t.account else "Linked Account",
            "bank_name": bank_name,
            "account_meta": f"{bank_name} • {date_str}",
            "date": date_str,
            "created_at": t.created_at.isoformat() if t.created_at else None,
            "amount": -round(t.amount, 2),
            "positive_amount": round(t.amount, 2),
            "currency": t.currency or "NGN",
            "formatted_amount": f"-₦{t.amount:,.2f}",
            "status": t.status or "completed",
        })

    return {
        "user_id": user.id,
        "user_name": user.full_name,
        "email": user.email,
        "total_balance": round(total_balance, 2),
        "currency": primary_currency,
        "accounts_count": len(accounts),
        "accounts": [
            {
                "id": acc.id,
                "mono_account_id": acc.mono_account_id,
                "bank_name": acc.bank_name,
                "bank_code": acc.bank_code,
                "account_number": acc.account_number,
                "account_name": acc.account_name,
                "account_type": acc.account_type,
                "balance": acc.balance,
                "currency": acc.currency,
                "created_at": acc.created_at.isoformat() if acc.created_at else None,
            }
            for acc in accounts
        ],
        "spend_this_month": spend_this_month,
        "open_disputes": 0,
        "recent_transactions": recent_transactions,
    }


@router.get("/linked-accounts", response_model=Dict[str, Any], summary="List All Linked User Accounts")
def list_all_linked_user_accounts(
    user_id: Optional[int] = Query(None, description="Optional user ID to filter accounts for a specific user"),
    db: Session = Depends(get_db),
):
    """
    Single API for all linked user account list.
    Powers the Mobile 'Linked accounts' screen and Dashboard cards.
    - If user_id is provided, returns all linked accounts for that user.
    - If user_id is omitted, returns all linked user accounts across the system.
    - Formats balances, currency symbol (₦), initials, and masked account numbers (••6789).
    """

    query = db.query(UserBankAccount).filter(UserBankAccount.is_active == True)
    target_user = None

    if user_id is not None:
        target_user = db.query(User).filter(User.id == user_id).first()
        if not target_user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User with ID {user_id} not found.",
            )
        query = query.filter(UserBankAccount.user_id == user_id)

    accounts = query.order_by(UserBankAccount.id.asc()).all()
    total_balance = sum(acc.balance for acc in accounts)
    primary_currency = accounts[0].currency if accounts else "NGN"

    formatted_accounts = []
    for acc in accounts:
        user_obj = acc.user or (db.query(User).filter(User.id == acc.user_id).first() if acc.user_id else None)
        holder_name = acc.account_name or (user_obj.full_name if user_obj else "Rahul Kumar")
        name_parts = holder_name.strip().split()
        initials = "".join([part[0] for part in name_parts[:2]]).upper() if name_parts else "RK"

        raw_num = acc.account_number or ""
        last4 = raw_num[-4:] if len(raw_num) >= 4 else raw_num
        masked_num = f"••{last4}" if last4 else "••••"

        curr_symbol = "₦" if acc.currency == "NGN" else "$"
        formatted_bal = f"{curr_symbol}{acc.balance:,.2f}"

        formatted_accounts.append({
            "id": acc.id,
            "user_id": acc.user_id,
            "account_holder": holder_name,
            "initials": initials,
            "bank_name": acc.bank_name,
            "bank_code": acc.bank_code,
            "account_type": acc.account_type or "savings",
            "account_number": acc.account_number,
            "masked_account_number": masked_num,
            "last4": last4,
            "balance": acc.balance,
            "currency": acc.currency,
            "currency_symbol": curr_symbol,
            "formatted_balance": formatted_bal,
            "mono_account_id": acc.mono_account_id,
            "status": "Healthy",
            "is_active": acc.is_active,
            "created_at": acc.created_at.isoformat() if acc.created_at else None,
        })

    # Query transfer history
    transfers_query = db.query(Transfer)
    if target_user:
        transfers_query = transfers_query.filter(Transfer.user_id == target_user.id)
    transfers = transfers_query.order_by(Transfer.id.desc()).all()

    total_transfers = sum(t.amount for t in transfers)
    spend_this_month = round(total_transfers, 2)
    formatted_spend_this_month = f"₦{spend_this_month:,.2f}"

    recent_transactions = []
    for t in transfers:
        ben_name = t.beneficiary.name if t.beneficiary else (t.note or "Beneficiary")
        bank_name = t.account.bank_name if t.account else "Bank"
        date_str = t.created_at.strftime("%d %b") if t.created_at else "Today"
        display_title = ben_name if ben_name.lower().startswith("transfer") else f"Transfer to {ben_name}"

        recent_transactions.append({
            "id": t.id,
            "reference": t.reference,
            "title": display_title,
            "description": t.note or display_title,
            "beneficiary_name": ben_name,
            "account_name": t.account.account_name if t.account else "Linked Account",
            "bank_name": bank_name,
            "account_meta": f"{bank_name} • {date_str}",
            "date": date_str,
            "created_at": t.created_at.isoformat() if t.created_at else None,
            "amount": -round(t.amount, 2),
            "positive_amount": round(t.amount, 2),
            "currency": t.currency or "NGN",
            "formatted_amount": f"-₦{t.amount:,.2f}",
            "status": t.status or "completed",
        })
    
    response_data: Dict[str, Any] = {
        "status": "success",
        "total_accounts": len(formatted_accounts), 
        "total_combined_balance": round(total_balance, 2),
        "formatted_total_balance": f"₦{total_balance:,.2f}",
        "currency": primary_currency,
        "accounts": formatted_accounts,
        "spend_this_month": spend_this_month,
        "open_disputes": 0,
        "recent_transactions": recent_transactions,
    }

    if target_user:
        response_data["user_id"] = target_user.id
        response_data["user_name"] = target_user.full_name
        response_data["email"] = target_user.email

    return response_data


@router.post("/users/{user_id}/link-account", response_model=Dict[str, Any])
def link_account_directly(
    user_id: int,
    payload: ManualLinkRequest,
    db: Session = Depends(get_db),
):
    """
    Helper endpoint for sandbox testing:
    Directly attach a bank account (e.g. GTBank) to a user in PostgreSQL.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User with ID {user_id} not found.",
        )

    # 1. Prevent duplicate bank linking: check if user already linked this bank
    existing_user_accounts = (
        db.query(UserBankAccount)
        .filter(UserBankAccount.user_id == user.id, UserBankAccount.is_active == True)
        .all()
    )
    for acc in existing_user_accounts:
        if _is_same_bank(acc.bank_name, payload.bank_name) or (
            payload.account_number and acc.account_number == payload.account_number
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"You are already linked this bank ({acc.bank_name or payload.bank_name}).",
            )

    # 2. Also check if user already has this institution associated
    for inst in user.institutions:
        if _is_same_bank(inst.name, payload.bank_name):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"You are already linked this bank ({inst.name or payload.bank_name}).",
            )

    import uuid
    generated_mono_id = f"sandbox_{uuid.uuid4().hex[:16]}" 

    initial_balance = (
        payload.balance
        if payload.balance is not None and payload.balance > 0
        else get_demo_balance_for_bank(payload.bank_name)
    )

    new_acc = UserBankAccount(
        user_id=user.id,
        mono_account_id=generated_mono_id,
        account_name=payload.account_name or user.full_name or "Account Holder",
        account_number=payload.account_number,
        bank_name=payload.bank_name,
        bank_code="058", 
        account_type=payload.account_type,
        currency=payload.currency,
        balance=initial_balance,
        is_active=True,
    )
    db.add(new_acc)

    # Also associate matching institution in user_institution table
    from app.models.institution import Institution
    inst = db.query(Institution).filter(
        Institution.name.ilike(f"%{payload.bank_name[:6]}%")
    ).first()
    if inst and inst not in user.institutions:
        user.institutions.append(inst)

    db.commit()
    db.refresh(new_acc)


    return {
        "status": "success",
        "message": f"Bank account linked to {user.full_name} successfully.",
        "account": {
            "id": new_acc.id,
            "mono_account_id": new_acc.mono_account_id,
            "bank_name": new_acc.bank_name,
            "account_number": new_acc.account_number,
            "balance": new_acc.balance,
            "currency": new_acc.currency,
        },
    }


@router.delete("/accounts/{account_id}", response_model=Dict[str, Any])
def unlink_bank_account(
    account_id: str,
    db: Session = Depends(get_db),
    client: MonoClient = Depends(MonoClient),
):
    """
    Unlink / deactivate a bank account on Mono and remove it from PostgreSQL.
    Also marks any corresponding Consent record as Withdrawn.
    """
    if account_id.isdigit():
        acc = db.query(UserBankAccount).filter(UserBankAccount.id == int(account_id)).first()
    else:
        acc = db.query(UserBankAccount).filter(UserBankAccount.mono_account_id == account_id).first()

    if not acc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bank account not found.",
        )

    mono_unlinked = False
    if acc.mono_account_id and not acc.mono_account_id.startswith("sandbox_"):
        try:
            client.unlink_account(acc.mono_account_id)
            mono_unlinked = True
        except httpx.HTTPStatusError as exc:
            # Proceed with local cleanup if Mono already unlinked (404)
            if exc.response.status_code != status.HTTP_404_NOT_FOUND:
                raise HTTPException(
                    status_code=exc.response.status_code,
                    detail=f"Mono unlink error: {exc.response.text}",
                )
        except Exception:
            pass

    # Mark matching consent as Withdrawn before deleting the bank account row
    consent_code = f"CNS-{10000 + acc.user_id}-{acc.id}"
    consent = db.query(Consent).filter(Consent.consent_code == consent_code).first()
    if consent:
        consent.status = "Withdrawn"

    db.delete(acc)
    db.commit()
    return {
        "status": "success",
        "message": "Bank account unlinked successfully.",
        "mono_unlinked": mono_unlinked,
    }


@router.get("/accounts/{account_id}", response_model=Dict[str, Any])
@router.get("/account/{account_id}", response_model=Dict[str, Any])
def get_account_details(
    account_id: str,
    db: Session = Depends(get_db), 
    client: MonoClient = Depends(MonoClient),
):
    """
    Retrieve live bank account details and real-time balance using the Mono Account ID.
    If available in PostgreSQL, updates the balance in the database.
    """
    try:
        data = client.get_account(account_id)
        # Update balance in DB if record exists
        acc_rec = db.query(UserBankAccount).filter(UserBankAccount.mono_account_id == account_id).first()
        if acc_rec:
            acc_info = data.get("account", data) if isinstance(data, dict) else {}
            raw_bal = acc_info.get("balance")
            if raw_bal is not None:
                acc_rec.balance = float(raw_bal) / 100.0
                db.commit()
        return data
    except httpx.HTTPStatusError as exc:
        # Fallback to local DB record if Mono sandbox returns 404
        acc_rec = db.query(UserBankAccount).filter(UserBankAccount.mono_account_id == account_id).first()
        if acc_rec:
            return {
                "account": {
                    "id": acc_rec.mono_account_id,
                    "name": acc_rec.account_name,
                    "accountNumber": acc_rec.account_number,
                    "balance": int(acc_rec.balance * 100),
                    "currency": acc_rec.currency,
                    "type": acc_rec.account_type,
                    "institution": {"name": acc_rec.bank_name, "bankCode": acc_rec.bank_code},
                }
            }
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Mono API error: {exc.response.text}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to retrieve account details: {str(exc)}",
        )


@router.get("/accounts/{account_id}/transactions", response_model=Dict[str, Any])
def get_account_transactions(
    account_id: str,
    limit: int = Query(20, ge=1, le=100),
    client: MonoClient = Depends(MonoClient),
):
    """
    Retrieve real-time transaction history from the user's linked bank account.
    """
    try:
        return client.get_transactions(account_id, limit=limit)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Mono API error: {exc.response.text}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to retrieve transactions: {str(exc)}",
        )


@router.get("/accounts/{account_id}/identity", response_model=Dict[str, Any])
def get_account_identity(
    account_id: str,
    client: MonoClient = Depends(MonoClient),
):
    """
    Retrieve customer identity verified by the bank (KYC details, BVN, address).
    """
    try:
        return client.get_identity(account_id)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Mono API error: {exc.response.text}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to retrieve identity: {str(exc)}",
        )


@router.post("/link", response_model=Dict[str, Any])
def create_mono_link(
    payload: LinkRequest,
    client: MonoClient = Depends(MonoClient),
):
    """
    Initiate a Mono Connect link session for web/mobile.
    """
    try:
        return client.create_link(
            name=payload.name,
            email=payload.email,
            redirect_url=payload.redirect_url,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        )


@router.post("/accounts/{account_id}/sync", response_model=Dict[str, Any])
def sync_mono_account(
    account_id: str,
    db: Session = Depends(get_db),
    client: MonoClient = Depends(MonoClient),
):
    """
    Trigger a manual Mono data sync and refresh the stored account balance.
    """
    try:
        sync_resp = client.sync_account(account_id)
        acc_data = client.get_account(account_id)
        acc_rec = db.query(UserBankAccount).filter(UserBankAccount.mono_account_id == account_id).first()
        if acc_rec:
            acc_info = acc_data.get("account", acc_data) if isinstance(acc_data, dict) else {}
            raw_bal = acc_info.get("balance")
            if raw_bal is not None:
                acc_rec.balance = float(raw_bal) / 100.0
                db.commit()
        return {"status": "success", "sync": sync_resp, "account": acc_data}
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Mono sync error: {exc.response.text}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to sync Mono account: {str(exc)}",
        )


@router.post("/accounts/{account_id}/reauthorise", response_model=Dict[str, Any])
def reauthorise_mono_account(
    account_id: str,
    client: MonoClient = Depends(MonoClient),
):
    """
    Generate a reauthorisation token for an expired or reauth-required Mono account.
    """
    try:
        return client.reauthorise_account(account_id)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Mono reauthorise error: {exc.response.text}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to request reauthorisation: {str(exc)}",
        )


@router.post("/directpay/initiate", response_model=Dict[str, Any])
def initiate_mono_directpay(
    payload: DirectPayInitiateRequest,
    db: Session = Depends(get_db),
    client: MonoClient = Depends(MonoClient),
):
    """
    Initiate a Mono Sandbox DirectPay payment session and return the payment link/reference.
    """
    if payload.amount <= 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Amount must be greater than 0.")

    user = db.query(User).filter(User.id == payload.user_id).first() if payload.user_id else db.query(User).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    import uuid
    ref = payload.reference or f"MDP-{uuid.uuid4().hex[:10].upper()}"
    amount_kobo = int(round(payload.amount * 100))
    customer = {
        "name": user.full_name or "FinanceHub Customer",
        "email": user.email or "customer@828consultltd.com",
    }

    try:
        resp = client.initiate_directpay(
            amount_kobo=amount_kobo,
            reference=ref,
            description=payload.description,
            redirect_url=payload.redirect_url,
            customer=customer,
            account_id=payload.account_id,
        )
        return {"status": "success", "reference": ref, "mono": resp}
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Mono DirectPay error: {exc.response.text}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to initiate DirectPay: {str(exc)}",
        )


@router.get("/directpay/verify/{reference}", response_model=Dict[str, Any])
def verify_mono_directpay(
    reference: str,
    client: MonoClient = Depends(MonoClient),
):
    """
    Verify the status of a Mono DirectPay transaction by reference.
    """
    try:
        return client.verify_directpay(reference)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Mono DirectPay verify error: {exc.response.text}",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to verify DirectPay: {str(exc)}",
        )


@router.post("/webhook", response_model=Dict[str, Any])
async def mono_webhook(
    request: Request,
    db: Session = Depends(get_db),
    client: MonoClient = Depends(MonoClient),
    mono_webhook_secret: Optional[str] = Header(None, alias="mono-webhook-secret"),
):
    """
    Receive and process Mono Sandbox/Live webhook events.
    Handles account_connected, account_updated, reauthorisation_required, account_unlinked, and DirectPay events.
    """
    if settings.MONO_WEBHOOK_SECRET:
        if not mono_webhook_secret or not hmac.compare_digest(
            mono_webhook_secret, settings.MONO_WEBHOOK_SECRET
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Mono webhook secret.",
            )

    payload = await request.json()
    event = payload.get("event", "")
    data = payload.get("data", {}) if isinstance(payload.get("data"), dict) else {}

    account_info = data.get("account", {}) if isinstance(data.get("account"), dict) else {}
    mono_account_id = account_info.get("_id") or account_info.get("id") or data.get("id")

    if event == "mono.events.account_connected" and mono_account_id:
        meta = data.get("meta", {}) if isinstance(data.get("meta"), dict) else {}
        ref = str(meta.get("ref") or "")
        match = re.match(r"^fh_u(\d+)_", ref)
        target_user_id = int(match.group(1)) if match else None
        user = db.query(User).filter(User.id == target_user_id).first() if target_user_id else None

        if user:
            parsed = _extract_mono_account_fields(account_info)
            try:
                fetched = client.get_account(mono_account_id)
                fetched_parsed = _extract_mono_account_fields(fetched)
                for k, v in fetched_parsed.items():
                    if v is not None:
                        parsed[k] = v
            except Exception:
                pass

            balance = parsed.get("balance") if parsed.get("balance") is not None else 0.0
            existing = db.query(UserBankAccount).filter(
                UserBankAccount.mono_account_id == mono_account_id
            ).first()
            if existing:
                existing.user_id = user.id
                existing.account_name = parsed.get("account_name") or existing.account_name
                existing.account_number = parsed.get("account_number") or existing.account_number
                existing.bank_name = parsed.get("bank_name") or existing.bank_name
                existing.bank_code = parsed.get("bank_code") or existing.bank_code
                existing.balance = balance
                existing.currency = parsed.get("currency") or existing.currency or "NGN"
                existing.is_active = True
            else:
                db.add(UserBankAccount(
                    user_id=user.id,
                    mono_account_id=mono_account_id,
                    account_name=parsed.get("account_name") or user.full_name,
                    account_number=parsed.get("account_number"),
                    bank_name=parsed.get("bank_name"),
                    bank_code=parsed.get("bank_code"),
                    account_type=parsed.get("account_type") or "savings",
                    currency=parsed.get("currency") or "NGN",
                    balance=balance,
                    bvn=parsed.get("bvn"),
                    is_active=True,
                ))
            db.commit()

    elif event == "mono.events.account_updated" and mono_account_id:
        acc_rec = db.query(UserBankAccount).filter(UserBankAccount.mono_account_id == mono_account_id).first()
        if acc_rec:
            parsed = _extract_mono_account_fields(account_info)
            if not parsed.get("bank_name") or not parsed.get("account_number"):
                try:
                    fetched_parsed = _extract_mono_account_fields(client.get_account(mono_account_id))
                    for k, v in fetched_parsed.items():
                        if v is not None and not parsed.get(k):
                            parsed[k] = v
                except Exception:
                    pass
            if parsed.get("balance") is not None:
                acc_rec.balance = parsed["balance"]
            if parsed.get("bank_name") and not acc_rec.bank_name:
                acc_rec.bank_name = parsed["bank_name"]
            if parsed.get("bank_code") and not acc_rec.bank_code:
                acc_rec.bank_code = parsed["bank_code"]
            if parsed.get("account_number") and not acc_rec.account_number:
                acc_rec.account_number = parsed["account_number"]
            if parsed.get("account_name") and not acc_rec.account_name:
                acc_rec.account_name = parsed["account_name"]
            db.commit()

    elif event == "mono.events.reauthorisation_required" and mono_account_id:
        acc_rec = db.query(UserBankAccount).filter(UserBankAccount.mono_account_id == mono_account_id).first()
        if acc_rec:
            consent_code = f"CNS-{10000 + acc_rec.user_id}-{acc_rec.id}"
            consent = db.query(Consent).filter(Consent.consent_code == consent_code).first()
            if consent:
                consent.status = "Expiring"
                db.commit()

    elif event == "mono.events.account_unlinked" and mono_account_id:
        acc_rec = db.query(UserBankAccount).filter(UserBankAccount.mono_account_id == mono_account_id).first()
        if acc_rec:
            acc_rec.is_active = False
            consent_code = f"CNS-{10000 + acc_rec.user_id}-{acc_rec.id}"
            consent = db.query(Consent).filter(Consent.consent_code == consent_code).first()
            if consent:
                consent.status = "Withdrawn"
            db.commit()

    elif event in ("mono.events.directpay.payment_successful", "mono.events.directpay.payment_failed"):
        ref = data.get("reference")
        if ref:
            transfer = db.query(Transfer).filter(Transfer.reference == ref).first()
            if transfer:
                transfer.status = "SUCCESS" if event.endswith("payment_successful") else "FAILED"
                db.commit()

    return {"status": "received", "event": event}


@accounts_router.get("", response_model=Dict[str, Any], summary="List Authenticated User Accounts")
def list_my_accounts(
    refresh: bool = Query(False, description="Pull live balances from Mono /v2/accounts/{id} and update DB cache"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    client: MonoClient = Depends(MonoClient),
):
    """
    Authenticated endpoint for the Home screen.
    Returns only the logged-in user's active linked bank accounts and total balance from DB cache.
    Pass `?refresh=true` on pull-to-refresh to sync live balances from Mono.
    """
    accounts = (
        db.query(UserBankAccount)
        .filter(UserBankAccount.user_id == current_user.id, UserBankAccount.is_active == True)
        .order_by(UserBankAccount.id.asc())
        .all()
    )

    updated = False
    for acc in accounts:
        needs_backfill = not acc.bank_name or not acc.account_number
        if not (refresh or needs_backfill):
            continue
        if not acc.mono_account_id or acc.mono_account_id.startswith("sandbox_"):
            continue
        try:
            acc_data = client.get_account(acc.mono_account_id)
            parsed = _extract_mono_account_fields(acc_data)
            if parsed.get("balance") is not None and refresh:
                acc.balance = parsed["balance"]
                updated = True
            if parsed.get("bank_name") and not acc.bank_name:
                acc.bank_name = parsed["bank_name"]
                updated = True
            if parsed.get("bank_code") and not acc.bank_code:
                acc.bank_code = parsed["bank_code"]
                updated = True
            if parsed.get("account_number") and not acc.account_number:
                acc.account_number = parsed["account_number"]
                updated = True
            if parsed.get("account_name") and not acc.account_name:
                acc.account_name = parsed["account_name"]
                updated = True
        except Exception:
            pass
    if updated:
        db.commit()

    total_balance = sum((acc.balance or 0.0) for acc in accounts)
    primary_currency = accounts[0].currency if accounts else "NGN"

    formatted_accounts = []
    for acc in accounts:
        holder_name = acc.account_name or current_user.full_name or "Bank Customer"
        name_parts = holder_name.strip().split()
        initials = "".join([part[0] for part in name_parts[:2]]).upper() if name_parts else "FH"

        raw_num = acc.account_number or ""
        last4 = raw_num[-4:] if len(raw_num) >= 4 else raw_num
        masked_num = f"••{last4}" if last4 else "••••"

        curr_symbol = "₦" if (acc.currency or "NGN") == "NGN" else "$"
        bal = acc.balance or 0.0

        formatted_accounts.append({
            "id": acc.id,
            "from_account_id": acc.id,
            "user_id": acc.user_id,
            "account_holder": holder_name,
            "account_name": acc.account_name,
            "initials": initials,
            "bank_name": acc.bank_name,
            "bank_code": acc.bank_code,
            "account_type": acc.account_type or "savings",
            "account_number": acc.account_number,
            "masked_account_number": masked_num,
            "last4": last4,
            "balance": bal,
            "currency": acc.currency or "NGN",
            "currency_symbol": curr_symbol,
            "formatted_balance": f"{curr_symbol}{bal:,.2f}",
            "mono_account_id": acc.mono_account_id,
            "status": "Healthy",
            "is_active": acc.is_active,
            "created_at": acc.created_at.isoformat() if acc.created_at else None,
        })

    transfers = (
        db.query(Transfer)
        .filter(Transfer.user_id == current_user.id)
        .order_by(Transfer.id.desc())
        .all()
    )
    spend_this_month = round(sum(t.amount for t in transfers), 2)
    recent_transactions = []
    for t in transfers:
        ben_name = t.beneficiary_name or (t.beneficiary.name if t.beneficiary else (t.note or "Beneficiary"))
        bank_name = t.beneficiary_bank or (t.account.bank_name if t.account else "Bank")
        date_str = t.created_at.strftime("%d %b") if t.created_at else "Today"
        display_title = ben_name if ben_name.lower().startswith("transfer") else f"Transfer to {ben_name}"
        recent_transactions.append({
            "id": t.id,
            "reference": t.reference,
            "title": display_title,
            "description": t.note or display_title,
            "beneficiary_name": ben_name,
            "account_name": t.account.account_name if t.account else "Linked Account",
            "bank_name": bank_name,
            "account_meta": f"{bank_name} • {date_str}",
            "date": date_str,
            "created_at": t.created_at.isoformat() if t.created_at else None,
            "amount": -round(t.amount, 2),
            "positive_amount": round(t.amount, 2),
            "currency": t.currency or "NGN",
            "formatted_amount": f"-₦{t.amount:,.2f}",
            "status": t.status or "completed",
        })

    from app.routers.insights import compute_insights_data
    insights_data = compute_insights_data(
        db=db,
        client=client,
        user_id=current_user.id,
        months=6,
    )

    return {
        "status": "success",
        "user_id": current_user.id,
        "total_accounts": len(formatted_accounts),
        "accounts_count": len(formatted_accounts),
        "total_combined_balance": round(total_balance, 2),
        "total_balance": round(total_balance, 2),
        "formatted_total_balance": f"₦{total_balance:,.2f}",
        "currency": primary_currency,
        "accounts": formatted_accounts,
        "spend_this_month": spend_this_month,
        "formatted_spend_this_month": f"₦{spend_this_month:,.2f}",
        "open_disputes": 0,
        "recent_transactions": recent_transactions,
        "spending_by_category": insights_data["spending_mix"]["categories"],
        "spending_mix": insights_data["spending_mix"],
        "spend_trend": insights_data["spend_trend"],
        "insights_summary": insights_data["summary"],
    }
