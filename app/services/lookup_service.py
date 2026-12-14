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

    def lookup(self, account_number: str, bank_code: Optional[str] = None) -> Optional[str]:
        """
        Resolve registered account name for a 10-digit NUBAN.
        Uses Mono Lookup API when bank_code is provided, falling back to the
        local simulated directory for demo/offline accounts.
        """
        if not account_number:
            return None
        acct = account_number.strip()
        if bank_code and bank_code.strip():
            try:
                from app.services.mono_service import MonoClient
                resp = MonoClient().lookup_account(acct, bank_code.strip())
                data = resp.get("data", resp) if isinstance(resp, dict) else {}
                name = data.get("account_name") or data.get("name")
                if name:
                    return str(name).strip()
            except Exception:
                pass
        return self._DIRECTORY.get(acct)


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

