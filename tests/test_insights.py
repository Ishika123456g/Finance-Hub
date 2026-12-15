from datetime import datetime, timezone
from unittest.mock import MagicMock
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

from app.core.database import Base, get_db
from app.core.security import create_access_token
from app.main import app
from app.models.transfer import Transfer
from app.models.user import User
from app.models.user_bank_account import UserBankAccount
from app.services.mono_service import MonoClient

test_engine = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


@pytest.fixture(scope="module")
def setup_db():
    Base.metadata.create_all(bind=test_engine)
    yield
    Base.metadata.drop_all(bind=test_engine)


@pytest.fixture
def client(setup_db):
    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    now = datetime.now(timezone.utc)
    cur_month_iso = now.strftime("%Y-%m-%dT10:00:00Z")
    prev_m = now.month - 1 if now.month > 1 else 12
    prev_y = now.year if now.month > 1 else now.year - 1
    prev_month_iso = f"{prev_y:04d}-{prev_m:02d}-10T10:00:00Z"

    mock_mono = MagicMock(spec=MonoClient)
    mock_mono.get_transactions.return_value = {
        "status": "successful",
        "data": [
            {
                "id": "i_tx_1",
                "narration": "Landlord Rent",
                "amount": 12000000,  # 120,000 NGN
                "type": "debit",
                "date": cur_month_iso,
            },
            {
                "id": "i_tx_2",
                "narration": "DSTV Electricity",
                "amount": 3000000,  # 30,000 NGN
                "type": "debit",
                "date": cur_month_iso,
            },
            {
                "id": "i_tx_3",
                "narration": "Shoprite Groceries",
                "amount": 5000000,  # 50,000 NGN (previous month)
                "type": "debit",
                "date": prev_month_iso,
            },
        ],
    }

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[MonoClient] = lambda: mock_mono
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_insights_spending_mix_trend_and_notes(client):
    db = TestingSession()
    user = User(email="ins_user@828consultltd.com", hashed_password="pw", full_name="Ishika", is_active=True)
    db.add(user)
    db.commit()
    db.refresh(user)

    acc1 = UserBankAccount(
        user_id=user.id,
        mono_account_id="mono_ins_1",
        account_name="Ishika",
        account_number="0123456789",
        bank_name="GTBank",
        balance=500000.0,
        currency="NGN",
        is_active=True,
    )
    acc2 = UserBankAccount(
        user_id=user.id,
        mono_account_id="mono_ins_2",
        account_name="Ishika",
        account_number="1020304050",
        bank_name="Zenith Bank",
        balance=100000.0,
        currency="NGN",
        is_active=True,
    )
    db.add_all([acc1, acc2])
    db.commit()
    db.refresh(acc1)
    db.refresh(acc2)

    # Own-account savings transfer -> counted in saved_this_month, NOT spending
    own_trf = Transfer(
        reference="MHINS00001",
        user_id=user.id,
        account_id=acc1.id,
        dest_account_id=acc2.id,
        kind="own",
        amount=50000.0,
        currency="NGN",
        status="SUCCESS",
    )
    db.add(own_trf)
    db.commit()
    user_id = user.id
    db.close()

    assert client.get("/api/insights").status_code == 401

    headers = {"Authorization": f"Bearer {create_access_token(user_id)}"}
    res = client.get("/api/insights?months=6", headers=headers)
    assert res.status_code == 200
    data = res.json()

    # 2 linked accounts -> mock returns 120k + 30k per account for current month = 300k
    mix = data["spending_mix"]
    assert mix["total_spending"] == 300000.0
    assert mix["saved_this_month"] == 50000.0
    assert mix["categories"][0]["name"] == "Housing & Rent"
    assert mix["categories"][0]["percentage"] == 80
    assert mix["categories"][1]["name"] == "Utilities"
    assert mix["categories"][1]["percentage"] == 20

    assert len(data["spend_trend"]["items"]) == 6
    assert data["summary"]["linked_accounts_count"] == 2
    assert data["summary"]["largest_category"] == "Housing & Rent"

