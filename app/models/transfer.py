"""
Transfer / Payment database model for FinanceHub.
Represents simulated money transfers between accounts and beneficiaries,
including two-step simulated bank authorisation lifecycle.
"""

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String, func
from sqlalchemy.orm import relationship
from app.core.database import Base


class Transfer(Base):
    __tablename__ = "transfers"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    reference = Column(String(100), unique=True, index=True, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    account_id = Column(Integer, ForeignKey("user_bank_accounts.id", ondelete="SET NULL"), nullable=True, index=True)
    dest_account_id = Column(Integer, ForeignKey("user_bank_accounts.id", ondelete="SET NULL"), nullable=True, index=True)
    beneficiary_id = Column(Integer, ForeignKey("beneficiaries.id", ondelete="SET NULL"), nullable=True, index=True)

    kind = Column(String(20), default="person", nullable=False)  # "person" | "own"
    beneficiary_name = Column(String(255), nullable=True)
    beneficiary_bank = Column(String(150), nullable=True)
    beneficiary_account = Column(String(50), nullable=True)
    save_beneficiary = Column(Boolean, default=False, nullable=False)

    amount = Column(Float, nullable=False)
    currency = Column(String(10), default="NGN", nullable=False)
    note = Column(String(255), nullable=True)
    status = Column(String(50), default="AWAITING_AUTH", nullable=False)  # AWAITING_AUTH, AUTHORISED, DECLINED, CANCELLED, EXPIRED, completed
    tries = Column(Integer, default=0, nullable=False)
    reason = Column(String(255), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    user = relationship("User", back_populates="transfers")
    account = relationship("UserBankAccount", foreign_keys=[account_id])
    dest_account = relationship("UserBankAccount", foreign_keys=[dest_account_id])
    beneficiary = relationship("Beneficiary", back_populates="transfers")

    def __repr__(self):
        return f"<Transfer id={self.id} ref='{self.reference}' kind='{self.kind}' amount={self.amount} status='{self.status}'>"
