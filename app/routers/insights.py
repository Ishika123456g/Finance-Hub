"""
Financial Insights Router.
Computes monthly spending mix by category, saved amount, 6-month spend trend,
and summary notes for the authenticated user.
"""

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user
from app.models.user import User
from app.routers.activity import _parse_iso_datetime, collect_user_transactions
from app.services.mono_service import MonoClient

router = APIRouter(prefix="/api/insights", tags=["Insights"])


def _last_n_months(now: datetime, count: int) -> List[Tuple[int, int, str]]:
    """Return [(year, month, short_label), ...] for the last `count` months oldest-first."""
    result: List[Tuple[int, int, str]] = []
    y, m = now.year, now.month
    for _ in range(count):
        dt = datetime(y, m, 1, tzinfo=timezone.utc)
        label = "Sept" if m == 9 else dt.strftime("%b")
        result.append((y, m, label))
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    result.reverse()
    return result


def compute_insights_data(
    db: Session,
    client: MonoClient,
    user_id: int,
    months: int = 6,
    account_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Compute Spending Mix (this month), Saved This Month, N-month Spend Trend,
    and Summary Notes from the user's linked Mono accounts and DB transfers.
    """
    all_accounts, _, items = collect_user_transactions(
        db=db,
        client=client,
        user_id=user_id,
        account_id=account_id,
        limit=200,
    )

    now = datetime.now(timezone.utc)
    cur_ym = (now.year, now.month)

    month_spending_by_cat: Dict[str, float] = defaultdict(float)
    total_spending = 0.0
    saved_this_month = 0.0
    monthly_totals: Dict[Tuple[int, int], float] = defaultdict(float)

    for item in items:
        dt = _parse_iso_datetime(item.get("timestamp"))
        if not dt:
            continue
        ym = (dt.year, dt.month)
        amount = float(item.get("amount") or 0.0)
        tx_type = item.get("type")
        is_own_transfer = item.get("source") == "transfer" and item.get("kind") == "own"
        cat = item.get("category") or "Other"

        if is_own_transfer:
            if ym == cur_ym:
                saved_this_month += amount
            continue

        if tx_type == "debit":
            monthly_totals[ym] += amount
            if ym == cur_ym:
                total_spending += amount
                month_spending_by_cat[cat] += amount

    total_spending = round(total_spending, 2)
    saved_this_month = round(saved_this_month, 2)

    # Build sorted category breakdown for this month
    categories_list: List[Dict[str, Any]] = []
    for cat_name, cat_amt in sorted(month_spending_by_cat.items(), key=lambda x: x[1], reverse=True):
        amt = round(cat_amt, 2)
        pct = int(round((amt / total_spending) * 100)) if total_spending > 0 else 0
        ratio = round(amt / total_spending, 4) if total_spending > 0 else 0.0
        categories_list.append({
            "name": cat_name,
            "amount": amt,
            "formatted_amount": f"₦{amt:,.2f}",
            "percentage": pct,
            "ratio": ratio,
        })

    # Build N-month spend trend
    month_slots = _last_n_months(now, months)
    max_month_amt = max((monthly_totals.get((y, m), 0.0) for y, m, _ in month_slots), default=0.0)
    spend_trend: List[Dict[str, Any]] = []
    for y, m, label in month_slots:
        amt = round(monthly_totals.get((y, m), 0.0), 2)
        ratio = round(amt / max_month_amt, 4) if max_month_amt > 0 else 0.0
        spend_trend.append({
            "year": y,
            "month": label,
            "amount": amt,
            "formatted_amount": f"₦{amt:,.2f}",
            "ratio": ratio,
        })

    largest_cat = categories_list[0] if categories_list else None
    largest_category_text = (
        f"{largest_cat['name']} ({largest_cat['percentage']}%)" if largest_cat else "None (0%)"
    )
    linked_accounts_count = len(all_accounts)
    open_disputes = 0

    notes = [
        f"Largest category: {largest_category_text}.",
        f"Linked accounts: {linked_accounts_count} • Open disputes: {open_disputes}",
    ]

    return {
        "status": "success",
        "currency": "NGN",
        "spending_mix": {
            "period": "this month",
            "total_spending": total_spending,
            "formatted_total_spending": f"₦{total_spending:,.2f}",
            "saved_this_month": saved_this_month,
            "formatted_saved_this_month": f"₦{saved_this_month:,.2f}",
            "categories": categories_list,
        },
        "spend_trend": {
            "months_count": months,
            "items": spend_trend,
        },
        "summary": {
            "largest_category": largest_cat["name"] if largest_cat else None,
            "largest_category_percentage": largest_cat["percentage"] if largest_cat else 0,
            "largest_category_label": largest_category_text,
            "linked_accounts_count": linked_accounts_count,
            "open_disputes": open_disputes,
            "notes": notes,
        },
    }


@router.get("", response_model=Dict[str, Any], summary="Get Financial Insights")
def get_insights(
    months: int = Query(6, ge=1, le=12, description="Number of months for spend trend"),
    account_id: Optional[int] = Query(None, description="Optional linked account ID filter"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    client: MonoClient = Depends(MonoClient),
):
    """
    Compute Spending Mix (this month), Saved This Month, 6-month Spend Trend,
    and Summary Notes from the user's linked Mono accounts and DB transfers.
    """
    return compute_insights_data(
        db=db,
        client=client,
        user_id=current_user.id,
        months=months,
        account_id=account_id,
    )

