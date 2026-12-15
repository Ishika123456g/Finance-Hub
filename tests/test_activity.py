import pytest
from unittest.mock import MagicMock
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

    mock_mono = MagicMock(spec=MonoClient)

    def fake_tx(account_id, limit=50):
        if account_id == "mono_gtb_1":
            return {
                "status": "successful",
                "data": [
                    {
                        "id": "tx_1",
                        "narration": "Salary - Acme Ltd",
                        "amount": 50000000,
                        "type": "credit",
                        "date": "2026-12-01T09:00:00Z",
                    },
                    {
                        "id": "tx_2",
                        "narration": "DSTV Subscription",
                        "amount": 2450000,
                        "type": "debit",
                        "date": "2026-12-03T12:00:00Z",
                    },
                ],
            }
        return {
            "status": "successful",
            "data": [
                {
                    "id": "tx_3",
                    "narration": "Landlord - Rent",
                    "amount": 12000000,
                    "type": "debit",
                    "date": "2026-12-02T10:00:00Z",
                }
            ],
        }

    mock_mono.get_transactions.side_effect = fake_tx

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[MonoClient] = lambda: mock_mono
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_activity_merge_and_filters(client):
    db = TestingSession()
    user = User(email="act_user@828consultltd.com", hashed_password="pw", full_name="Ishika", is_active=True)
    db.add(user)
    db.commit()
    db.refresh(user)

    acc1 = UserBankAccount(
        user_id=user.id,
        mono_account_id="mono_gtb_1",
        account_name="Ishika",
        account_number="0123456789",
        bank_name="GTBank",
        account_type="savings",
        balance=500000.0,
        currency="NGN",
        is_active=True,
    )
    acc2 = UserBankAccount(
        user_id=user.id,
        mono_account_id="mono_zenith_2",
        account_name="Ishika",
        account_number="1020304050",
        bank_name="Zenith Bank",
        account_type="savings",
        balance=100000.0,
        currency="NGN",
        is_active=True,
    )
    db.add_all([acc1, acc2])
    db.commit()
    db.refresh(acc1)
    db.refresh(acc2)

    trf = Transfer(
        reference="MHACT00001",
        user_id=user.id,
        account_id=acc1.id,
        beneficiary_name="Netflix",
        beneficiary_bank="Access Bank",
        amount=5000.0,
        currency="NGN",
        note="Monthly Netflix",
        status="SUCCESS",
    )
    db.add(trf)
    db.commit()

    user_id = user.id
    acc1_id = acc1.id
    acc2_id = acc2.id
    db.close()

    # 1. Auth required
    assert client.get("/api/activity").status_code == 401

    headers = {"Authorization": f"Bearer {create_access_token(user_id)}"}

    # 2. Merged feed (3 Mono txs across 2 banks + 1 DB transfer = 4)
    res = client.get("/api/activity", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["total_count"] == 4
    assert len(data["accounts"]) == 2
    assert "Utilities" in data["categories"]
    assert "Housing & Rent" in data["categories"]

    # 3. Filter by account_id (Zenith Bank -> 1 tx)
    res_acc = client.get(f"/api/activity?account_id={acc2_id}", headers=headers)
    assert res_acc.status_code == 200
    assert res_acc.json()["total_count"] == 1
    assert res_acc.json()["transactions"][0]["title"] == "Landlord - Rent"

    # 4. Filter by category=Utilities
    res_cat = client.get("/api/activity?category=Utilities", headers=headers)
    assert res_cat.status_code == 200
    assert res_cat.json()["total_count"] == 1
    assert res_cat.json()["transactions"][0]["title"] == "DSTV Subscription"

    # 5. Filter by search=netflix (matches DB transfer)
    res_search = client.get("/api/activity?search=netflix", headers=headers)
    assert res_search.status_code == 200
    assert res_search.json()["total_count"] == 1
    assert res_search.json()["transactions"][0]["source"] == "transfer"

    # 6. Alias /api/transactions works identically
    res_alias = client.get(f"/api/transactions?account_id={acc1_id}", headers=headers)
    assert res_alias.status_code == 200
    assert res_alias.json()["total_count"] == 3

