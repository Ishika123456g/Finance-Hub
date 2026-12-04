#!/usr/bin/env python3
"""
Idempotent demo seed script for the MoneyHub Pay Demo.
Refuses to run unless settings.ENVIRONMENT == "development".
Usage: python scripts/seed_demo.py
"""

from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.core.config import settings
from app.core.database import Base, SessionLocal, engine
from app.core.security import get_password_hash
from app.models.beneficiary import Beneficiary
from app.models.transfer import Transfer
from app.models.user import User
from app.models.user_bank_account import UserBankAccount


def seed_demo() -> int:
    if settings.ENVIRONMENT != "development":
        print(
            f"Refusing to run seed_demo.py: ENVIRONMENT is '{settings.ENVIRONMENT}', "
            "must be 'development'."
        )
        return 1

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        # 1. Demo User (PIN 1234, phone 08012345678)
        user = db.query(User).filter(User.phone_number == "08012345678").first()
        if not user:
            user = User(
                full_name="Demo User",
                phone_number="08012345678",
                device_id="demo-pay-device-001",
                hashed_password=get_password_hash("1234"),
                role="User",
                is_active=True,
                is_verified=True,
                mfa_type="PIN",
            )
            db.add(user)
            db.flush()
        else:
            user.hashed_password = get_password_hash("1234")
            user.is_active = True
            user.is_verified = True

        # 2. Two Demo Linked Accounts
        gtb = db.query(UserBankAccount).filter(UserBankAccount.mono_account_id == "demo_gtb_6789").first()
        if not gtb:
            gtb = UserBankAccount(
                user_id=user.id,
                mono_account_id="demo_gtb_6789",
                account_name="[DEMO] Demo User - GTBank",
                account_number="0123456789",
                bank_name="Guaranty Trust Bank (GTBank)",
                bank_code="058",
                account_type="savings",
                currency="NGN",
                balance=449534.00,
                is_active=True,
            )
            db.add(gtb)
            db.flush()

        fbn = db.query(UserBankAccount).filter(UserBankAccount.mono_account_id == "demo_fbn_3344").first()
        if not fbn:
            fbn = UserBankAccount(
                user_id=user.id,
                mono_account_id="demo_fbn_3344",
                account_name="[DEMO] Demo User - First Bank",
                account_number="2012343344",
                bank_name="First Bank of Nigeria",
                bank_code="011",
                account_type="savings",
                currency="NGN",
                balance=320000.00,
                is_active=True,
            )
            db.add(fbn)
            db.flush()

        # 3. Two Verified Demo Beneficiaries
        ben_defs = [
            {"name": "FOLASADE ADEBAYO", "bank_name": "First Bank", "bank_code": "011", "account_number": "2012345678"},
            {"name": "MUSA IBRAHIM", "bank_name": "Zenith Bank", "bank_code": "057", "account_number": "3098765432"},
        ]
        first_ben = None
        for bdef in ben_defs:
            ben = (
                db.query(Beneficiary)
                .filter(
                    Beneficiary.user_id == user.id,
                    Beneficiary.account_number == bdef["account_number"],
                    Beneficiary.is_active == True,
                )
                .first()
            )
            if not ben:
                ben = Beneficiary(
                    user_id=user.id,
                    name=bdef["name"],
                    bank_name=bdef["bank_name"],
                    bank_code=bdef["bank_code"],
                    account_number=bdef["account_number"],
                    verified=True,
                    is_active=True,
                )
                db.add(ben)
                db.flush()
            if first_ben is None:
                first_ben = ben

        # 4. One AWAITING_AUTH payment for "Resume at bank" demo
        pending = (
            db.query(Transfer)
            .filter(Transfer.user_id == user.id, Transfer.status == "AWAITING_AUTH")
            .first()
        )
        if not pending:
            existing_ref = db.query(Transfer).filter(Transfer.reference == "MHDEMO000001").first()
            ref = "MHDEMO000001" if not existing_ref else f"MHDEMO{int(datetime.now(timezone.utc).timestamp()) % 1000000:06d}"
            pending = Transfer(
                reference=ref,
                user_id=user.id,
                account_id=gtb.id,
                beneficiary_id=first_ben.id if first_ben else None,
                kind="person",
                beneficiary_name=first_ben.name if first_ben else "FOLASADE ADEBAYO",
                beneficiary_bank=first_ben.bank_name if first_ben else "First Bank",
                beneficiary_account=first_ben.account_number if first_ben else "2012345678",
                amount=15000.00,
                currency="NGN",
                note="[DEMO] Resume at bank sample payment",
                status="AWAITING_AUTH",
                tries=0,
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
            db.add(pending)

        db.commit()
        print("Demo seed completed successfully:")
        print(f"  User ID: {user.id} | Phone: {user.phone_number} | PIN: 1234")
        print(f"  Account 1: {gtb.bank_name} (••6789) = NGN {gtb.balance:,.2f}")
        print(f"  Account 2: {fbn.bank_name} (••3344) = NGN {fbn.balance:,.2f}")
        print(f"  Pending AWAITING_AUTH ref: {pending.reference}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(seed_demo())

