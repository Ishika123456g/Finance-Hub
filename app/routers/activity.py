"""
Unified Activity & Transactions Router.
Merges live Mono bank transactions across all linked accounts with app transfers,
and provides search, account, category, and scope filtering for the Activity screen.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user
from app.models.transfer import Transfer
from app.models.user import User
from app.models.user_bank_account import UserBankAccount
from app.services.mono_service import MonoClient

router = APIRouter(prefix="/api/activity", tags=["Activity"])
transactions_router = APIRouter(prefix="/api/transactions", tags=["Activity"])


_CATEGORY_KEYWORDS = [
    ("Housing & Rent", ("rent", "landlord", "lease", "housing", "estate")),
    ("Utilities", ("dstv", "gotv", "electricity", "ikedc", "ekedc", "power", "water", "airtime", "data", "utility", "utilities", "phcn")),
    ("Health", ("hospital", "pharmacy", "clinic", "medical", "health", "medplus", "doctor")),
    ("Entertainment", ("cinema", "filmhouse", "movie", "game", "event", "ticket", "netflix", "spotify", "apple", "youtube", "prime")),
    ("Food & Groceries", ("food", "restaurant", "cafe", "kfc", "dominos", "grocery", "groceries", "supermarket", "shoprite", "chicken republic")),
    ("Transport", ("uber", "bolt", "fuel", "petrol", "flight", "airline", "transport")),
    ("Income", ("salary", "payroll", "wages", "bonus", "dividend", "refund")),
    ("Transfers", ("transfer", "nip", "trf", "p2p")),
]


def _categorize_transaction(title: str, tx_type: str, mono_category: Optional[str] = None) -> str:
    """Assign a clean display category using Mono's category or narration keywords."""
    if mono_category and isinstance(mono_category, str) and mono_category.strip():
        return mono_category.strip().replace("_", " ").title()

    text = (title or "").lower()
    for cat_name, keywords in _CATEGORY_KEYWORDS:
        if any(kw in text for kw in keywords):
            return cat_name

    if tx_type == "credit":
        return "Income"
    return "Other"


def _parse_iso_datetime(value: Optional[str]) -> Optional[datetime]:
    """Parse ISO-8601 date/datetime strings from Mono into UTC-aware datetimes."""
    if not value or not isinstance(value, str):
        return None
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _format_date_label(dt: Optional[datetime]) -> str:
    """Format a datetime into short display form like '3 Dec'."""
    if not dt:
        return "Today"
    return f"{dt.day} {dt.strftime('%b')}"


def _mask_account_number(account_number: Optional[str]) -> str:
    raw = (account_number or "").strip()
    if len(raw) >= 4:
        return f"••{raw[-4:]}"
    return f"••{raw}" if raw else "••••"


def _extract_mono_tx_list(raw_resp: Any) -> List[Dict[str, Any]]:
    """Extract transaction list from Mono v1/v2 transaction responses."""
    if not isinstance(raw_resp, dict):
        return []
    data = raw_resp.get("data")
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("transactions", "data", "items"):
            if isinstance(data.get(key), list):
                return data[key]
    for key in ("transactions", "items"):
        if isinstance(raw_resp.get(key), list):
            return raw_resp[key]
    return []


def _normalize_mono_transaction(
    tx: Dict[str, Any],
    acc: UserBankAccount,
) -> Dict[str, Any]:
    """Normalize a single Mono transaction into the unified Activity schema."""
    tx_id = str(tx.get("id") or tx.get("_id") or "")
    title = (tx.get("narration") or tx.get("description") or "Bank Transaction").strip()
    raw_type = str(tx.get("type") or "debit").lower()
    tx_type = "credit" if raw_type == "credit" else "debit"

    raw_amount = tx.get("amount", 0)
    amount = round(abs(float(raw_amount)) / 100.0, 2) if raw_amount else 0.0
    signed_amount = amount if tx_type == "credit" else -amount

    currency = tx.get("currency") or acc.currency or "NGN"
    curr_symbol = "₦" if currency == "NGN" else "$"
    sign = "+" if tx_type == "credit" else "-"
    formatted_amount = f"{sign}{curr_symbol}{amount:,.2f}"

    dt = _parse_iso_datetime(tx.get("date") or tx.get("created_at"))
    date_label = _format_date_label(dt)
    category = _categorize_transaction(title, tx_type, tx.get("category"))

    bank_name = acc.bank_name or "Bank"
    acc_type_label = (acc.account_type or "Savings").capitalize()
    masked = _mask_account_number(acc.account_number)
    subtitle = f"{bank_name} {acc_type_label} {masked} • {category} • {date_label}"

    return {
        "id": f"mono_{tx_id or hash((acc.id, title, str(dt), amount))}",
        "title": title,
        "subtitle": subtitle,
        "account_id": acc.id,
        "mono_account_id": acc.mono_account_id,
        "bank_name": bank_name,
        "masked_account_number": masked,
        "category": category,
        "type": tx_type,
        "scope": "Business" if (acc.account_type or "").lower() == "business" else "Personal",
        "amount": amount,
        "signed_amount": signed_amount,
        "currency": currency,
        "formatted_amount": formatted_amount,
        "date": date_label,
        "timestamp": dt.isoformat() if dt else "",
        "status": "completed",
        "source": "mono",
    }


def _normalize_transfer(t: Transfer) -> Dict[str, Any]:
    """Normalize a Transfer ORM row into the unified Activity schema."""
    acc = t.account
    ben_name = t.beneficiary_name or (t.beneficiary.name if t.beneficiary else (t.note or "Beneficiary"))
    title = ben_name if ben_name.lower().startswith("transfer") else f"Transfer to {ben_name}"

    amount = round(float(t.amount or 0.0), 2)
    currency = t.currency or (acc.currency if acc else "NGN") or "NGN"
    curr_symbol = "₦" if currency == "NGN" else "$"
    formatted_amount = f"-{curr_symbol}{amount:,.2f}"

    dt = t.created_at
    if dt and dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    date_label = _format_date_label(dt)
    category = _categorize_transaction(f"{title} {t.note or ''}", "debit")

    bank_name = (acc.bank_name if acc else None) or t.beneficiary_bank or "Bank"
    acc_type_label = ((acc.account_type if acc else None) or "Savings").capitalize()
    masked = _mask_account_number(acc.account_number if acc else None)
    subtitle = f"{bank_name} {acc_type_label} {masked} • {category} • {date_label}"

    return {
        "id": f"trf_{t.id}",
        "reference": t.reference,
        "title": title,
        "subtitle": subtitle,
        "account_id": t.account_id,
        "mono_account_id": acc.mono_account_id if acc else None,
        "bank_name": bank_name,
        "masked_account_number": masked,
        "category": category,
        "type": "debit",
        "scope": "Personal",
        "amount": amount,
        "signed_amount": -amount,
        "currency": currency,
        "formatted_amount": formatted_amount,
        "date": date_label,
        "timestamp": dt.isoformat() if dt else "",
        "status": t.status or "completed",
        "kind": t.kind or "person",
        "source": "transfer",
    }


def collect_user_transactions(
    db: Session,
    client: MonoClient,
    user_id: int,
    account_id: Optional[int] = None,
    limit: int = 200,
) -> tuple:
    """
    Fetch and merge Mono linked-account transactions and DB transfers for a user.
    Returns (all_accounts, target_accounts, sorted_items).
    """
    all_accounts = (
        db.query(UserBankAccount)
        .filter(UserBankAccount.user_id == user_id, UserBankAccount.is_active == True)
        .order_by(UserBankAccount.id.asc())
        .all()
    )

    if account_id is not None:
        target_accounts = [acc for acc in all_accounts if acc.id == account_id]
        if not target_accounts:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Linked account with ID {account_id} not found.",
            )
    else:
        target_accounts = all_accounts

    items: List[Dict[str, Any]] = []

    for acc in target_accounts:
        if not acc.mono_account_id or acc.mono_account_id.startswith("sandbox_"):
            continue
        try:
            raw_resp = client.get_transactions(acc.mono_account_id, limit=limit)
            for tx in _extract_mono_tx_list(raw_resp):
                items.append(_normalize_mono_transaction(tx, acc))
        except Exception:
            continue

    transfers_query = db.query(Transfer).filter(Transfer.user_id == user_id)
    if account_id is not None:
        transfers_query = transfers_query.filter(Transfer.account_id == account_id)
    for t in transfers_query.order_by(Transfer.id.desc()).limit(limit).all():
        items.append(_normalize_transfer(t))

    items.sort(key=lambda x: x.get("timestamp") or "", reverse=True)
    return all_accounts, target_accounts, items


@router.get("", response_model=Dict[str, Any], summary="Get Unified Activity Feed")
@transactions_router.get("", response_model=Dict[str, Any], summary="Get Unified Transactions Feed")
def get_activity_feed(
    search: Optional[str] = Query(None, description="Search by merchant, narration, or category"),
    account_id: Optional[int] = Query(None, description="Filter by linked account ID (omit for All accounts)"),
    category: Optional[str] = Query(None, description="Filter by category (omit or 'all' for All categories)"),
    show: str = Query("Personal", description="Scope filter: Personal, Business, or All"),
    limit: int = Query(50, ge=1, le=200, description="Maximum transactions to return"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    client: MonoClient = Depends(MonoClient),
):
    """
    Merge transactions across all of the authenticated user's linked Mono accounts
    plus app transfers, with support for search, account, category, and scope filters.
    """
    all_accounts, _, items = collect_user_transactions(
        db=db,
        client=client,
        user_id=current_user.id,
        account_id=account_id,
        limit=limit,
    )

    available_accounts = [
        {
            "id": acc.id,
            "mono_account_id": acc.mono_account_id,
            "bank_name": acc.bank_name or "Bank",
            "masked_account_number": _mask_account_number(acc.account_number),
            "label": f"{acc.bank_name or 'Bank'} {_mask_account_number(acc.account_number)}",
        }
        for acc in all_accounts
    ]

    available_categories = sorted({item["category"] for item in items if item.get("category")})

    # 3. Apply filters
    show_norm = (show or "Personal").strip().lower()
    if show_norm not in ("all", ""):
        items = [i for i in items if i.get("scope", "Personal").lower() == show_norm]

    if category and category.strip().lower() not in ("all", "all categories", ""):
        cat_norm = category.strip().lower()
        items = [i for i in items if (i.get("category") or "").lower() == cat_norm]

    if search and search.strip():
        q = search.strip().lower()
        items = [
            i for i in items
            if q in (i.get("title") or "").lower()
            or q in (i.get("category") or "").lower()
            or q in (i.get("bank_name") or "").lower()
            or q in (i.get("subtitle") or "").lower()
        ]

    items = items[:limit]

    return {
        "status": "success",
        "total_count": len(items),
        "accounts": available_accounts,
        "categories": available_categories,
        "transactions": items,
    }

