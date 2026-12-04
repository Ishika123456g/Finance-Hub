from datetime import datetime, timedelta, timezone
import re
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.security import create_access_token, get_password_hash
from app.main import app
from app.models.beneficiary import Beneficiary
from app.models.transfer import Transfer
from app.models.user import User
from app.models.user_bank_account import UserBankAccount
from app.services.risk_service import assess_risk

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

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _create_user_with_accounts(phone: str, pin: str = "1234", is_active: bool = True):
    db = TestingSession()
    user = User(
        full_name=f"User {phone}",
        phone_number=phone,
        hashed_password=get_password_hash(pin),
        role="User",
        is_active=is_active,
        is_verified=True,
        mfa_type="PIN",
    )
    db.add(user)
    db.flush()

    acc1 = UserBankAccount(
        user_id=user.id,
        mono_account_id=f"mono_{phone}_1",
        account_name=f"{user.full_name} GTB",
        bank_name="GTBank",
        bank_code="058",
        account_number="0123456789",
        balance=500000.00,
        currency="NGN",
        is_active=True,
    )
    acc2 = UserBankAccount(
        user_id=user.id,
        mono_account_id=f"mono_{phone}_2",
        account_name=f"{user.full_name} FBN",
        bank_name="First Bank",
        bank_code="011",
        account_number="2012343344",
        balance=100000.00,
        currency="NGN",
        is_active=True,
    )
    db.add_all([acc1, acc2])
    db.commit()
    db.refresh(user)
    db.refresh(acc1)
    db.refresh(acc2)
    token = create_access_token(
        subject=user.phone_number,
        extra_claims={"user_id": user.id, "role": user.role, "full_name": user.full_name},
    )
    res = (user.id, acc1.id, acc2.id, {"Authorization": f"Bearer {token}"})
    db.close()
    return res


def test_auth_required_and_cross_user_isolation(client):
    # 401 without token
    assert client.get("/api/payments/beneficiaries").status_code == 401
    assert client.get("/api/payments").status_code == 401
    assert client.get("/api/utilities/catalog").status_code == 401
    assert client.get("/api/payments", headers={"Authorization": "Bearer bad.token.here"}).status_code == 401

    # 403 for inactive user
    _, _, _, inactive_hdrs = _create_user_with_accounts("08090000001", is_active=False)
    assert client.get("/api/payments", headers=inactive_hdrs).status_code == 403

    # User A vs User B isolation
    _, a_acc1, _, hdrs_a = _create_user_with_accounts("08090000002")
    _, b_acc1, _, hdrs_b = _create_user_with_accounts("08090000003")

    ben_a = client.post(
        "/api/payments/beneficiaries",
        headers=hdrs_a,
        json={"name": "Folasade Adebayo", "bank_name": "First Bank", "account_number": "2012345678"},
    )
    assert ben_a.status_code == 200
    ben_a_id = ben_a.json()["id"]

    # User B cannot see or delete User A's beneficiary or initiate from User A's account
    assert client.get("/api/payments/beneficiaries", headers=hdrs_b).json() == []
    assert client.delete(f"/api/payments/beneficiaries/{ben_a_id}", headers=hdrs_b).status_code == 404
    assert (
        client.post(
            "/api/payments/initiate",
            headers=hdrs_b,
            json={
                "from_account_id": a_acc1,
                "beneficiary_account": "0123456789",
                "beneficiary_name": "Ngozi Okafor",
                "amount": 1000,
            },
        ).status_code
        == 404
    )

    # User A initiates a payment; User B cannot see/authorise/cancel it
    init_a = client.post(
        "/api/payments/initiate",
        headers=hdrs_a,
        json={"from_account_id": a_acc1, "beneficiary_id": ben_a_id, "amount": 5000},
    )
    assert init_a.status_code == 200
    ref_a = init_a.json()["payment"]["reference"]
    assert client.get(f"/api/payments/{ref_a}", headers=hdrs_b).status_code == 404
    assert client.post(f"/api/payments/{ref_a}/authorise", headers=hdrs_b, json={"code": "123456"}).status_code == 404
    assert client.post(f"/api/payments/{ref_a}/cancel", headers=hdrs_b).status_code == 404


def test_name_check_and_beneficiary_soft_delete(client):
    _, _, _, hdrs = _create_user_with_accounts("08090000004")

    # Bad length -> 400
    bad_len = client.post("/api/payments/verify-account", headers=hdrs, json={"account_number": "12345", "name": "Ngozi"})
    assert bad_len.status_code == 400

    # Not found -> registered_name None, match False
    not_found = client.post("/api/payments/verify-account", headers=hdrs, json={"account_number": "9999999999", "name": "Someone"})
    assert not_found.status_code == 200
    assert not_found.json()["registered_name"] is None
    assert not_found.json()["match"] is False

    # Mismatch
    mismatch = client.post("/api/payments/verify-account", headers=hdrs, json={"account_number": "0123456789", "name": "Musa Ibrahim"})
    assert mismatch.status_code == 200
    assert mismatch.json()["registered_name"] == "NGOZI CHINWE OKAFOR"
    assert mismatch.json()["match"] is False

    # Match (subset of words in any order, case-insensitive)
    match_res = client.post("/api/payments/verify-account", headers=hdrs, json={"account_number": "0123456789", "name": "okafor ngozi"})
    assert match_res.status_code == 200
    assert match_res.json()["match"] is True

    # Adding unverified/mismatched beneficiary rejected (400)
    bad_ben = client.post(
        "/api/payments/beneficiaries",
        headers=hdrs,
        json={"name": "Wrong Name", "bank_name": "GTBank", "account_number": "0123456789"},
    )
    assert bad_ben.status_code == 400

    # Add valid beneficiary + duplicate rejected + soft delete
    ok_ben = client.post(
        "/api/payments/beneficiaries",
        headers=hdrs,
        json={"name": "Ngozi Okafor", "bank_name": "GTBank", "account_number": "0123456789"},
    )
    assert ok_ben.status_code == 200
    ben_id = ok_ben.json()["id"]
    assert ok_ben.json()["verified"] is True

    dup_ben = client.post(
        "/api/payments/beneficiaries",
        headers=hdrs,
        json={"name": "Ngozi Okafor", "bank_name": "GTBank", "account_number": "0123456789"},
    )
    assert dup_ben.status_code == 400

    del_res = client.delete(f"/api/payments/beneficiaries/{ben_id}", headers=hdrs)
    assert del_res.status_code == 200
    assert client.get("/api/payments/beneficiaries", headers=hdrs).json() == []
    assert client.delete(f"/api/payments/beneficiaries/{ben_id}", headers=hdrs).status_code == 404


def test_risk_rules_and_levels():
    r_none = assess_risk(amount=10000, is_new_beneficiary=False, urgent=False, hour=14)
    assert r_none == {"level": "none", "warnings": []}

    r_caution_new = assess_risk(amount=100000, is_new_beneficiary=True, urgent=False, hour=14)
    assert r_caution_new["level"] == "caution"
    assert "Large payment to a new beneficiary." in r_caution_new["warnings"]

    r_caution_urgent = assess_risk(amount=1000, is_new_beneficiary=False, urgent=True, hour=14)
    assert r_caution_urgent["level"] == "caution"
    assert "Pressure to hurry is a common scam sign." in r_caution_urgent["warnings"]

    r_caution_night = assess_risk(amount=50000, is_new_beneficiary=False, urgent=False, hour=23)
    assert r_caution_night["level"] == "caution"
    assert "Large transfer late at night." in r_caution_night["warnings"]

    r_stop = assess_risk(amount=120000, is_new_beneficiary=True, urgent=True, hour=2)
    assert r_stop["level"] == "stop"
    assert len(r_stop["warnings"]) == 3


def test_payment_lifecycle_authorise_duplicate_cancel_decline_expiry_and_own(client):
    uid, acc1, acc2, hdrs = _create_user_with_accounts("08090000005")

    # 1. Review does not create anything
    rev = client.post(
        "/api/payments/review",
        headers=hdrs,
        json={
            "from_account_id": acc1,
            "beneficiary_account": "3098765432",
            "beneficiary_name": "Musa Ibrahim",
            "beneficiary_bank": "Zenith",
            "amount": 120000,
            "urgent": True,
        },
    )
    assert rev.status_code == 200
    assert rev.json()["risk"]["level"] == "stop"
    assert rev.json()["fee"] == 0.0
    assert "from" in rev.json()
    assert client.get("/api/payments", headers=hdrs).json() == []

    # 2. Initiate does NOT change balance; duplicate initiate -> 409
    init_payload = {
        "from_account_id": acc1,
        "beneficiary_account": "3098765432",
        "beneficiary_name": "Musa Ibrahim",
        "beneficiary_bank": "Zenith",
        "amount": 20000,
        "save_beneficiary": True,
    }
    init1 = client.post("/api/payments/initiate", headers=hdrs, json=init_payload)
    assert init1.status_code == 200
    ref1 = init1.json()["payment"]["reference"]
    assert ref1.startswith("MH")
    assert init1.json()["payment"]["status"] == "AWAITING_AUTH"

    db = TestingSession()
    assert db.query(UserBankAccount).filter(UserBankAccount.id == acc1).first().balance == 500000.00
    db.close()

    dup = client.post("/api/payments/initiate", headers=hdrs, json=init_payload)
    assert dup.status_code == 409

    # 3. Wrong code 000000: 2 attempts left, 1 attempt left, then 3rd try -> DECLINED
    w1 = client.post(f"/api/payments/{ref1}/authorise", headers=hdrs, json={"code": "000000"})
    assert w1.status_code == 400
    assert "2 attempt" in w1.json()["detail"]

    w2 = client.post(f"/api/payments/{ref1}/authorise", headers=hdrs, json={"code": "000000"})
    assert w2.status_code == 400
    assert "1 attempt" in w2.json()["detail"]

    w3 = client.post(f"/api/payments/{ref1}/authorise", headers=hdrs, json={"code": "000000"})
    assert w3.status_code == 200
    assert w3.json()["status"] == "DECLINED"
    assert w3.json()["payment"]["reason"] == "Too many incorrect codes"

    # 4. Initiate fresh and authorise successfully (deducts once, double authorise rejected, saves beneficiary)
    init2 = client.post("/api/payments/initiate", headers=hdrs, json=init_payload)
    assert init2.status_code == 200
    ref2 = init2.json()["payment"]["reference"]

    auth_ok = client.post(f"/api/payments/{ref2}/authorise", headers=hdrs, json={"code": "654321"})
    assert auth_ok.status_code == 200
    assert auth_ok.json()["status"] == "AUTHORISED"
    assert auth_ok.json()["remaining_balance"] == 480000.00

    # Double authorise rejected
    double_auth = client.post(f"/api/payments/{ref2}/authorise", headers=hdrs, json={"code": "654321"})
    assert double_auth.status_code == 400

    # Beneficiary saved with verified=True
    bens = client.get("/api/payments/beneficiaries", headers=hdrs).json()
    assert len(bens) == 1
    assert bens[0]["verified"] is True

    # 5. Cancel & Decline
    init_c = client.post("/api/payments/initiate", headers=hdrs, json={
        "from_account_id": acc1, "beneficiary_id": bens[0]["id"], "amount": 5000
    }).json()["payment"]["reference"]
    assert client.post(f"/api/payments/{init_c}/cancel", headers=hdrs).json()["status"] == "CANCELLED"

    init_d = client.post("/api/payments/initiate", headers=hdrs, json={
        "from_account_id": acc1, "beneficiary_id": bens[0]["id"], "amount": 6000
    }).json()["payment"]["reference"]
    assert client.post(f"/api/payments/{init_d}/decline", headers=hdrs).json()["status"] == "DECLINED"

    # 6. Expiry (past expires_at)
    init_e = client.post("/api/payments/initiate", headers=hdrs, json={
        "from_account_id": acc1, "beneficiary_id": bens[0]["id"], "amount": 7000
    }).json()["payment"]["reference"]
    db = TestingSession()
    tr = db.query(Transfer).filter(Transfer.reference == init_e).first()
    tr.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    db.close()

    exp_res = client.post(f"/api/payments/{init_e}/authorise", headers=hdrs, json={"code": "123456"})
    assert exp_res.status_code == 200
    assert exp_res.json()["status"] == "EXPIRED"

    # 7. Insufficient funds at authorise time -> DECLINED
    init_ins = client.post("/api/payments/initiate", headers=hdrs, json={
        "from_account_id": acc2, "beneficiary_id": bens[0]["id"], "amount": 90000
    }).json()["payment"]["reference"]
    db = TestingSession()
    a2 = db.query(UserBankAccount).filter(UserBankAccount.id == acc2).first()
    a2.balance = 1000.00
    db.commit()
    db.close()

    ins_res = client.post(f"/api/payments/{init_ins}/authorise", headers=hdrs, json={"code": "123456"})
    assert ins_res.status_code == 200
    assert ins_res.json()["status"] == "DECLINED"
    assert ins_res.json()["payment"]["reason"] == "Insufficient funds"

    # 8. Own transfer: rejects same account, moves money between two accounts
    same_own = client.post("/api/payments/initiate", headers=hdrs, json={
        "kind": "own", "from_account_id": acc1, "dest_account_id": acc1, "amount": 10000
    })
    assert same_own.status_code == 400

    own_init = client.post("/api/payments/initiate", headers=hdrs, json={
        "kind": "own", "from_account_id": acc1, "dest_account_id": acc2, "amount": 30000
    })
    assert own_init.status_code == 200
    own_ref = own_init.json()["payment"]["reference"]
    own_auth = client.post(f"/api/payments/{own_ref}/authorise", headers=hdrs, json={"code": "111222"})
    assert own_auth.status_code == 200
    assert own_auth.json()["status"] == "AUTHORISED"
    assert own_auth.json()["remaining_balance"] == 450000.00

    db = TestingSession()
    assert db.query(UserBankAccount).filter(UserBankAccount.id == acc2).first().balance == 31000.00
    db.close()


def test_utilities_validation_pin_token_and_debit(client):
    _, acc1, _, hdrs = _create_user_with_accounts("08090000006", pin="4321")

    # Wrong PIN -> 401 and no debit
    wrong_pin = client.post(
        "/api/utilities/purchase",
        headers=hdrs,
        json={"type": "airtime", "account_id": acc1, "pin": "0000", "network": "MTN", "phone": "08012345678", "amount": 500},
    )
    assert wrong_pin.status_code == 401
    db = TestingSession()
    assert db.query(UserBankAccount).filter(UserBankAccount.id == acc1).first().balance == 500000.00
    db.close()

    # Validation limits
    bad_airtime = client.post(
        "/api/utilities/purchase",
        headers=hdrs,
        json={"type": "airtime", "account_id": acc1, "pin": "4321", "network": "MTN", "phone": "08012345678", "amount": 10},
    )
    assert bad_airtime.status_code == 400

    bad_elec = client.post(
        "/api/utilities/purchase",
        headers=hdrs,
        json={"type": "electricity", "account_id": acc1, "pin": "4321", "meter_type": "Prepaid", "meter_number": "123", "amount": 1000},
    )
    assert bad_elec.status_code == 400

    # Electricity purchase -> token format dddd-dddd-dddd-dddd-dddd & balance deducted once
    elec = client.post(
        "/api/utilities/purchase",
        headers=hdrs,
        json={"type": "electricity", "account_id": acc1, "pin": "4321", "meter_type": "Prepaid", "meter_number": "12345678901", "amount": 5000},
    )
    assert elec.status_code == 200
    data = elec.json()
    assert data["remaining_balance"] == 495000.00
    assert re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{4}-\d{4}", data["purchase"]["token"])

    # History returns newest first
    hist = client.get("/api/utilities/history?limit=5", headers=hdrs)
    assert hist.status_code == 200
    assert len(hist.json()) == 1

