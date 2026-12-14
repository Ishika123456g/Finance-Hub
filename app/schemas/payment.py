"""
Pydantic schemas for Payments, Simulated Transfers, Risk Nudges, and Beneficiaries.
"""

from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Beneficiary Schemas
# ---------------------------------------------------------------------------
class BeneficiaryBase(BaseModel):
    name: str = Field(..., description="Payee full name or entity name")
    bank_name: str = Field(..., description="Bank name or Biller")
    bank_code: Optional[str] = Field(None, description="Bank code")
    account_number: str = Field(..., description="Account or meter number")


class BeneficiaryCreate(BeneficiaryBase):
    user_id: Optional[int] = Field(None, description="Ignored; user is resolved from JWT token")


class BeneficiaryResponse(BeneficiaryBase):
    id: int
    user_id: int
    initials: Optional[str] = None
    verified: bool = False
    is_active: bool = True
    created_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class BeneficiaryDeleteResponse(BaseModel):
    success: bool = True
    message: str
    id: int


class VerifyAccountRequest(BaseModel):
    account_number: str = Field(..., description="10-digit Nigerian bank account number")
    name: str = Field(..., min_length=1, description="Intended payee name to match")
    bank_code: Optional[str] = Field(None, description="Optional Nigerian bank code for Mono Lookup")


class VerifyAccountResponse(BaseModel):
    account_number: str
    registered_name: Optional[str] = None
    match: bool
    message: str


# ---------------------------------------------------------------------------
# Risk, Review & Two-Step Payment Lifecycle Schemas
# ---------------------------------------------------------------------------
class RiskAssessmentResponse(BaseModel):
    level: str
    warnings: List[str]


class AccountSummary(BaseModel):
    id: int
    bank_name: str
    account_number: Optional[str] = None
    account_name: Optional[str] = None
    balance: float
    currency: str = "NGN"


class PayeeSummary(BaseModel):
    kind: str
    name: str
    bank_name: str
    account_number: Optional[str] = None
    beneficiary_id: Optional[int] = None
    dest_account_id: Optional[int] = None


class PaymentReviewRequest(BaseModel):
    from_account_id: int = Field(..., description="Source linked bank account ID")
    kind: str = Field("person", description="Transfer kind: 'person' or 'own'")
    dest_account_id: Optional[int] = Field(None, description="Destination linked bank account ID (for 'own' kind)")
    beneficiary_id: Optional[int] = Field(None, description="Saved beneficiary ID")
    beneficiary_name: Optional[str] = Field(None, description="New payee full name")
    beneficiary_bank: Optional[str] = Field(None, description="New payee bank name")
    beneficiary_account: Optional[str] = Field(None, description="New payee 10-digit account number")
    amount: float = Field(..., description="Transfer amount in NGN (>= 1)")
    narration: Optional[str] = Field(None, description="Transfer narration / note")
    note: Optional[str] = Field(None, description="Alias for narration")
    urgent: bool = Field(False, description="True if sender reports being rushed")


class PaymentReviewResponse(BaseModel):
    risk: RiskAssessmentResponse
    fee: float
    from_account: AccountSummary = Field(..., serialization_alias="from")
    to: PayeeSummary
    amount: float

    model_config = ConfigDict(populate_by_name=True)


class PaymentInitiateRequest(PaymentReviewRequest):
    save_beneficiary: bool = Field(False, description="Save new payee on successful authorisation")


class BankSessionInfo(BaseModel):
    bank_name: str
    authorise_url_hint: str
    expires_at: str
    simulated: bool = True


class PaymentRecordResponse(BaseModel):
    id: int
    reference: str
    user_id: int
    kind: str = "person"
    account_id: Optional[int] = None
    dest_account_id: Optional[int] = None
    from_account_name: Optional[str] = None
    from_bank_name: Optional[str] = None
    from_account_number: Optional[str] = None
    beneficiary_id: Optional[int] = None
    beneficiary_name: str
    beneficiary_bank: str
    beneficiary_account: str
    amount: float
    currency: str = "NGN"
    currency_symbol: str = "₦"
    formatted_amount: str
    note: Optional[str] = None
    status: str
    tries: int = 0
    reason: Optional[str] = None
    can_resume: bool = False
    expires_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class PaymentInitiateResponse(BaseModel):
    success: bool = True
    message: str
    payment: PaymentRecordResponse
    bank_session: BankSessionInfo
    risk: RiskAssessmentResponse


class PaymentAuthoriseRequest(BaseModel):
    code: str = Field(..., description="6-digit simulated bank authorisation code")


class PaymentActionResponse(BaseModel):
    success: bool
    message: str
    status: str
    payment: PaymentRecordResponse
    remaining_balance: Optional[float] = None
    formatted_remaining_balance: Optional[str] = None


# ---------------------------------------------------------------------------
# Legacy Send / Transfer List Schemas
# ---------------------------------------------------------------------------
class SendMoneyRequest(BaseModel):
    user_id: Optional[int] = Field(None, description="Ignored; user is resolved from JWT token")
    from_account_id: int = Field(..., description="Source linked bank account ID")
    beneficiary_id: Optional[int] = Field(None, description="Saved beneficiary ID (if selecting saved payee)")
    beneficiary_name: Optional[str] = Field(None, description="Direct payee name")
    beneficiary_bank: Optional[str] = Field(None, description="Direct payee bank name")
    beneficiary_account: Optional[str] = Field(None, description="Direct payee account number")
    save_beneficiary: Optional[bool] = Field(False, description="Whether to save this new payee for future use")
    amount: float = Field(..., gt=0, description="Transfer amount in NGN (must be greater than 0)")
    note: Optional[str] = Field(None, description="Optional note or reference")


class TransferItemResponse(BaseModel):
    id: int
    reference: str
    user_id: int
    account_id: Optional[int] = None
    from_account_name: Optional[str] = None
    from_bank_name: Optional[str] = None
    from_account_number: Optional[str] = None
    beneficiary_id: Optional[int] = None
    beneficiary_name: str
    beneficiary_bank: str
    beneficiary_account: str
    amount: float
    currency: str = "NGN"
    currency_symbol: str = "₦"
    formatted_amount: str
    note: Optional[str] = None
    status: str = "completed"
    created_at: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class SendMoneyResponse(BaseModel):
    success: bool = True
    message: str
    transfer: TransferItemResponse
    remaining_balance: float
    formatted_remaining_balance: str


class TransferListResponse(BaseModel):
    status: str = "success"
    total_transfers: int
    total_sent_amount: float
    formatted_total_sent: str
    transfers: List[TransferItemResponse]
