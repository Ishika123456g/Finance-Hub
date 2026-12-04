"""
Simulated Mono Account Lookup service.
Replace SimulatedLookupService with a real Mono Lookup client in production
without changing callers or API schemas.
"""

from typing import Dict, Optional


class SimulatedLookupService:
    """Simulated Nigerian bank account name directory (replaces Mono Lookup in demo)."""

    _DIRECTORY: Dict[str, str] = {
        "0123456789": "NGOZI CHINWE OKAFOR",
        "0987654321": "EMEKA NNAMDI ADEYEMI",
        "2012345678": "FOLASADE ADEBAYO",
        "3098765432": "MUSA IBRAHIM",
    }

    def lookup(self, account_number: str) -> Optional[str]:
        """Return the simulated registered account name for a 10-digit NUBAN, or None."""
        if not account_number:
            return None
        return self._DIRECTORY.get(account_number.strip())


def name_match(registered: Optional[str], intended: Optional[str]) -> bool:
    """
    Compare registered account name against intended payee name.
    Lowercases both and splits on whitespace; returns True only if intended
    has at least one word and every intended word appears in registered words.
    """
    if not registered or not intended:
        return False
    registered_words = set(registered.lower().split())
    intended_words = intended.lower().split()
    if not intended_words:
        return False
    return all(word in registered_words for word in intended_words)


lookup_service = SimulatedLookupService()

