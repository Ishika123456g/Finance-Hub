"""
Pydantic schemas for User Authentication (Phone + 4-Digit PIN Registration, Login, Device Check, and Reset).
Matches the mobile Create account / Log in screen specification.
"""

from typing import Optional
from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator


class UserRegisterRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=150, description="Customer full name", example="Ishika")
    phone_number: Optional[str] = Field(None, min_length=7, max_length=30, description="Customer phone number", example="0803 123 4567")
    mobile_number: Optional[str] = Field(None, min_length=7, max_length=30, description="Alias for phone_number")
    pin: str = Field(..., pattern=r"^\d{4}$", description="4-digit numeric PIN", example="1234")
    confirm_pin: str = Field(..., pattern=r"^\d{4}$", description="Confirm 4-digit numeric PIN", example="1234")
    agree_terms: bool = Field(True, description="Consent to Terms and Privacy notice (draft)") 
    device_id: Optional[str] = Field(None, max_length=255, description="Device identifier to bind account")
    email: Optional[EmailStr] = Field(None, description="Optional customer email address")

    @model_validator(mode="after")
    def validate_registration(self) -> "UserRegisterRequest":
        raw_phone = (self.phone_number or self.mobile_number or "").strip() 
        if not raw_phone:
            raise ValueError("Phone number is required.")
        self.phone_number = raw_phone
        self.mobile_number = raw_phone

        if self.pin != self.confirm_pin:
            raise ValueError("PIN and Confirm PIN do not match.")
        if not self.agree_terms:
            raise ValueError("You must agree to the Terms and Privacy notice to continue.")
        return self


class UserLoginRequest(BaseModel):
    pin: Optional[str] = Field(None, pattern=r"^\d{4}$", description="4-digit numeric PIN", example="1234")
    password: Optional[str] = Field(None, min_length=1, description="Staff account password")
    device_id: Optional[str] = Field(None, max_length=255, description="Device identifier for PIN login")
    phone_number: Optional[str] = Field(None, description="Registered phone number", example="08031234567")
    email: Optional[str] = Field(None, description="Registered email or phone number")


class OTPVerifyRequest(BaseModel):
    email: str = Field(..., description="Registered email or mobile number", example="adewale@example.com")
    otp_code: str = Field(..., min_length=4, max_length=10, description="One-Time Password received", example="123456")
 

class ResetAccountRequest(BaseModel):
    device_id: Optional[str] = Field(None, max_length=255, description="Device identifier to reset") 
    phone_number: Optional[str] = Field(None, description="Registered phone number to reset")
    new_pin: Optional[str] = Field(None, pattern=r"^\d{4}$", description="Optional new 4-digit PIN (if omitted, deletes demo account)")


class UserProfileResponse(BaseModel):
    id: int 
    full_name: Optional[str] = None
    email: Optional[str] = None
    mobile_number: Optional[str] = None
    phone_number: Optional[str] = None 
    device_id: Optional[str] = None
    role: str
    is_verified: bool

    model_config = ConfigDict(from_attributes=True)


class RegisterResponse(BaseModel):
    message: str
    phone_number: str
    mobile_number: str
    email: Optional[str] = None
    access_token: str
    token_type: str = "bearer" 
    expires_in_hours: int = 24
    user: UserProfileResponse


class LoginResponse(BaseModel):
    message: str
    email: Optional[str] = None
    phone_number: Optional[str] = None
    requires_otp: bool = False
    otp_code: Optional[str] = None
    access_token: Optional[str] = None
    token_type: Optional[str] = "bearer"
    expires_in_hours: int = 24
    user: Optional[UserProfileResponse] = None


class DeviceStatusResponse(BaseModel):
    account_exists: bool
    message: Optional[str] = None
    user: Optional[UserProfileResponse] = None


class ResetAccountResponse(BaseModel):
    message: str
    reset: bool = True


class OTPVerifyResponse(BaseModel):
    message: str
    access_token: str
    token_type: str = "bearer"
    expires_in_hours: int = 24
    user: UserProfileResponse


class LogoutResponse(BaseModel):
    message: str = "Logged out successfully."
