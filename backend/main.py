from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy.exc import OperationalError, IntegrityError
from sqlalchemy import text
from database import Base, engine, get_db
from models import User, Client, Loan, AuditLog
from schemas import (
    UserCreate, ClientCreate, ClientUpdate, ClientResponse,
    LoanCreate, AuditLogResponse
)
from auth import hash_password, verify_password, create_access_token, decode_access_token
from fastapi.security import OAuth2PasswordRequestForm, OAuth2PasswordBearer
from fastapi.responses import FileResponse
from scoring import calculate_credit_risk
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
import logging
import os
import uuid
from datetime import datetime
from typing import List, Optional
import dashboard

log = logging.getLogger("ccms.api")

# Define the FastAPI app early so routers and middleware can attach to it
app = FastAPI(
    title="Atijari Bank - Client Management API",
    description="Secure API for managing Atijari Bank clients and loan applications",
    version="2.0.0"
)

app.include_router(dashboard.router)
# Inside app/main.py
import etl

app.include_router(etl.router)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")

Base.metadata.create_all(bind=engine)

def _migrate_clients_table():
    """Add missing columns to clients table if it has old schema (no data loss)."""
    try:
        with engine.connect() as conn:
            result = conn.execute(text("PRAGMA table_info(clients)"))
            rows = result.fetchall()
            if not rows:
                return
            existing = {row[1] for row in rows}
            new_columns = [
                ("date_of_birth", "TEXT"),
                ("national_id", "TEXT"),
                ("phone_number", "TEXT"),
                ("email", "TEXT"),
                ("address", "TEXT"),
                ("city", "TEXT"),
                ("postal_code", "TEXT"),
                ("country", "TEXT"),
                ("account_number", "TEXT"),
                ("account_balance", "REAL"),
                ("credit_score", "INTEGER"),
                ("employment_status", "TEXT"),
                ("employer_name", "TEXT"),
                ("occupation", "TEXT"),
                ("status", "TEXT"),
                ("registration_date", "TEXT"),
                ("last_updated", "TEXT"),
                ("notes", "TEXT"),
            ]
            for col_name, col_type in new_columns:
                if col_name not in existing:
                    conn.execute(text(f'ALTER TABLE clients ADD COLUMN "{col_name}" {col_type}'))
                    conn.commit()
    except Exception as e:
        log.error("clients table migration failed: %s", e)

_migrate_clients_table()

def _migrate_loans_table():
    """Add PD/LGD/EAD/created_at columns to older loan tables without data loss."""
    try:
        with engine.connect() as conn:
            result = conn.execute(text("PRAGMA table_info(loans)"))
            rows = result.fetchall()
            if not rows:
                return
            existing = {row[1] for row in rows}
            new_columns = [
                ("probability_of_default", "REAL"),
                ("loss_given_default", "REAL"),
                ("exposure_at_default", "REAL"),
                ("created_at", "TEXT"),
            ]
            for col_name, col_type in new_columns:
                if col_name not in existing:
                    conn.execute(text(f'ALTER TABLE loans ADD COLUMN "{col_name}" {col_type}'))
                    conn.commit()
    except Exception as e:
        log.error("loans table migration failed: %s", e)

_migrate_loans_table()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:8501", "http://127.0.0.1:8501"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────

DB_SCHEMA_MSG = (
    "Database schema is outdated. Fix: 1) Stop the backend (Ctrl+C), "
    "2) Delete the file backend/bank.db, 3) Restart the backend."
)

def _write_audit(db: Session, user_id: Optional[int], action: str, details: str):
    try:
        entry = AuditLog(user_id=user_id, action=action, details=details)
        db.add(entry)
        db.commit()
    except Exception as e:
        log.error("Audit log write failed (action=%s): %s", action, e)

# get_current_user and require_admin MUST be defined before any route that uses
# them as default arguments — Python evaluates defaults at function-definition time.
def get_current_user(token: str = Depends(oauth2_scheme)):
    """
    Returns the decoded token payload dict with keys: sub, role, user_id.
    Raises 401 if token is invalid.
    """
    payload = decode_access_token(token)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload  # {"sub": username, "role": role, "user_id": id}


def require_admin(current_user=Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return current_user


def _client_to_dict(client):
    """Convert Client ORM to JSON-safe dict."""
    d = {
        "id": client.id,
        "full_name": client.full_name,
        "client_type": client.client_type,
        "income": client.income,
        "region": getattr(client, "region", None),
        "phone_number": getattr(client, "phone_number", None),
        "email": getattr(client, "email", None),
        "address": getattr(client, "address", None),
        "city": getattr(client, "city", None),
        "postal_code": getattr(client, "postal_code", None),
        "country": getattr(client, "country", None),
        "national_id": getattr(client, "national_id", None),
        "account_number": getattr(client, "account_number", None),
        "account_balance": getattr(client, "account_balance", None),
        "credit_score": getattr(client, "credit_score", None),
        "employment_status": getattr(client, "employment_status", None),
        "employer_name": getattr(client, "employer_name", None),
        "occupation": getattr(client, "occupation", None),
        "status": getattr(client, "status", None),
        "notes": getattr(client, "notes", None),
    }
    for attr in ("date_of_birth", "registration_date", "last_updated"):
        val = getattr(client, attr, None)
        d[attr] = val.isoformat() if hasattr(val, "isoformat") else val
    return d

# ─────────────────────────────────────────
# Auth
# ─────────────────────────────────────────

@app.post("/register/", status_code=status.HTTP_201_CREATED)
def register(
    user: UserCreate,
    db: Session = Depends(get_db),
    current_user=Depends(require_admin),   # admin-only: only admins may create accounts
):
    if db.query(User).filter(User.username == user.username).first():
        raise HTTPException(status_code=400, detail="Username already exists")
    allowed_roles = {"admin", "agent"}
    role = user.role if user.role in allowed_roles else "agent"
    try:
        hashed = hash_password(user.password)
        db_user = User(username=user.username, hashed_pw=hashed, role=role)
        db.add(db_user)
        db.commit()
        db.refresh(db_user)
        _write_audit(
            db, current_user.get("user_id"), "REGISTER",
            f"Admin '{current_user.get('sub')}' created user '{user.username}' (role={role})"
        )
        return {"message": "Success", "username": db_user.username, "role": role}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/token")
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == form_data.username).first()
    if not user or not verify_password(form_data.password, user.hashed_pw):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = create_access_token({"sub": user.username, "role": user.role, "user_id": user.id})
    _write_audit(db, user.id, "LOGIN", f"User '{user.username}' logged in")
    return {"access_token": token, "token_type": "bearer"}


@app.get("/health")
def health_check():
    """System health — DB connectivity and active model type."""
    from scoring import _load_ml_artifact
    try:
        db = next(get_db())
        db.execute(text("SELECT 1"))
        db_status = "connected"
    except Exception:
        db_status = "error"
    artifact = _load_ml_artifact()
    return {
        "status": "ok" if db_status == "connected" else "degraded",
        "database": db_status,
        "model": "ml" if artifact else "scorecard",
        "model_version": artifact.get("model_version") if artifact else "CCMS-scorecard-v1.0",
        "api_version": "2.0.0",
    }


@app.get("/model/info/")
def model_info(current_user=Depends(get_current_user)):
    """Active model version and training metrics."""
    from scoring import _load_ml_artifact
    artifact = _load_ml_artifact()
    if artifact is None:
        return {
            "mode": "scorecard",
            "version": "CCMS-scorecard-v1.0",
            "metrics": None,
        }
    return {
        "mode": "ml",
        "version": artifact.get("model_version", "CCMS-ML-v1.0"),
        "metrics": artifact.get("metrics", {}),
        "decision_threshold": artifact.get("decision_threshold", 0.30),
        "feature_columns": artifact.get("feature_columns", []),
    }

# ─────────────────────────────────────────
# Clients
# ─────────────────────────────────────────

@app.post("/clients/", status_code=status.HTTP_201_CREATED, response_model=ClientResponse)
def add_client(
    client_data: ClientCreate,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    try:
        if client_data.national_id:
            existing = db.query(Client).filter(Client.national_id == client_data.national_id).first()
            if existing:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Client with this National ID already exists"
                )

        account_number = client_data.account_number
        if not account_number:
            account_number = f"ATJ{str(uuid.uuid4().int)[:10]}"
            while db.query(Client).filter(Client.account_number == account_number).first():
                account_number = f"ATJ{str(uuid.uuid4().int)[:10]}"

        client = Client(
            full_name=client_data.full_name,
            date_of_birth=client_data.date_of_birth,
            national_id=client_data.national_id,
            phone_number=client_data.phone_number,
            email=client_data.email,
            address=client_data.address,
            city=client_data.city,
            region=client_data.region,
            postal_code=client_data.postal_code,
            country=client_data.country,
            client_type=client_data.client_type,
            account_number=account_number,
            account_balance=client_data.account_balance or 0.0,
            credit_score=client_data.credit_score,
            income=client_data.income,
            employment_status=client_data.employment_status,
            employer_name=client_data.employer_name,
            occupation=client_data.occupation,
            status=client_data.status or "Active",
            notes=client_data.notes
        )
        db.add(client)
        db.commit()
        db.refresh(client)
        _write_audit(
            db, current_user.get("user_id"), "ADD_CLIENT",
            f"Client '{client.full_name}' (ID:{client.id}) added by {current_user.get('sub')}"
        )
        return client
    except HTTPException:
        raise
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=400, detail="Email or National ID already in use")
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to create client: {str(e)}")


@app.get("/clients/")
def get_clients(db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    try:
        clients = db.query(Client).all()
        return [_client_to_dict(c) for c in clients]
    except OperationalError as e:
        if "no such column" in str(e).lower():
            raise HTTPException(status_code=500, detail=DB_SCHEMA_MSG)
        raise HTTPException(status_code=500, detail=f"Database error: {str(e)}")


# mass_analysis MUST be defined before /{client_id} — FastAPI matches routes in
# definition order and would otherwise treat "mass_analysis" as a client_id value.
@app.get("/clients/mass_analysis/")
def clients_mass_analysis(
    amount: float = 50000.0,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    clients = db.query(Client).order_by(Client.id).all()
    summary = {"Approved": 0, "Pending": 0, "Rejected": 0}
    results = []

    for client in clients:
        income = client.income or 0
        credit_score = client.credit_score or 500
        employment_status = client.employment_status or "Employed"
        account_balance = client.account_balance or 0

        risk = calculate_credit_risk(
            income=income,
            amount=amount,
            credit_score=credit_score,
            employment_status=employment_status,
            account_balance=account_balance,
        )

        recommendation = risk.get("recommendation", "Pending")
        summary[recommendation] = summary.get(recommendation, 0) + 1

        results.append({
            "client_id": client.id,
            "full_name": client.full_name,
            "credit_score": credit_score,
            "income": income,
            "account_balance": account_balance,
            "employment_status": employment_status,
            "requested_amount": amount,
            "recommendation": recommendation,
            "probability_of_default": risk.get("probability_of_default", 0),
            "loss_given_default": risk.get("loss_given_default", 0),
            "exposure_at_default": risk.get("exposure_at_default", 0),
            "expected_loss": risk.get("expected_loss", 0),
            "debt_ratio": risk.get("debt_ratio", 0),
            "loan_to_income": risk.get("loan_to_income", 0),
        })

    return {
        "amount": amount,
        "total_clients": len(results),
        "summary": summary,
        "results": results,
    }


@app.get("/clients/{client_id}")
def get_client(client_id: int, db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    client = db.query(Client).filter(Client.id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    return _client_to_dict(client)


@app.put("/clients/{client_id}", response_model=ClientResponse)
def update_client(
    client_id: int,
    client_data: ClientUpdate,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    """Update selected fields of an existing client."""
    client = db.query(Client).filter(Client.id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    try:
        updated_fields = []
        for field, value in client_data.dict(exclude_unset=True).items():
            if value is not None:
                setattr(client, field, value)
                updated_fields.append(field)
        db.commit()
        db.refresh(client)
        _write_audit(
            db, current_user.get("user_id"), "UPDATE_CLIENT",
            f"Client ID:{client_id} updated fields: {', '.join(updated_fields)} by {current_user.get('sub')}"
        )
        return client
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to update client: {str(e)}")


@app.delete("/clients/{client_id}", status_code=status.HTTP_200_OK)
def delete_client(
    client_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    """Delete a client and all their associated loans (admin only)."""
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only admins can delete clients")
    client = db.query(Client).filter(Client.id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    try:
        client_name = client.full_name
        # Delete associated loans first
        db.query(Loan).filter(Loan.client_id == client_id).delete()
        db.delete(client)
        db.commit()
        _write_audit(
            db, current_user.get("user_id"), "DELETE_CLIENT",
            f"Client '{client_name}' (ID:{client_id}) deleted by {current_user.get('sub')}"
        )
        return {"message": f"Client '{client_name}' and their loans deleted successfully"}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to delete client: {str(e)}")

# ─────────────────────────────────────────
# Loans
# ─────────────────────────────────────────

@app.get("/loans/preview/")
def preview_loan(
    client_id: int,
    amount: float,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    """
    Run the scoring model and return a full risk analysis WITHOUT saving anything.
    The admin uses this to review the decision before confirming.
    """
    client = db.query(Client).filter(Client.id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")

    income = client.income or 0
    credit_score = client.credit_score or 500
    employment_status = client.employment_status or "Employed"

    risk = calculate_credit_risk(
        income=income,
        amount=amount,
        credit_score=credit_score,
        employment_status=employment_status,
        account_balance=client.account_balance or 0
    )

    LGD = risk["loss_given_default"]
    pd = risk["probability_of_default"]
    expected_loss = risk["expected_loss"]

    # Debt ratio
    monthly_installment = amount / 12
    debt_ratio = monthly_installment / income if income > 0 else 1.0

    # Credit rating label
    if credit_score >= 750:
        credit_rating = "Excellent"
    elif credit_score >= 700:
        credit_rating = "Good"
    elif credit_score >= 600:
        credit_rating = "Fair"
    elif credit_score >= 500:
        credit_rating = "Poor"
    else:
        credit_rating = "Very Poor"

    return {
        "client_id": client_id,
        "client_name": client.full_name,
        "amount": amount,
        "recommendation": risk["recommendation"],
        "model_version": risk["model_version"],
        "probability_of_default": risk["probability_of_default"],
        "expected_loss": expected_loss,
        "loss_given_default": LGD,
        "exposure_at_default": risk["exposure_at_default"],
        "debt_ratio": round(debt_ratio, 4),
        "loan_to_income": risk["loan_to_income"],
        "balance_coverage": risk["balance_coverage"],
        "monthly_installment": round(monthly_installment, 2),
        "income": income,
        "credit_score": credit_score,
        "credit_rating": risk["credit_rating"],
        "employment_status": employment_status,
        "risk_factors": risk["risk_factors"],
        "positive_factors": risk["positive_factors"],
    }


@app.post("/loans/", status_code=status.HTTP_201_CREATED)
def add_loan(
    loan_data: LoanCreate,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    client = db.query(Client).filter(Client.id == loan_data.client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")

    # ── Use scoring.py for the decision ──
    income = client.income or 0
    credit_score = client.credit_score or 500
    employment_status = client.employment_status or "Employed"

    risk = calculate_credit_risk(
        income=income,
        amount=loan_data.amount,
        credit_score=credit_score,
        employment_status=employment_status,
        account_balance=client.account_balance or 0
    )

    # Expected loss = amount × LGD (40%) × PD
    loan_status = risk["recommendation"]
    probability_of_default = risk["probability_of_default"]

    try:
        loan = Loan(
            client_id=loan_data.client_id,
            amount=loan_data.amount,
            status=loan_status,
            probability_of_default=probability_of_default,
            loss_given_default=risk["loss_given_default"],
            exposure_at_default=risk["exposure_at_default"],
            expected_loss=risk["expected_loss"],
            model_version=risk.get("model_version"),
        )
        db.add(loan)
        db.commit()
        db.refresh(loan)
        _write_audit(
            db, current_user.get("user_id"), "ADD_LOAN",
            f"Loan ID:{loan.id} for client {loan_data.client_id} — {loan_status} "
            f"(PD={probability_of_default:.2%}) by {current_user.get('sub')}"
        )
        return {
            "id": loan.id,
            "client_id": loan.client_id,
            "amount": loan.amount,
            "status": loan.status,
            "expected_loss": loan.expected_loss,
            "probability_of_default": loan.probability_of_default,
            "loss_given_default": loan.loss_given_default,
            "exposure_at_default": loan.exposure_at_default,
            "model_version": risk["model_version"],
            "message": f"Loan {loan_status.lower()} (Risk score PD: {probability_of_default:.1%})"
        }
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail="Failed to create loan")


@app.get("/loans/")
def get_loans(db: Session = Depends(get_db), current_user=Depends(get_current_user)):
    loans = db.query(Loan).all()
    return [
        {
            "id": l.id,
            "client_id": l.client_id,
            "amount": l.amount,
            "status": l.status,
            "probability_of_default": l.probability_of_default,
            "loss_given_default": l.loss_given_default,
            "exposure_at_default": l.exposure_at_default,
            "expected_loss": l.expected_loss,
            "created_at": l.created_at.isoformat() if l.created_at else None,
        }
        for l in loans
    ]


@app.delete("/loans/{loan_id}", status_code=status.HTTP_200_OK)
def delete_loan(
    loan_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    """Delete a specific loan (admin only)."""
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only admins can delete loans")
    loan = db.query(Loan).filter(Loan.id == loan_id).first()
    if not loan:
        raise HTTPException(status_code=404, detail="Loan not found")
    try:
        db.delete(loan)
        db.commit()
        _write_audit(
            db, current_user.get("user_id"), "DELETE_LOAN",
            f"Loan ID:{loan_id} deleted by {current_user.get('sub')}"
        )
        return {"message": f"Loan {loan_id} deleted successfully"}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to delete loan: {str(e)}")

# ─────────────────────────────────────────
# Audit Logs (admin only)
# ─────────────────────────────────────────

@app.get("/audit-logs/", response_model=List[AuditLogResponse])
def get_audit_logs(
    limit: int = 100,
    db: Session = Depends(get_db),
    current_user=Depends(require_admin)
):
    """Return the most recent audit log entries. Admin only."""
    logs = (
        db.query(AuditLog)
        .order_by(AuditLog.timestamp.desc())
        .limit(limit)
        .all()
    )
    return logs

# ─────────────────────────────────────────
# PDF Report
# ─────────────────────────────────────────

@app.get("/clients/{client_id}/report/")
def generate_report(
    client_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    client = db.query(Client).filter(Client.id == client_id).first()
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    loans = db.query(Loan).filter(Loan.client_id == client_id).all()

    import tempfile
    temp_dir = tempfile.gettempdir()
    filename = os.path.join(
        temp_dir,
        f"Client_{client_id}_Report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"
    )

    PAGE_W, PAGE_H = A4  # 595 × 842 pt
    c = canvas.Canvas(filename, pagesize=A4)

    # ── Header bar ──
    c.setFillColor(colors.HexColor("#003366"))
    c.rect(0, PAGE_H - 80, PAGE_W, 80, fill=True, stroke=False)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 22)
    c.drawString(30, PAGE_H - 45, "ATIJARI BANK")
    c.setFont("Helvetica", 11)
    c.drawString(30, PAGE_H - 65, "Client Portfolio Report")
    c.setFont("Helvetica", 9)
    c.drawRightString(PAGE_W - 30, PAGE_H - 55, f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}")

    y = PAGE_H - 100

    def section_title(title):
        nonlocal y
        y -= 10
        c.setFillColor(colors.HexColor("#E6F2FF"))
        c.rect(25, y - 4, PAGE_W - 50, 18, fill=True, stroke=False)
        c.setFillColor(colors.HexColor("#003366"))
        c.setFont("Helvetica-Bold", 11)
        c.drawString(30, y, title)
        y -= 18

    def row(label, value):
        nonlocal y
        if y < 60:
            c.showPage()
            y = PAGE_H - 40
        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 9)
        c.drawString(35, y, f"{label}:")
        c.setFont("Helvetica", 9)
        c.drawString(200, y, str(value) if value is not None else "—")
        y -= 14

    # ── Basic Information ──
    section_title("Basic Information")
    row("Full Name", client.full_name)
    row("Date of Birth", client.date_of_birth)
    row("National ID", client.national_id)
    row("Phone", client.phone_number)
    row("Email", client.email)

    # ── Address ──
    section_title("Address")
    row("Street", client.address)
    row("City", client.city)
    row("Region", client.region)
    row("Postal Code", client.postal_code)
    row("Country", client.country)

    # ── Banking & Financial ──
    section_title("Banking & Financial Information")
    row("Client Type", client.client_type)
    row("Account Number", client.account_number)
    row("Account Balance", f"{client.account_balance:,.2f} TND" if client.account_balance is not None else None)
    row("Income", f"{client.income:,.2f} TND" if client.income else None)
    row("Credit Score", f"{client.credit_score} / 850" if client.credit_score else None)
    row("Employment Status", client.employment_status)
    row("Employer", client.employer_name)
    row("Occupation", client.occupation)
    row("Client Status", client.status)

    # ── Loans ──
    section_title("Loan History")
    y -= 4
    if loans:
        # Table header
        c.setFillColor(colors.HexColor("#003366"))
        c.setFont("Helvetica-Bold", 9)
        c.setFillColor(colors.HexColor("#003366"))
        c.drawString(35, y, "Loan ID")
        c.drawString(100, y, "Amount (TND)")
        c.drawString(210, y, "Status")
        c.drawString(290, y, "Expected Loss (TND)")
        c.drawString(420, y, "PD")
        y -= 4
        c.setStrokeColor(colors.HexColor("#003366"))
        c.line(30, y, PAGE_W - 30, y)
        y -= 12

        c.setFont("Helvetica", 9)
        for i, loan in enumerate(loans):
            if y < 60:
                c.showPage()
                y = PAGE_H - 40
            bg = colors.HexColor("#F0F7FF") if i % 2 == 0 else colors.white
            c.setFillColor(bg)
            c.rect(30, y - 3, PAGE_W - 60, 13, fill=True, stroke=False)
            c.setFillColor(colors.black)
            c.drawString(35, y, str(loan.id))
            c.drawString(100, y, f"{loan.amount:,.2f}")
            status_color = colors.HexColor("#00A859") if loan.status == "Approved" else (
                colors.HexColor("#FFA500") if loan.status == "Pending" else colors.HexColor("#CC0000")
            )
            c.setFillColor(status_color)
            c.drawString(210, y, loan.status)
            c.setFillColor(colors.black)
            el_val = loan.expected_loss or 0
            c.drawString(290, y, f"{el_val:,.2f}")
            pd_val = loan.probability_of_default
            if pd_val is None:
                pd_val = (el_val / (loan.amount * 0.40)) if loan.amount else 0
            c.drawString(420, y, f"{pd_val:.1%}")
            y -= 14

        # Summary row
        y -= 6
        total_amount = sum(l.amount or 0 for l in loans)
        total_loss = sum(l.expected_loss or 0 for l in loans)
        approved = sum(1 for l in loans if l.status == "Approved")
        c.setFont("Helvetica-Bold", 9)
        c.drawString(35, y, f"Total: {len(loans)} loans | Approved: {approved} | "
                            f"Total Amount: {total_amount:,.2f} TND | Total Exp. Loss: {total_loss:,.2f} TND")
    else:
        c.setFont("Helvetica", 9)
        c.setFillColor(colors.gray)
        c.drawString(35, y, "No loans found for this client.")

    # ── Notes ──
    if client.notes:
        y -= 20
        section_title("Internal Notes")
        c.setFont("Helvetica", 9)
        c.setFillColor(colors.black)
        c.drawString(35, y, client.notes[:200])

    # ── Footer ──
    c.setFillColor(colors.HexColor("#003366"))
    c.rect(0, 0, PAGE_W, 30, fill=True, stroke=False)
    c.setFillColor(colors.white)
    c.setFont("Helvetica", 8)
    c.drawString(30, 10, f"Atijari Bank — Confidential | Client ID: {client_id} | "
                         f"Printed by: {current_user.get('sub', 'N/A')}")
    c.drawRightString(PAGE_W - 30, 10, "© 2026 Atijari Bank. All rights reserved.")

    c.save()

    _write_audit(
        db, current_user.get("user_id"), "GENERATE_REPORT",
        f"PDF report generated for client ID:{client_id} by {current_user.get('sub')}"
    )

    return FileResponse(
        filename,
        media_type="application/pdf",
        filename=f"Client_{client_id}_Report.pdf"
    )
