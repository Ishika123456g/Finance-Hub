import pytest
from unittest.mock import MagicMock
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import Base, get_db
from app.main import app
from app.models.consent import Consent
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
    mock_mono.initiate_connect.return_value = {
        "status": "successful",
        "data": {"id": "sess_123", "mono_url": "https://connect.withmono.com/?session=sess_123"},
    }
    mock_mono.exchange_token.return_value = {"id": "mono_new_acc_1"}
    mock_mono.unlink_account.return_value = {"status": "successful"}
    mock_mono.sync_account.return_value = {"status": "successful", "code": "SYNC_SUCCESSFUL"}
    mock_mono.get_account.return_value = {"account": {"balance": 2500000}}
    mock_mono.reauthorise_account.return_value = {"token": "reauth_token_123"}
    mock_mono.initiate_directpay.return_value = {
        "status": "successful",
        "data": {"mono_url": "https://pay.withmono.com/sandbox/123"},
    }

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[MonoClient] = lambda: mock_mono
    with TestClient(app) as test_client:
        yield test_client, mock_mono
    app.dependency_overrides.clear()


def test_webhook_secret_and_events(client, monkeypatch):
    test_client, _ = client
    monkeypatch.setattr(settings, "MONO_WEBHOOK_SECRET", "sec_test_123")

    db = TestingSession()
    user = User(email="mono_wh@828consultltd.com", hashed_password="pw", full_name="Test User", is_active=True)
    db.add(user)
    db.commit()
    db.refresh(user)

    acc = UserBankAccount(
        user_id=user.id,
        mono_account_id="mono_acc_wh_1",
        account_name="Test User",
        account_number="0123456789",
        bank_name="GTBank",
        balance=1000.0,
        currency="NGN",
        is_active=True,
    )
    db.add(acc)
    db.commit()
    db.refresh(acc)

    consent_code = f"CNS-{10000 + user.id}-{acc.id}"
    consent = Consent(
        consent_code=consent_code,
        user_id=user.id,
        customer_name="Test User",
        institution_name="GTBank",
        granted_date="11 Dec 2026",
        expires_date="11 Mar 2027",
        status="Active",
    )
    db.add(consent)
    db.commit()
    db.close()

    # Wrong secret -> 401
    bad = test_client.post(
        "/api/mono/webhook",
        json={"event": "mono.events.account_updated", "data": {}},
        headers={"mono-webhook-secret": "wrong"},
    )
    assert bad.status_code == 401

    # Valid account_updated -> updates balance
    upd = test_client.post(
        "/api/mono/webhook",
        json={
            "event": "mono.events.account_updated",
            "data": {"account": {"_id": "mono_acc_wh_1", "balance": 500000}},
        },
        headers={"mono-webhook-secret": "sec_test_123"},
    )
    assert upd.status_code == 200

    # Valid reauthorisation_required -> marks Consent Expiring
    reauth = test_client.post(
        "/api/mono/webhook",
        json={
            "event": "mono.events.reauthorisation_required",
            "data": {"account": {"_id": "mono_acc_wh_1"}},
        },
        headers={"mono-webhook-secret": "sec_test_123"},
    )
    assert reauth.status_code == 200

    db = TestingSession()
    refreshed_acc = db.query(UserBankAccount).filter(UserBankAccount.mono_account_id == "mono_acc_wh_1").first()
    refreshed_consent = db.query(Consent).filter(Consent.consent_code == consent_code).first()
    assert refreshed_acc.balance == 5000.0
    assert refreshed_consent.status == "Expiring"
    db.close()


def test_sync_reauthorise_directpay_and_unlink(client):
    test_client, mock_mono = client
    db = TestingSession()
    user = User(email="mono_ops@828consultltd.com", hashed_password="pw", full_name="Ops User", is_active=True)
    db.add(user)
    db.commit()
    db.refresh(user)

    acc = UserBankAccount(
        user_id=user.id,
        mono_account_id="mono_acc_ops_1",
        account_name="Ops User",
        account_number="2012345678",
        bank_name="Access Bank",
        balance=100.0,
        currency="NGN",
        is_active=True,
    )
    db.add(acc)
    db.commit()
    db.refresh(acc)
    acc_id = acc.id
    user_id = user.id
    db.close()

    sync_res = test_client.post("/api/mono/accounts/mono_acc_ops_1/sync")
    assert sync_res.status_code == 200
    mock_mono.sync_account.assert_called_once_with("mono_acc_ops_1")

    reauth_res = test_client.post("/api/mono/accounts/mono_acc_ops_1/reauthorise")
    assert reauth_res.status_code == 200
    assert reauth_res.json()["token"] == "reauth_token_123"

    dp_res = test_client.post(
        "/api/mono/directpay/initiate",
        json={"amount": 1500.0, "description": "Test Sandbox Pay", "user_id": user_id},
    )
    assert dp_res.status_code == 200
    assert dp_res.json()["status"] == "success"

    del_res = test_client.delete(f"/api/mono/accounts/{acc_id}")
    assert del_res.status_code == 200
    assert del_res.json()["mono_unlinked"] is True
    mock_mono.unlink_account.assert_called_once_with("mono_acc_ops_1")


def test_authenticated_initiate_exchange_and_accounts(client):
    from app.core.security import create_access_token

    test_client, mock_mono = client
    db = TestingSession()
    user = User(email="auth_mono@828consultltd.com", hashed_password="pw", full_name="Auth Mono", is_active=True)
    other_user = User(email="other_mono@828consultltd.com", hashed_password="pw", full_name="Other User", is_active=True)
    db.add(user)
    db.add(other_user)
    db.commit()
    db.refresh(user)
    db.refresh(other_user)

    other_acc = UserBankAccount(
        user_id=other_user.id,
        mono_account_id="mono_other_1",
        account_name="Other User",
        account_number="9999999999",
        bank_name="Zenith Bank",
        balance=99999.0,
        currency="NGN",
        is_active=True,
    )
    db.add(other_acc)
    db.commit()
    user_id = user.id
    db.close()

    headers = {"Authorization": f"Bearer {create_access_token(user_id)}"}

    # 1. Unauthenticated calls must fail with 401
    assert test_client.post("/api/mono/initiate").status_code == 401
    assert test_client.post("/api/mono/exchange-token", json={"code": "code_1"}).status_code == 401
    assert test_client.get("/api/accounts").status_code == 401

    # 2. Authenticated /api/mono/initiate returns mono_url
    init_res = test_client.post("/api/mono/initiate", json={"redirect_url": "https://828consultltd.com"}, headers=headers)
    assert init_res.status_code == 200
    assert init_res.json()["mono_url"] == "https://connect.withmono.com/?session=sess_123"

    # 3. Authenticated /api/mono/exchange-token saves under token's user_id with real 0.0 balance (no 450k fake fallback)
    mock_mono.get_account.return_value = {
        "account": {
            "name": "Auth Mono",
            "accountNumber": "1234509876",
            "balance": 0,
            "currency": "NGN",
            "institution": {"name": "UBA", "bankCode": "033"},
        }
    }
    ex_res = test_client.post("/api/mono/exchange-token", json={"code": "code_abc"}, headers=headers)
    assert ex_res.status_code == 200
    ex_data = ex_res.json()
    assert ex_data["saved_to_db"] is True
    assert ex_data["db_record"]["user_id"] == user_id
    assert ex_data["db_record"]["balance"] == 0.0

    # 4. GET /api/accounts returns only current user's accounts (not other_user's)
    acc_res = test_client.get("/api/accounts", headers=headers)
    assert acc_res.status_code == 200
    acc_data = acc_res.json()
    assert acc_data["accounts_count"] == 1
    assert acc_data["total_balance"] == 0.0
    assert acc_data["accounts"][0]["from_account_id"] == ex_data["db_record"]["id"]

    # 5. GET /api/accounts?refresh=true pulls live balance from Mono and updates DB cache
    mock_mono.get_account.return_value = {"account": {"balance": 125000}}
    ref_res = test_client.get("/api/accounts?refresh=true", headers=headers)
    assert ref_res.status_code == 200
    assert ref_res.json()["total_balance"] == 1250.0


def test_webhook_account_connected_and_callback_page(client, monkeypatch):
    test_client, mock_mono = client
    monkeypatch.setattr(settings, "MONO_WEBHOOK_SECRET", "sec_test_conn")

    db = TestingSession()
    user = User(email="conn_wh@828consultltd.com", hashed_password="pw", full_name="Conn User", is_active=True)
    db.add(user)
    db.commit()
    db.refresh(user)
    user_id = user.id
    db.close()

    mock_mono.get_account.return_value = {
        "account": {
            "name": "Conn User",
            "accountNumber": "4455667788",
            "balance": 350000,
            "currency": "NGN",
            "institution": {"name": "Access Bank", "bankCode": "044"},
        }
    }

    res = test_client.post(
        "/api/mono/webhook",
        json={
            "event": "mono.events.account_connected",
            "data": {
                "account": {"_id": "mono_conn_acc_1"},
                "meta": {"ref": f"fh_u{user_id}_abcd1234"},
            },
        },
        headers={"mono-webhook-secret": "sec_test_conn"},
    )
    assert res.status_code == 200

    db = TestingSession()
    saved = db.query(UserBankAccount).filter(UserBankAccount.mono_account_id == "mono_conn_acc_1").first()
    assert saved is not None
    assert saved.user_id == user_id
    assert saved.bank_name == "Access Bank"
    assert saved.account_number == "4455667788"
    assert saved.balance == 3500.0
    db.close()

    cb = test_client.get("/mono-callback?status=linked&reason=account_linked")
    assert cb.status_code == 200
    assert "Bank Linked Successfully" in cb.text


def test_mono_v2_nested_payload_and_dashboard_format(client):
    from app.core.security import create_access_token

    test_client, mock_mono = client
    db = TestingSession()
    user = User(email="v2_zenith@828consultltd.com", hashed_password="pw", full_name="Ishika", is_active=True)
    db.add(user)
    db.commit()
    db.refresh(user)
    acc = UserBankAccount(
        user_id=user.id,
        mono_account_id="6b20cf5a71bbbfa025ff5a69",
        account_name="Ishika",
        bank_name=None,
        bank_code=None,
        account_number=None,
        balance=100000.0,
        currency="NGN",
        is_active=True,
    )
    db.add(acc)
    db.commit()
    user_id = user.id
    db.close()

    mock_mono.get_account.return_value = {
        "status": "successful",
        "data": {
            "account": {
                "id": "6b20cf5a71bbbfa025ff5a69",
                "name": "Ishika",
                "account_number": "1020304050",
                "balance": 10000000,
                "currency": "NGN",
                "institution": {"name": "Zenith Bank", "bank_code": "057"},
            }
        },
    }

    headers = {"Authorization": f"Bearer {create_access_token(user_id)}"}
    res = test_client.get("/api/accounts", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "success"
    assert body["total_combined_balance"] == 100000.0
    assert body["formatted_total_balance"] == "₦100,000.00"
    assert body["accounts"][0]["bank_name"] == "Zenith Bank"
    assert body["accounts"][0]["bank_code"] == "057"
    assert body["accounts"][0]["account_number"] == "1020304050"
    assert body["accounts"][0]["masked_account_number"] == "••4050"
    assert "recent_transactions" in body
    assert "spending_by_category" in body
    assert "spending_mix" in body
    assert "spend_trend" not in body
    assert "insights_summary" not in body
