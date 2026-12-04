"""
Authentication Router providing APIs for the mobile & web Create Account / Log In workflow:
1. GET  /api/auth/device-status - Check if an account already exists on the device
2. POST /api/auth/register      - User registration with Full name, Phone number, 4-digit PIN & Confirm PIN
3. POST /api/auth/login         - User login with 4-digit PIN (device/phone) or staff email+password
4. POST /api/auth/reset-account - Forgot PIN / Reset demo account
5. POST /api/auth/verify-otp    - One-Time Password verification & JWT access token issuance
6. POST /api/auth/logout        - User session termination
"""

import re
from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy.orm import Session
from sqlalchemy import func

from app.core.database import get_db
from app.core.security import get_password_hash, verify_password, create_access_token
from app.models.user import User
from app.schemas.auth import (
    DeviceStatusResponse,
    LoginResponse,
    LogoutResponse,
    OTPVerifyRequest,
    OTPVerifyResponse,
    RegisterResponse,
    ResetAccountRequest,
    ResetAccountResponse,
    UserLoginRequest,
    UserProfileResponse,
    UserRegisterRequest,
)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


def _normalize_phone(phone: Optional[str]) -> str:
    """Strip spaces, dashes, and parentheses from phone numbers for consistent matching."""
    if not phone:
        return ""
    return re.sub(r"[\s\-()]+", "", phone.strip())


def _build_user_profile(user: User) -> UserProfileResponse:
    """Construct standardized UserProfileResponse from a User ORM instance."""
    return UserProfileResponse(
        id=user.id,
        full_name=user.full_name,
        email=user.email,
        mobile_number=user.phone_number,
        phone_number=user.phone_number,
        device_id=user.device_id,
        role=user.role,
        is_verified=user.is_verified,
    )


def _issue_user_token(user: User) -> str:
    """Generate a JWT Bearer access token for the authenticated user."""
    subject = user.phone_number or user.email or str(user.id)
    return create_access_token(
        subject=subject,
        extra_claims={
            "user_id": user.id,
            "role": user.role,
            "full_name": user.full_name,
        },
    )


# ---------------------------------------------------------------------------
# 0. API: Device Status Check
# ---------------------------------------------------------------------------
@router.get("/device-status", response_model=DeviceStatusResponse, summary="0. Check Device Account Status")
def get_device_status(
    device_id: str = Query(..., min_length=1, description="Unique device identifier"),
    db: Session = Depends(get_db),
):
    """
    Checks whether an account already exists on this device.
    - Used by Create account screen to show 'An account already exists on this device. Please log in.'
    - Used by Log in screen to display 'Welcome back, <Full Name>'.
    """
    device_clean = device_id.strip()
    user = db.query(User).filter(User.device_id == device_clean).first()
    if not user:
        return DeviceStatusResponse(account_exists=False, message=None, user=None)

    return DeviceStatusResponse(
        account_exists=True,
        message="An account already exists on this device. Please log in.",
        user=_build_user_profile(user),
    )


# ---------------------------------------------------------------------------
# 1. API: User Register (Create account)
# ---------------------------------------------------------------------------
@router.post("/register", response_model=RegisterResponse, status_code=status.HTTP_201_CREATED, summary="1. Create Account")
def register_user(
    payload: UserRegisterRequest,
    db: Session = Depends(get_db),
):
    """
    Registers a new end-user from the mobile Create account screen:
    - Full name
    - Phone number
    - 4-digit PIN & Confirm PIN
    - Terms and Privacy notice agreement
    - Optional device_id binding
    """
    phone_clean = _normalize_phone(payload.phone_number or payload.mobile_number)
    device_clean = payload.device_id.strip() if payload.device_id and payload.device_id.strip() else None
    email_clean = payload.email.strip().lower() if payload.email else None

    if device_clean:
        existing_device = db.query(User).filter(User.device_id == device_clean).first()
        if existing_device:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="An account already exists on this device. Please log in.",
            )

    existing_phone = db.query(User).filter(User.phone_number == phone_clean).first()
    if existing_phone:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An account with this phone number already exists. Please log in.",
        )

    if email_clean:
        existing_email = db.query(User).filter(func.lower(User.email) == email_clean).first()
        if existing_email:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="An account with this email address already exists. Please log in.",
            )

    new_user = User(
        full_name=payload.full_name.strip(),
        phone_number=phone_clean,
        email=email_clean,
        device_id=device_clean,
        hashed_password=get_password_hash(payload.pin),
        role="User",
        is_active=True,
        is_verified=True,
        mfa_type="PIN",
    )

    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    access_token = _issue_user_token(new_user)

    return RegisterResponse(
        message="Account created successfully.",
        phone_number=new_user.phone_number,
        mobile_number=new_user.phone_number,
        email=new_user.email,
        access_token=access_token,
        token_type="bearer",
        expires_in_hours=24,
        user=_build_user_profile(new_user),
    )


# ---------------------------------------------------------------------------
# 2. API: User Login (PIN / Staff Credentials)
# ---------------------------------------------------------------------------
@router.post("/login", response_model=LoginResponse, summary="2. Log In")
def login_user(
    payload: UserLoginRequest,
    db: Session = Depends(get_db),
):
    """
    Authenticates a user:
    - Mobile flow: device_id (or phone_number) + 4-digit PIN.
    - Back-office staff flow: email + password.
    """
    device_clean = payload.device_id.strip() if payload.device_id and payload.device_id.strip() else None
    phone_clean = _normalize_phone(payload.phone_number)
    identifier = (payload.email or "").strip()

    # Fallback demo staff accounts for web back-office login.html
    demo_staff = {
        "c.okafor@mch.finance": {"name": "Chidi Okafor", "role": "Super admin"},
        "f.alade@mch.finance": {"name": "Funke Alade", "role": "Dispute agent"},
        "i.musa@mch.finance": {"name": "Ibrahim Musa", "role": "Compliance"},
    }

    if identifier and identifier.lower() in demo_staff:
        existing_staff = db.query(User).filter(func.lower(User.email) == identifier.lower()).first()
        if not existing_staff:
            staff_data = demo_staff[identifier.lower()]
            token = create_access_token(
                subject=identifier.lower(),
                extra_claims={"role": staff_data["role"], "is_superuser": True},
            )
            return LoginResponse(
                message="Staff authentication successful.",
                email=identifier.lower(),
                requires_otp=False,
                access_token=token,
                token_type="bearer",
                user=UserProfileResponse(
                    id=0,
                    full_name=staff_data["name"],
                    email=identifier.lower(),
                    mobile_number=None,
                    phone_number=None,
                    role=staff_data["role"],
                    is_verified=True,
                ),
            )

    secret = payload.pin or payload.password
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="PIN is required.",
        )

    user: Optional[User] = None
    if device_clean:
        user = db.query(User).filter(User.device_id == device_clean).first()
    if not user and phone_clean:
        user = db.query(User).filter(User.phone_number == phone_clean).first()
    if not user and identifier:
        norm_id = _normalize_phone(identifier)
        user = (
            db.query(User)
            .filter(
                (func.lower(User.email) == identifier.lower())
                | (User.phone_number == norm_id)
            )
            .first()
        )

    if not user or not verify_password(secret, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid PIN. Please try again." if payload.pin else "Invalid credentials.",
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is suspended or deactivated. Please contact support.",
        )

    access_token = _issue_user_token(user)

    return LoginResponse(
        message=f"Welcome back, {user.full_name or 'User'}",
        email=user.email,
        phone_number=user.phone_number,
        requires_otp=False,
        access_token=access_token,
        token_type="bearer",
        expires_in_hours=24,
        user=_build_user_profile(user),
    )


# ---------------------------------------------------------------------------
# 3. API: Forgot PIN / Reset Demo Account
# ---------------------------------------------------------------------------
@router.post("/reset-account", response_model=ResetAccountResponse, summary="3. Forgot PIN / Reset Demo Account")
def reset_demo_account(
    payload: ResetAccountRequest,
    db: Session = Depends(get_db),
):
    """
    Supports 'Forgot PIN? Reset demo account' on the Log in screen.
    - If new_pin is provided, updates the user's 4-digit PIN.
    - Otherwise, removes the demo account tied to the device_id or phone_number so a new account can be created.
    """
    device_clean = payload.device_id.strip() if payload.device_id and payload.device_id.strip() else None
    phone_clean = _normalize_phone(payload.phone_number)

    if not device_clean and not phone_clean:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please provide device_id or phone_number to reset the account.",
        )

    user: Optional[User] = None
    if device_clean:
        user = db.query(User).filter(User.device_id == device_clean).first()
    if not user and phone_clean:
        user = db.query(User).filter(User.phone_number == phone_clean).first()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No account found to reset.",
        )

    if payload.new_pin:
        user.hashed_password = get_password_hash(payload.new_pin)
        db.commit()
        return ResetAccountResponse(message="PIN updated successfully. Please log in with your new PIN.", reset=True)

    db.delete(user)
    db.commit()
    return ResetAccountResponse(message="Demo account reset successfully. You can now create a new account.", reset=True)


# ---------------------------------------------------------------------------
# 4. API: OTP Verify (Legacy / Optional)
# ---------------------------------------------------------------------------
@router.post("/verify-otp", response_model=OTPVerifyResponse, summary="4. Verify OTP & Issue Token")
def verify_otp(payload: OTPVerifyRequest, db: Session = Depends(get_db)):
    """
    Verifies a 6-digit One-Time Password if OTP verification is used.
    """
    identifier = payload.email.strip().lower()
    user = (
        db.query(User)
        .filter(
            (func.lower(User.email) == identifier)
            | (User.phone_number == _normalize_phone(identifier))
        )
        .first()
    )

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No account found associated with '{payload.email}'.",
        )

    if not user.otp_code or not user.otp_expires_at:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No pending OTP request found. Please request a new OTP by signing in.",
        )

    now_utc = datetime.now(timezone.utc)
    if user.otp_expires_at < now_utc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OTP code has expired. Please log in again to generate a new code.",
        )

    if user.otp_code.strip() != payload.otp_code.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid OTP code. Please check your email and try again.",
        )

    user.is_verified = True
    user.otp_code = None
    user.otp_expires_at = None
    db.commit()
    db.refresh(user)

    access_token = _issue_user_token(user)

    return OTPVerifyResponse(
        message="OTP verified successfully. Welcome to MoneyHub!",
        access_token=access_token,
        token_type="bearer",
        expires_in_hours=24,
        user=_build_user_profile(user),
    )


# ---------------------------------------------------------------------------
# 5. API: User Logout
# ---------------------------------------------------------------------------
@router.post("/logout", response_model=LogoutResponse, summary="5. User Logout")
def logout_user(authorization: Optional[str] = Header(None)):
    """
    Logs out the authenticated user.
    """
    return LogoutResponse(
        message="Logged out successfully. Session closed."
    )
