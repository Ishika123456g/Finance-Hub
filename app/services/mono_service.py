"""
Mono Open Banking Integration Service.
Handles interaction with Mono Sandbox/Production API.
"""

from typing import Any, Dict, Optional
import httpx
from app.core.config import settings


class MonoClient:
    def __init__(
        self,
        secret_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        self.secret_key = secret_key or settings.MONO_SECRET_KEY
        self.base_url = (base_url or settings.MONO_BASE_URL).rstrip("/")
        self.headers = {
            "mono-sec-key": self.secret_key,
            "accept": "application/json",
            "Content-Type": "application/json",
        }

    def exchange_token(self, code: str) -> Dict[str, Any]:
        """
        Exchange temporary auth code from Mono Connect (widget/mobile)
        for a permanent Account ID.
        """
        url = f"{self.base_url}/v2/accounts/auth"
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, headers=self.headers, json={"code": code})
            if resp.status_code == 404 or resp.status_code == 405:
                # Fallback to v1 endpoint if v2 is not recognized
                url_v1 = f"{self.base_url}/v1/account/auth"
                resp = client.post(url_v1, headers=self.headers, json={"code": code})
            resp.raise_for_status()
            return resp.json()

    def get_account(self, account_id: str) -> Dict[str, Any]:
        """
        Fetch bank account details, balance, institution info for the given account_id.
        """
        url = f"{self.base_url}/v2/accounts/{account_id}"
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(url, headers=self.headers)
            if resp.status_code == 404:
                url_v1 = f"{self.base_url}/v1/accounts/{account_id}"
                resp = client.get(url_v1, headers=self.headers)
            resp.raise_for_status()
            return resp.json()

    def get_transactions(self, account_id: str, limit: int = 50) -> Dict[str, Any]:
        """
        Fetch real-time transaction history for the given linked account.
        """
        url = f"{self.base_url}/v2/accounts/{account_id}/transactions"
        params = {"limit": limit}
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(url, headers=self.headers, params=params)
            resp.raise_for_status()
            return resp.json()

    def get_identity(self, account_id: str) -> Dict[str, Any]:
        """
        Fetch customer identity information (BVN, phone, address, etc.) from bank.
        """
        url = f"{self.base_url}/v2/accounts/{account_id}/identity"
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(url, headers=self.headers)
            resp.raise_for_status()
            return resp.json()

    def unlink_account(self, account_id: str) -> Dict[str, Any]:
        """
        Revoke consent and unlink a connected bank account on Mono.
        """
        url = f"{self.base_url}/v2/accounts/{account_id}/unlink"
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, headers=self.headers)
            resp.raise_for_status()
            return resp.json()

    def sync_account(self, account_id: str) -> Dict[str, Any]:
        """
        Trigger a manual data sync for a linked Mono account to pull fresh balance & transactions.
        """
        url = f"{self.base_url}/v2/accounts/{account_id}/sync"
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, headers=self.headers)
            resp.raise_for_status()
            return resp.json()

    def reauthorise_account(self, account_id: str) -> Dict[str, Any]:
        """
        Generate a reauthorisation token so the user can re-authenticate an expired Mono account.
        """
        url = f"{self.base_url}/v2/accounts/{account_id}/reauthorise"
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, headers=self.headers)
            resp.raise_for_status()
            return resp.json()

    def lookup_account(self, account_number: str, bank_code: str) -> Dict[str, Any]:
        """
        Verify a Nigerian bank account number and resolve account holder name via Mono Lookup.
        """
        url = f"{self.base_url}/v2/lookup/account-number"
        payload = {"account_number": account_number, "bank_code": bank_code}
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, headers=self.headers, json=payload)
            if resp.status_code == 404:
                url_v1 = f"{self.base_url}/v1/lookup/account"
                resp = client.post(url_v1, headers=self.headers, json=payload)
            resp.raise_for_status()
            return resp.json()

    def initiate_directpay(
        self,
        amount_kobo: int,
        reference: str,
        description: str,
        redirect_url: str,
        customer: Dict[str, Any],
        account_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Initiate a Mono DirectPay one-time payment session.
        """
        url = f"{self.base_url}/v2/payments/initiate"
        payload: Dict[str, Any] = {
            "amount": amount_kobo,
            "type": "onetime-debit",
            "method": "account",
            "reference": reference,
            "description": description,
            "redirect_url": redirect_url,
            "customer": customer,
        }
        if account_id:
            payload["account"] = account_id
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, headers=self.headers, json=payload)
            resp.raise_for_status()
            return resp.json()

    def verify_directpay(self, reference: str) -> Dict[str, Any]:
        """
        Verify the status of a Mono DirectPay payment by reference.
        """
        url = f"{self.base_url}/v2/payments/verify"
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, headers=self.headers, json={"reference": reference})
            resp.raise_for_status()
            return resp.json()

    def initiate_connect(
        self,
        name: str,
        email: str,
        redirect_url: str = "https://828consultltd.com",
        ref: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Initiate a Mono Connect session via POST /v2/accounts/initiate and return mono_url/session.
        """
        url = f"{self.base_url}/v2/accounts/initiate"
        payload = {
            "customer": {"name": name, "email": email},
            "meta": {"ref": ref or f"fh_{email}"},
            "scope": "auth",
            "redirect_url": redirect_url,
        }
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, headers=self.headers, json=payload)
            resp.raise_for_status()
            return resp.json()

    def create_link(
        self,
        name: str,
        email: str,
        redirect_url: str = "https://828consultltd.com",
    ) -> Dict[str, Any]:
        """
        Initiate a Mono Connect link session via v2/accounts/initiate, with sandbox fallback.
        """
        url = f"{self.base_url}/v2/accounts/initiate"
        payload = {
            "customer": {"name": name, "email": email},
            "meta": {"ref": f"fh_{email}"},
            "scope": "auth",
            "redirect_url": redirect_url,
        }
        try:
            with httpx.Client(timeout=30.0) as client:
                resp = client.post(url, headers=self.headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
                data["public_key"] = settings.MONO_PUBLIC_KEY
                return data
        except Exception:
            return {
                "token": f"sandbox_token_{email}",
                "link_id": f"sandbox_link_{email}",
                "public_key": settings.MONO_PUBLIC_KEY,
                "redirect_url": redirect_url,
            }
