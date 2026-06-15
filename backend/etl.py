"""
CCMS – ETL API & Client Import
Delegates warehouse loading to etl_pipeline.py (v2 star schema:
dim_client, fact_credit_decisions, fact_credit_risk, dim_risk_band).
"""

import logging
import os
import sqlite3
import uuid
from io import BytesIO, StringIO
from datetime import datetime
from pathlib import Path

import pandas as pd
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from auth import get_current_user
from database import get_db
from models import AuditLog, Client
from schemas import ClientCreate
from sqlalchemy.orm import Session

logger = logging.getLogger("ccms.etl")

BASE_DIR  = Path(__file__).resolve().parent
WAREHOUSE = BASE_DIR / "warehouse.db"

router = APIRouter(prefix="/admin/etl", tags=["ETL & Data Warehouse"])

CLIENT_IMPORT_COLUMNS = [
    "full_name", "date_of_birth", "national_id", "phone_number", "email",
    "address", "city", "region", "postal_code", "country", "client_type",
    "account_number", "account_balance", "credit_score", "income",
    "employment_status", "employer_name", "occupation", "status", "notes"
]
CLIENT_REQUIRED_COLUMNS = [
    "full_name", "date_of_birth", "national_id", "client_type",
    "credit_score", "income", "employment_status"
]
CLIENT_COLUMN_ALIASES = {
    "full_name": "full_name",
    "date_of_birth": "date_of_birth",
    "national_id": "national_id",
    "cin": "national_id",
    "phone": "phone_number",
    "phone_number": "phone_number",
    "email": "email",
    "client_type": "client_type",
    "street_address": "address",
    "address": "address",
    "city": "city",
    "region": "region",
    "postal_code": "postal_code",
    "country": "country",
    "income": "income",
    "monthly_income": "income",
    # STB file uses "(TND)" suffix
    "income_tnd": "income",
    "account_balance_mad": "account_balance",
    "account_balance": "account_balance",
    "account_balance_tnd": "account_balance",
    "credit_score": "credit_score",
    "account_number": "account_number",
    "employment_status": "employment_status",
    "employer_name": "employer_name",
    "occupation": "occupation",
    "client_status": "status",
    "status": "status",
    "internal_notes": "notes",
    "notes": "notes",
}

# ─────────────────────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────────────────────
def _operational_db_path() -> Path:
    """Prefer the same DB the FastAPI app writes to."""
    for name in ("bank.db", "ccms.db"):
        path = BASE_DIR / name
        if path.exists():
            return path
    return BASE_DIR / "bank.db"

def _normalize_import_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    normalized_columns = []
    for col_name in df.columns:
        normalized = str(col_name).strip().lower()
        normalized = "".join(ch if ch.isalnum() else "_" for ch in normalized)
        normalized = "_".join(part for part in normalized.split("_") if part)
        normalized_columns.append(CLIENT_COLUMN_ALIASES.get(normalized, normalized))
    df.columns = normalized_columns
    return df

# Text values treated as missing during import
_NA_STRINGS = frozenset({"n/a", "na", "n.a.", "none", "null", "-", "--", "not applicable"})

def _empty_to_none(value):
    if pd.isna(value):
        return None
    if isinstance(value, str):
        value = value.strip()
        if value.lower() in _NA_STRINGS:
            return None
        return value or None
    return value

def _read_client_import_file(upload: UploadFile, content: bytes) -> pd.DataFrame:
    name = (upload.filename or "").lower()
    if name.endswith(".csv"):
        try:
            return pd.read_csv(StringIO(content.decode("utf-8-sig")))
        except UnicodeDecodeError:
            return pd.read_csv(StringIO(content.decode("latin-1")))
    if name.endswith((".xlsx", ".xls")):
        return pd.read_excel(BytesIO(content))
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Unsupported file type. Upload a CSV, XLSX, or XLS file.",
    )

# Client Status values accepted on import → canonical status in the operational DB
_STATUS_MAP = {
    "active": "Active",
    "inactive": "Inactive",
    "suspended": "Suspended",
    "dormant": "Inactive",   # map Dormant → Inactive for consistency
}

def _row_to_client_payload(row: pd.Series) -> dict:
    payload = {}
    for col_name in CLIENT_IMPORT_COLUMNS:
        payload[col_name] = _empty_to_none(row[col_name]) if col_name in row else None

    # ── Date of Birth: handle "YYYY/MM/DD" text and numeric Excel serial dates ─
    # Corporate entities use DOB fields for registration dates — skip for them.
    if payload.get("client_type", "").strip().title() == "Corporate":
        payload["date_of_birth"] = None
    elif payload["date_of_birth"] is not None:
        payload["date_of_birth"] = pd.to_datetime(
            payload["date_of_birth"], dayfirst=False
        ).date()

    # ── National ID: force TEXT, zero-pad 8-digit Tunisian CIN ────────────────
    # Excel reads purely-numeric IDs as floats (e.g. 7568934 → 7568934.0),
    # stripping any leading zeros. We restore them here.
    if payload["national_id"] is not None:
        nid = payload["national_id"]
        if isinstance(nid, float):
            nid = str(int(nid))
        else:
            nid = str(nid).strip()
            if nid.endswith(".0") and nid[:-2].isdigit():
                nid = nid[:-2]
        # Zero-pad purely numeric IDs up to 8 digits (Tunisian CIN format)
        if nid.isdigit() and len(nid) < 8:
            nid = nid.zfill(8)
        payload["national_id"] = nid.upper()

    # ── Phone: remove internal spaces "+216 29 441 206" → "+21629441206" ──────
    if payload["phone_number"]:
        payload["phone_number"] = "".join(str(payload["phone_number"]).split())

    # ── Postal Code: always store as text to preserve leading zeros ───────────
    if payload["postal_code"] is not None:
        pc = payload["postal_code"]
        payload["postal_code"] = (
            str(int(pc)) if isinstance(pc, float) else str(pc).strip()
        )

    # ── Email ──────────────────────────────────────────────────────────────────
    if payload["email"]:
        payload["email"] = str(payload["email"]).replace(" ", "").strip()

    # ── Categorical normalization ──────────────────────────────────────────────
    if payload["client_type"]:
        payload["client_type"] = str(payload["client_type"]).strip().title()
    if payload["employment_status"]:
        payload["employment_status"] = str(payload["employment_status"]).strip().title()
    # Corporate entities don't carry personal employment status — default to "Employed"
    if not payload["employment_status"] and payload.get("client_type") == "Corporate":
        payload["employment_status"] = "Employed"

    # ── Client Status: normalize to canonical values ───────────────────────────
    raw_status = str(payload["status"] or "").strip().lower()
    payload["status"] = _STATUS_MAP.get(raw_status) or "Active"

    # ── Defaults ───────────────────────────────────────────────────────────────
    payload["country"] = payload["country"] or "Tunisia"
    payload["account_balance"] = float(payload["account_balance"] or 0)
    payload["credit_score"] = int(payload["credit_score"])
    # income=0 is valid for Unemployed/Student — schema must allow ge=0
    payload["income"] = float(payload["income"] or 0)

    return {key: value for key, value in payload.items() if value is not None}

def _build_account_number(db: Session) -> str:
    account_number = f"ATJ{str(uuid.uuid4().int)[:10]}"
    while db.query(Client).filter(Client.account_number == account_number).first():
        account_number = f"ATJ{str(uuid.uuid4().int)[:10]}"
    return account_number

def import_clients_file(upload: UploadFile, content: bytes, db: Session, current_user: dict) -> dict:
    raw_df = _read_client_import_file(upload, content)
    import_df = _normalize_import_columns(raw_df)
    missing = [col for col in CLIENT_REQUIRED_COLUMNS if col not in import_df.columns]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Missing required columns: {', '.join(missing)}",
        )

    import_df = import_df[[col for col in CLIENT_IMPORT_COLUMNS if col in import_df.columns]].copy()
    errors = []
    created = 0
    skipped = 0
    seen_national_ids = set()

    for idx, row in import_df.reset_index(drop=True).iterrows():
        line_no = idx + 2
        try:
            payload = _row_to_client_payload(row)
            validated = ClientCreate(**payload)
            national_id = validated.national_id.upper()

            if national_id in seen_national_ids:
                skipped += 1
                errors.append({
                    "ligne": line_no,
                    "client": validated.full_name,
                    "erreur": "Duplicate National ID inside uploaded file",
                })
                continue
            seen_national_ids.add(national_id)

            if db.query(Client).filter(Client.national_id == national_id).first():
                skipped += 1
                errors.append({
                    "ligne": line_no,
                    "client": validated.full_name,
                    "erreur": "Client with this National ID already exists",
                })
                continue

            if validated.account_number and db.query(Client).filter(
                Client.account_number == validated.account_number
            ).first():
                skipped += 1
                errors.append({
                    "ligne": line_no,
                    "client": validated.full_name,
                    "erreur": "Client with this account number already exists",
                })
                continue

            account_number = validated.account_number or _build_account_number(db)
            client = Client(
                full_name=validated.full_name,
                date_of_birth=validated.date_of_birth,
                national_id=national_id,
                phone_number=validated.phone_number,
                email=validated.email,
                address=validated.address,
                city=validated.city,
                region=validated.region,
                postal_code=validated.postal_code,
                country=validated.country,
                client_type=validated.client_type,
                account_number=account_number,
                account_balance=validated.account_balance,
                credit_score=validated.credit_score,
                income=validated.income,
                employment_status=validated.employment_status,
                employer_name=validated.employer_name,
                occupation=validated.occupation,
                status=validated.status,
                notes=validated.notes,
            )
            db.add(client)
            created += 1
        except Exception as exc:
            skipped += 1
            errors.append({
                "ligne": line_no,
                "client": str(row.get("full_name", "")),
                "erreur": str(exc),
            })

    db.commit()
    db.add(AuditLog(
        user_id=current_user.get("user_id"),
        action="ETL_IMPORT_CLIENTS",
        details=(
            f"Imported clients from {upload.filename}: "
            f"created={created}, skipped={skipped}, total_rows={len(import_df)}"
        ),
    ))
    db.commit()

    warehouse_refresh = {"status": "skipped", "message": "No clients imported"}
    if created:
        try:
            warehouse_refresh = run_etl()
        except Exception as exc:
            warehouse_refresh = {"status": "failed", "error": str(exc)}

    return {
        "status": "success",
        "filename": upload.filename,
        "total_rows": len(import_df),
        "created": created,
        "skipped": skipped,
        "errors": errors,
        "warehouse_refresh": warehouse_refresh,
    }

# ─────────────────────────────────────────────────────────────────────────────
# CORE ETL
# ─────────────────────────────────────────────────────────────────────────────
def run_etl() -> dict:
    """Delegate to the full star-schema ETL pipeline (etl_pipeline.py)."""
    import etl_pipeline
    src = _operational_db_path()
    wh  = Path(__file__).resolve().parent / "warehouse.db"
    return etl_pipeline.run_pipeline(src, wh)

def get_etl_history() -> list:
    if not WAREHOUSE.exists():
        return []
    wh = sqlite3.connect(WAREHOUSE)
    wh.row_factory = sqlite3.Row
    rows = wh.execute(
        "SELECT * FROM etl_runs ORDER BY id DESC LIMIT 20"
    ).fetchall()
    wh.close()
    return [dict(r) for r in rows]


def get_warehouse_summary() -> dict:
    if not WAREHOUSE.exists():
        return {"error": "Warehouse not initialized — run ETL first."}
    wh = sqlite3.connect(WAREHOUSE)
    wh.row_factory = sqlite3.Row
    try:
        tables = {
            row[0] for row in wh.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }

        # v2 star schema tables
        n_c = wh.execute("SELECT COUNT(*) FROM dim_client").fetchone()[0] if "dim_client" in tables else 0
        n_l = wh.execute("SELECT COUNT(*) FROM fact_credit_decisions").fetchone()[0] if "fact_credit_decisions" in tables else 0
        n_r = wh.execute("SELECT COUNT(*) FROM fact_credit_risk").fetchone()[0] if "fact_credit_risk" in tables else 0

        avg_pd = 0
        tot_el = 0
        bands = {}
        if "fact_credit_risk" in tables and n_r > 0:
            avg_pd = wh.execute("SELECT AVG(pd) FROM fact_credit_risk").fetchone()[0] or 0
            tot_el = wh.execute("SELECT SUM(expected_loss) FROM fact_credit_risk").fetchone()[0] or 0
            bands = dict(wh.execute("""
                SELECT rb.band_label, COUNT(*)
                FROM fact_credit_risk fcr
                JOIN dim_risk_band rb ON fcr.risk_band_sk = rb.risk_sk
                GROUP BY rb.band_label
            """).fetchall())

        avg_sc = 0
        if "dim_client" in tables and n_c > 0:
            avg_sc = wh.execute("SELECT AVG(credit_score) FROM dim_client WHERE is_current=1").fetchone()[0] or 0

        return {
            "dim_clients": n_c,
            "fact_loans": n_l,
            "fact_credit_risk": n_r,
            "avg_portfolio_pd": round(avg_pd, 4),
            "avg_credit_score": round(avg_sc, 1),
            "total_expected_loss": round(tot_el, 2),
            "risk_band_distribution": bands,
        }
    finally:
        wh.close()


# ─────────────────────────────────────────────────────────────────────────────
# FASTAPI ROUTES
# ─────────────────────────────────────────────────────────────────────────────
@router.post("/run")
def trigger_etl(current_user=Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            detail="Only admins can trigger the ETL pipeline.")
    try:
        return run_etl()
    except FileNotFoundError as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail=f"ETL failed: {e}")


@router.post("/import-clients")
async def import_clients(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    if current_user.get("role") != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            detail="Only admins can import clients through ETL.")
    content = await file.read()
    if not content:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")
    return import_clients_file(file, content, db, current_user)


@router.get("/history")
def etl_history(current_user=Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN)
    return get_etl_history()


@router.get("/warehouse-summary")
def warehouse_summary(current_user=Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN)
    return get_warehouse_summary()
