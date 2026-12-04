import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

from app.core.database import Base, get_db
from app.main import app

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


def test_pin_register_login_device_status_and_reset(client):
    device_id = "device-ishika-001"

    # 1. Device status before registration
    status_before = client.get(f"/api/auth/device-status?device_id={device_id}")
    assert status_before.status_code == 200
    assert status_before.json()["account_exists"] is False

    # 2. PIN mismatch fails validation
    mismatch = client.post(
        "/api/auth/register",
        json={
            "full_name": "Ishika",
            "phone_number": "0803 123 4567",
            "pin": "1234",
            "confirm_pin": "9999",
            "agree_terms": True,
            "device_id": device_id,
        },
    )
    assert mismatch.status_code == 422

    # 3. Successful registration with phone + 4-digit PIN
    reg = client.post(
        "/api/auth/register",
        json={
            "full_name": "Ishika",
            "phone_number": "0803 123 4567",
            "pin": "1234",
            "confirm_pin": "1234",
            "agree_terms": True,
            "device_id": device_id,
        },
    )
    assert reg.status_code == 201
    reg_data = reg.json()
    assert reg_data["access_token"]
    assert reg_data["phone_number"] == "08031234567"
    assert reg_data["user"]["full_name"] == "Ishika"

    # 4. Duplicate device registration returns expected banner message
    dup_device = client.post(
        "/api/auth/register",
        json={
            "full_name": "Another User",
            "phone_number": "0809 999 8888",
            "pin": "5678",
            "confirm_pin": "5678",
            "agree_terms": True,
            "device_id": device_id,
        },
    )
    assert dup_device.status_code == 400
    assert dup_device.json()["detail"] == "An account already exists on this device. Please log in."

    # 5. Device status after registration returns Welcome user info
    status_after = client.get(f"/api/auth/device-status?device_id={device_id}")
    assert status_after.status_code == 200
    assert status_after.json()["account_exists"] is True
    assert status_after.json()["user"]["full_name"] == "Ishika"

    # 6. Wrong PIN rejected on login
    bad_login = client.post(
        "/api/auth/login",
        json={"device_id": device_id, "pin": "0000"},
    )
    assert bad_login.status_code == 401

    # 7. Correct PIN succeeds on login
    good_login = client.post(
        "/api/auth/login",
        json={"device_id": device_id, "pin": "1234"},
    )
    assert good_login.status_code == 200
    login_data = good_login.json()
    assert login_data["message"] == "Welcome back, Ishika"
    assert login_data["access_token"]
    assert login_data["requires_otp"] is False

    # 8. Forgot PIN / Reset demo account
    reset = client.post(
        "/api/auth/reset-account",
        json={"device_id": device_id},
    )
    assert reset.status_code == 200
    assert reset.json()["reset"] is True

    # 9. Device is free again after reset
    status_reset = client.get(f"/api/auth/device-status?device_id={device_id}")
    assert status_reset.status_code == 200
    assert status_reset.json()["account_exists"] is False

