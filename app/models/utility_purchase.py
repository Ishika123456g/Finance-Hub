"""
UtilityPurchase database model for FinanceHub / MoneyHub.
Stores simulated airtime, data, electricity, and cable TV purchases.
"""

from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, String, func
from sqlalchemy.orm import relationship
from app.core.database import Base


class UtilityPurchase(Base):
    __tablename__ = "utility_purchases"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    reference = Column(String(100), unique=True, index=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    account_id = Column(Integer, ForeignKey("user_bank_accounts.id", ondelete="SET NULL"), nullable=True, index=True)

    type = Column(String(30), nullable=False)  # airtime | data | electricity | cable
    provider = Column(String(100), nullable=False)
    target = Column(String(100), nullable=False)  # phone / meter_number / decoder_number
    item = Column(String(150), nullable=False)
    amount = Column(Float, nullable=False)
    token = Column(String(100), nullable=True)
    status = Column(String(30), default="SUCCESS", nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    user = relationship("User")
    account = relationship("UserBankAccount")

    def __repr__(self):
        return f"<UtilityPurchase id={self.id} ref='{self.reference}' type='{self.type}' amount={self.amount}>"

