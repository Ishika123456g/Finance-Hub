"""
Pydantic schemas for Simulated Utilities (/api/utilities).
"""

from typing import Dict, List, Optional
from pydantic import BaseModel, ConfigDict, Field


class UtilityCatalogResponse(BaseModel):
    networks: List[str]
    data_bundles: Dict[str, float]
    tv_plans: Dict[str, float]
    meter_types: List[str]


class UtilityPurchaseRequest(BaseModel):
    type: str = Field(..., description="airtime | data | electricity | cable")
    account_id: int = Field(..., description="Source linked bank account ID")
    pin: str = Field(..., description="User 4-digit PIN for authorisation")
    network: Optional[str] = Field(None, description="Mobile network (MTN, Airtel, Glo, 9mobile)")
    phone: Optional[str] = Field(None, description="11-digit Nigerian phone number")
    amount: Optional[float] = Field(None, description="Amount in NGN (for airtime/electricity)")
    bundle: Optional[str] = Field(None, description="Data bundle name from catalog")
    meter_type: Optional[str] = Field(None, description="Prepaid or Postpaid")
    meter_number: Optional[str] = Field(None, description="11 to 13 digit electricity meter number")
    plan: Optional[str] = Field(None, description="Cable TV plan name from catalog")
    decoder_number: Optional[str] = Field(None, description="10-digit decoder smartcard number")


class UtilityPurchaseItem(BaseModel):
    id: int
    reference: str
    user_id: int
    account_id: Optional[int] = None
    type: str
    provider: str
    target: str
    item: str
    amount: float
    formatted_amount: str
    token: Optional[str] = None
    status: str
    created_at: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class UtilityPurchaseResponse(BaseModel):
    success: bool = True
    message: str
    purchase: UtilityPurchaseItem
    remaining_balance: float
    formatted_remaining_balance: str

