"""
Simulated risk assessment service for outbound person-to-person payments.
Evaluates transfer amount, beneficiary novelty, urgency, and Africa/Lagos local hour.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

# Nigeria (Africa/Lagos) is permanently UTC+1 (WAT) with no daylight saving transitions.
LAGOS_TZ = timezone(timedelta(hours=1), name="Africa/Lagos")


def current_lagos_hour() -> int:
    """Return the current hour (0-23) in Africa/Lagos time."""
    return datetime.now(LAGOS_TZ).hour


def assess_risk(
    amount: float,
    is_new_beneficiary: bool,
    urgent: bool,
    hour: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Evaluate simulated scam/fraud risk nudges for a payment.
    Returns {"level": "none" | "caution" | "stop", "warnings": [...]}.
    """
    if hour is None:
        hour = current_lagos_hour()

    warnings: List[str] = []

    if is_new_beneficiary and amount >= 100000:
        warnings.append("Large payment to a new beneficiary.")

    if urgent:
        warnings.append("Pressure to hurry is a common scam sign.")

    if (hour >= 23 or hour < 5) and amount >= 50000:
        warnings.append("Large transfer late at night.")

    if len(warnings) >= 2:
        level = "stop"
    elif len(warnings) == 1:
        level = "caution"
    else:
        level = "none"

    return {
        "level": level,
        "warnings": warnings,
    }

