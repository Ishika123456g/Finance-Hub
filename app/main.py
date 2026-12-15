"""
FinanceHub FastAPI Application Entrypoint.
"""

import os
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles 
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, EmailStr
    
BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"

app = FastAPI(
    title="FinanceHub API",
    description="Multi-banking aggregation, intelligence, decisions, and administrative platform.", 
    version="1.0.0", 
    docs_url="/docs", 
    redoc_url="/redoc",
)

# CORS Middleware configuration
app.add_middleware(
    CORSMiddleware, 
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
) 
    
# Mount static frontend directory if it exists 
if FRONTEND_DIR.exists():  
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")
    if (FRONTEND_DIR / "assets").exists():
        app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIR / "assets")), name="assets")




# ---------------------------------------------------------------------------
# Template & Page Serving Routes
# ---------------------------------------------------------------------------
@app.get("/", include_in_schema=False)
def root():
    """Default root redirects to login or serves login page."""
    login_path = FRONTEND_DIR / "login.html"
    if login_path.exists(): 
        return FileResponse(str(login_path))
    return RedirectResponse(url="/docs") 

    
@app.get("/login", include_in_schema=False) 
@app.get("/login.html", include_in_schema=False)
def serve_login():
    """Serves the Admin Staff Login template."""
    return FileResponse(str(FRONTEND_DIR / "login.html")) 
    

@app.get("/dashboard", include_in_schema=False)
@app.get("/dashboard.html", include_in_schema=False)
def serve_dashboard():
    """Serves the Admin Dashboard (Overview) page."""
    return FileResponse(str(FRONTEND_DIR / "dashboard.html"))


@app.get("/admin", include_in_schema=False) 
@app.get("/admin.html", include_in_schema=False)
def serve_admin():
    """Serves the Full Admin Panel Console."""
    return FileResponse(str(FRONTEND_DIR / "admin.html"))


@app.get("/customers", include_in_schema=False) 
@app.get("/customer", include_in_schema=False)
@app.get("/customer.html", include_in_schema=False)
@app.get("/customers.html", include_in_schema=False) 
def serve_customers():
    """Serves the Customer Management page."""
    return FileResponse(str(FRONTEND_DIR / "customer.html"))


@app.get("/consents", include_in_schema=False)
@app.get("/consent", include_in_schema=False)
@app.get("/consent.html", include_in_schema=False)
@app.get("/consents.html", include_in_schema=False)
def serve_consents():
    """Serves the Consent Register page."""
    return FileResponse(str(FRONTEND_DIR / "consent.html"))


@app.get("/institutions", include_in_schema=False)
@app.get("/institutional", include_in_schema=False)
@app.get("/institutional.html", include_in_schema=False) 
@app.get("/institutions.html", include_in_schema=False)
def serve_institutions():
    """Serves the Institutions & Connections page.""" 
    return FileResponse(str(FRONTEND_DIR / "institutional.html"))
    

@app.get("/mono-demo", include_in_schema=False)
@app.get("/mono-demo.html", include_in_schema=False) 
def serve_mono_demo():
    """Serves the Interactive Mono Sandbox Demo page."""
    return FileResponse(str(FRONTEND_DIR / "mono-demo.html")) 


@app.get("/mono-connect", include_in_schema=False)
@app.get("/mono-connect.html", include_in_schema=False)
def serve_mono_connect(): 
    """Serves the Mobile WebView Mono Bank Connect page."""
    return FileResponse(str(FRONTEND_DIR / "mono-connect.html"))


@app.get("/pay-demo", include_in_schema=False)
@app.get("/pay-demo.html", include_in_schema=False)
def serve_pay_demo():
    """Serves the Interactive Simulated Pay Demo page."""
    return FileResponse(str(FRONTEND_DIR / "pay-demo.html"))


@app.get("/app-demo", include_in_schema=False)
@app.get("/app-demo.html", include_in_schema=False)
def serve_app_demo():
    """Serves the End-to-End Mobile App Simulator & API Reference page."""
    return FileResponse(str(FRONTEND_DIR / "app-demo.html"))


@app.get("/mono-callback", include_in_schema=False)
def serve_mono_callback(status: str = "linked", reason: str = ""):
    """Clean WebView callback page after Mono Connect redirect."""
    is_ok = status.lower() == "linked"
    title = "Bank Linked Successfully" if is_ok else "Bank Linking Incomplete"
    msg = (
        "Your bank account has been connected. You can close this window and return to the app."
        if is_ok
        else f"Connection status: {status} {reason}".strip()
    )
    color = "#4cc2ac" if is_ok else "#f28b82"
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title} · FinanceHub</title>
  <style>
    body {{ margin:0; font-family: -apple-system, sans-serif; background:#0e1514; color:#e6efed; display:flex; align-items:center; justify-content:center; min-height:100vh; padding:24px; text-align:center; }}
    .card {{ background:#162120; border:1px solid #223230; border-radius:16px; padding:32px 24px; max-width:380px; width:100%; }}
    .badge {{ display:inline-block; padding:6px 14px; border-radius:999px; font-size:12px; font-weight:600; color:{color}; border:1px solid {color}; margin-bottom:16px; }}
    h1 {{ font-size:20px; margin:0 0 10px; }}
    p {{ font-size:14px; color:#97a8a4; line-height:1.5; margin:0; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="badge">{status.upper()}</div>
    <h1>{title}</h1>
    <p>{msg}</p>
  </div>
</body>
</html>"""
    return HTMLResponse(content=html)



 
from app.core.database import Base, engine
from app.routers import ( 
    auth_router,
    institution_router,
    public_institution_router, 
    customer_router,
    public_customer_router,
    consent_router,
    public_consent_router,
    user_institution_router,
    mono_router,
    accounts_router,
    activity_router,
    transactions_router,
    insights_router,
    payment_router,
    utility_router,
)   
    

# Include Routers
app.include_router(auth_router)  
app.include_router(institution_router) 
app.include_router(public_institution_router)
app.include_router(customer_router)
app.include_router(public_customer_router)
app.include_router(consent_router)
app.include_router(public_consent_router)
app.include_router(user_institution_router)  
app.include_router(mono_router)
app.include_router(accounts_router)
app.include_router(activity_router)
app.include_router(transactions_router)
app.include_router(insights_router)
app.include_router(payment_router)
app.include_router(utility_router)




@app.on_event("startup")
def startup_event():
    """Ensure database tables and incremental columns are created on app startup."""
    try:
        Base.metadata.create_all(bind=engine)
        if engine.dialect.name == "postgresql":
            from sqlalchemy import text
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS device_id VARCHAR(255)"))
                conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_device_id ON users (device_id)"))
                conn.execute(text("ALTER TABLE users ALTER COLUMN email DROP NOT NULL"))
                conn.execute(text("ALTER TABLE beneficiaries ADD COLUMN IF NOT EXISTS verified BOOLEAN NOT NULL DEFAULT FALSE"))
                conn.execute(text("ALTER TABLE beneficiaries ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE"))
                conn.execute(text("ALTER TABLE transfers ADD COLUMN IF NOT EXISTS kind VARCHAR(20) NOT NULL DEFAULT 'person'"))
                conn.execute(text("ALTER TABLE transfers ADD COLUMN IF NOT EXISTS dest_account_id INTEGER REFERENCES user_bank_accounts(id) ON DELETE SET NULL"))
                conn.execute(text("ALTER TABLE transfers ADD COLUMN IF NOT EXISTS beneficiary_name VARCHAR(255)"))
                conn.execute(text("ALTER TABLE transfers ADD COLUMN IF NOT EXISTS beneficiary_bank VARCHAR(150)"))
                conn.execute(text("ALTER TABLE transfers ADD COLUMN IF NOT EXISTS beneficiary_account VARCHAR(50)"))
                conn.execute(text("ALTER TABLE transfers ADD COLUMN IF NOT EXISTS save_beneficiary BOOLEAN NOT NULL DEFAULT FALSE"))
                conn.execute(text("ALTER TABLE transfers ADD COLUMN IF NOT EXISTS tries INTEGER NOT NULL DEFAULT 0"))
                conn.execute(text("ALTER TABLE transfers ADD COLUMN IF NOT EXISTS reason VARCHAR(255)"))
                conn.execute(text("ALTER TABLE transfers ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ"))
                conn.execute(text("ALTER TABLE transfers ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"))
    except Exception as e:
        print(f"Startup DB init notice: {e}")


# ---------------------------------------------------------------------------
# System Endpoints
# ---------------------------------------------------------------------------
@app.get("/health", tags=["System"])
def health_check():  
    """
    Service health check endpoint.
    """
    return { 
        "status": "healthy",
        "service": "FinanceHub API",
        "version": "1.0.0",
    }
