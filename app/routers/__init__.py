"""
FastAPI route modules for FinanceHub.
"""

from app.routers.auth import router as auth_router
from app.routers.institution import (
    router as institution_router,
    public_router as public_institution_router,
)
from app.routers.user_institution import router as user_institution_router
from app.routers.customer import (
    router as customer_router,
    public_admin_router as public_customer_router,
)
from app.routers.consent import (
    router as consent_router,
    public_admin_router as public_consent_router,
)
from app.routers.mono import router as mono_router, accounts_router
from app.routers.activity import router as activity_router, transactions_router
from app.routers.insights import router as insights_router
from app.routers.payment import router as payment_router
from app.routers.utility import router as utility_router

__all__ = [
    "auth_router",
    "institution_router",
    "public_institution_router",
    "customer_router",
    "public_customer_router",
    "consent_router",
    "public_consent_router",
    "user_institution_router",
    "mono_router",
    "accounts_router",
    "activity_router",
    "transactions_router",
    "insights_router",
    "payment_router",
    "utility_router",
]

