"""
Simulated Nigerian Utilities Biller service.
Replace SimulatedBillerService with a real biller/aggregator client later
without changing the /api/utilities API surface.
"""

import secrets
from typing import Any, Dict, List, Optional

NETWORKS: List[str] = ["MTN", "Airtel", "Glo", "9mobile"]

DATA_BUNDLES: Dict[str, float] = {
    "1GB/30 days": 1000.0,
    "5GB/30 days": 3500.0,
    "10GB/30 days": 6000.0,
}

TV_PLANS: Dict[str, float] = {
    "Basic": 9000.0,
    "Standard": 24500.0,
    "Premium": 37000.0,
}

METER_TYPES: List[str] = ["Prepaid", "Postpaid"]


def _generate_fake_electricity_token() -> str:
    """Generate a clearly simulated 20-digit electricity token: dddd-dddd-dddd-dddd-dddd."""
    groups = [f"{secrets.randbelow(10000):04d}" for _ in range(5)]
    return "-".join(groups)


class SimulatedBillerService:
    """Simulated utility biller provider (no external API calls)."""

    def purchase(
        self,
        utility_type: str,
        provider: str,
        target: str,
        item: str,
        amount: float,
    ) -> Dict[str, Any]:
        """Simulate a utility purchase and return provider status + optional fake meter token."""
        token: Optional[str] = None
        if utility_type == "electricity":
            token = _generate_fake_electricity_token()

        return {
            "status": "SUCCESS",
            "provider": provider,
            "target": target,
            "item": item,
            "amount": round(amount, 2),
            "token": token,
            "simulated": True,
        }


biller_service = SimulatedBillerService()

