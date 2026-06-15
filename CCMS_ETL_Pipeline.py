"""
================================================================================
  CCMS — ETL Pipeline & Data Warehouse                      Star Schema v2.0
  Credit & Client Management System
  Banque ATJ — Pôle Data & Décisionnel
================================================================================

Description
-----------
  Implements the full Extract → Transform → Load pipeline that migrates
  operational data from the CCMS transactional database (bank.db / OLTP) into
  a dimensional data warehouse (warehouse.db / OLAP) following a star schema.

  The warehouse feeds Power BI dashboards and the ML model re-training loop.

Star Schema — 5 Dimensions + 2 Facts
--------------------------------------

  Dimensions (slow-changing reference data):

    ┌─────────────────────────────────────────────────────────────────┐
    │  dim_client     — Client dimension (SCD Type 2)                 │
    │    PK: client_sk  |  credit_score, income, age, risk_segment …  │
    │    SCD-2: new row on any tracked field change; is_current flag   │
    │                                                                 │
    │  dim_date       — Calendar dimension (contiguous, gap-free)     │
    │    PK: date_sk (YYYYMMDD integer)  |  year, quarter, month …    │
    │    Required by Power BI DATESYTD / TOTALYTD time intelligence    │
    │                                                                 │
    │  dim_agent      — Credit officer dimension                      │
    │    PK: agent_sk  |  username, role, active_since                │
    │                                                                 │
    │  dim_loan_product — Loan product catalogue                      │
    │    PK: product_sk  |  product_name, loan_type, term, rate_band  │
    │                                                                 │
    │  dim_risk_band  — Risk classification bands                     │
    │    PK: risk_sk  |  band_label, pd_min, pd_max, color_hex        │
    │    Low [0,10%)  Medium [10,25%)  High [25,50%)  Very High [50,1]│
    └─────────────────────────────────────────────────────────────────┘

  Facts (high-volume transactional measurements):

    ┌─────────────────────────────────────────────────────────────────┐
    │  fact_credit_decisions                                          │
    │    FKs: client_sk, date_sk, product_sk, agent_sk               │
    │    Measures: loan_amount, probability_of_default, loss_given_  │
    │              default, exposure_at_default, expected_loss,       │
    │              debt_ratio, duration_months, decision_status,      │
    │              ifrs9_stage, backdated_flag, override_flag         │
    │    Grain: one row per credit decision / loan application        │
    │                                                                 │
    │  fact_credit_risk                                               │
    │    FKs: client_sk, date_sk, risk_band_sk                       │
    │    Measures: pd, lgd, ead, expected_loss                        │
    │    Grain: one risk snapshot per client per date                 │
    └─────────────────────────────────────────────────────────────────┘

  Relationships (all 1-to-many, dimension side = 1):
    dim_agent         →  fact_credit_decisions  (via agent_sk)
    dim_date          →  fact_credit_decisions  (via date_sk)
    dim_date          →  fact_credit_risk       (via date_sk)
    dim_client        →  fact_credit_decisions  (via client_sk)
    dim_client        →  fact_credit_risk       (via client_sk)
    dim_loan_product  →  fact_credit_decisions  (via product_sk)
    dim_risk_band     →  fact_credit_risk       (via risk_band_sk)

Key Credit Risk Formulas
--------------------------
  EL  = PD × LGD × EAD           (Expected Loss)
  DTI = monthly_installment / monthly_income   (Debt-to-Income ratio)
  LTI = loan_amount / annual_income            (Loan-to-Income ratio)
  bal_coverage = account_balance / loan_amount (Liquidity buffer)

  IFRS 9 Staging:
    Stage 1 → PD < 5 %   (12-month ECL)
    Stage 2 → 5 % ≤ PD < 30 %   (lifetime ECL)
    Stage 3 → PD ≥ 30 %  (lifetime ECL, credit-impaired)

Usage
-----
  # Incremental load (only new loans since last successful run)
  python CCMS_ETL_Pipeline.py

  # Full reload (truncate facts and reload everything)
  python CCMS_ETL_Pipeline.py --full-reload

  # Validate schema and data without writing anything
  python CCMS_ETL_Pipeline.py --dry-run

  # Explicit paths
  python CCMS_ETL_Pipeline.py --source bank.db --warehouse warehouse.db

Output
------
  warehouse.db          — SQLite OLAP data warehouse
  ETL run history       — logged in the etl_runs table

Dependencies
------------
  Python 3.10+  |  standard library only (sqlite3, datetime, pathlib, logging)
================================================================================
"""

import argparse
import logging
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

# ── Logging ───────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("ccms.etl")

HERE = Path(__file__).resolve().parent / "backend"


# ─────────────────────────────────────────────────────────────────────────────
#  CONNECTION HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def open_source(path: Path) -> sqlite3.Connection:
    """Open the operational (OLTP) database — read-only access."""
    if not path.exists():
        raise FileNotFoundError(
            f"Source database not found: {path}\n"
            "Ensure the CCMS application has been started and bank.db exists."
        )
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    log.info("Source DB  (OLTP) : %s", path)
    return conn


def open_warehouse(path: Path) -> sqlite3.Connection:
    """Open (or create) the data warehouse — read/write."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    log.info("Warehouse  (OLAP) : %s", path)
    return conn


# ─────────────────────────────────────────────────────────────────────────────
#  WAREHOUSE DDL — Star Schema Definition
# ─────────────────────────────────────────────────────────────────────────────

WAREHOUSE_DDL = """
-- ── Dimension: Client (SCD Type 2) ──────────────────────────────────────────
CREATE TABLE IF NOT EXISTS dim_client (
    client_sk               INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id               INTEGER NOT NULL,
    full_name               TEXT,
    first_name              TEXT,
    last_name               TEXT,
    cin                     TEXT,
    client_type             TEXT,
    city                    TEXT,
    region                  TEXT,
    country                 TEXT DEFAULT 'Tunisia',
    employment_status       TEXT,
    credit_score            INTEGER,
    credit_rating           TEXT,
    income                  REAL,
    account_balance         REAL,
    date_of_birth           TEXT,
    age                     INTEGER,
    income_bracket          TEXT,
    credit_score_bucket     TEXT,
    balance_to_income_ratio REAL,
    risk_segment            TEXT,
    no_income_flag          INTEGER DEFAULT 0,
    row_effective_date      TEXT,
    row_expiry_date         TEXT,
    is_current              INTEGER DEFAULT 1,
    etl_loaded_at           TEXT
);

-- ── Dimension: Date (contiguous calendar, required for Power BI time intel.) ─
CREATE TABLE IF NOT EXISTS dim_date (
    date_sk     INTEGER PRIMARY KEY,
    full_date   TEXT NOT NULL,
    year        INTEGER,
    quarter     INTEGER,
    month       INTEGER,
    month_name  TEXT,
    week        INTEGER,
    day_of_week TEXT,
    is_weekend  INTEGER DEFAULT 0
);

-- ── Dimension: Loan Product ──────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS dim_loan_product (
    product_sk   INTEGER PRIMARY KEY AUTOINCREMENT,
    product_name TEXT NOT NULL,
    loan_type    TEXT NOT NULL,
    term_months  INTEGER,
    max_amount   REAL,
    rate_band    TEXT
);

-- ── Dimension: Credit Agent ───────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS dim_agent (
    agent_sk      INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id      INTEGER NOT NULL,
    username      TEXT NOT NULL,
    role          TEXT,
    active_since  TEXT,
    etl_loaded_at TEXT
);

-- ── Dimension: Risk Band ──────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS dim_risk_band (
    risk_sk    INTEGER PRIMARY KEY AUTOINCREMENT,
    band_label TEXT NOT NULL,
    pd_min     REAL NOT NULL,
    pd_max     REAL NOT NULL,
    color_hex  TEXT
);

-- ── Fact: Credit Decisions ────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS fact_credit_decisions (
    decision_id            INTEGER PRIMARY KEY AUTOINCREMENT,
    client_sk              INTEGER,
    date_sk                INTEGER,
    product_sk             INTEGER,
    agent_sk               INTEGER,
    loan_id                INTEGER,
    loan_amount            REAL,
    duration_months        INTEGER,
    interest_rate          REAL,
    probability_of_default REAL,
    loss_given_default     REAL,
    exposure_at_default    REAL,
    expected_loss          REAL,
    debt_ratio             REAL,
    loan_to_income         REAL,
    monthly_installment    REAL,
    decision_status        TEXT,
    model_version          TEXT,
    override_flag          INTEGER DEFAULT 0,
    ifrs9_stage            TEXT,
    backdated_flag         INTEGER DEFAULT 0,
    etl_run_id             INTEGER,
    etl_loaded_at          TEXT,
    FOREIGN KEY (client_sk)  REFERENCES dim_client(client_sk),
    FOREIGN KEY (date_sk)    REFERENCES dim_date(date_sk),
    FOREIGN KEY (product_sk) REFERENCES dim_loan_product(product_sk),
    FOREIGN KEY (agent_sk)   REFERENCES dim_agent(agent_sk)
);

-- ── Fact: Credit Risk Snapshots ───────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS fact_credit_risk (
    risk_sk       INTEGER PRIMARY KEY AUTOINCREMENT,
    client_sk     INTEGER,
    date_sk       INTEGER,
    pd            REAL,
    lgd           REAL,
    ead           REAL,
    expected_loss REAL,
    risk_band_sk  INTEGER,
    etl_run_id    INTEGER,
    etl_loaded_at TEXT,
    FOREIGN KEY (client_sk)   REFERENCES dim_client(client_sk),
    FOREIGN KEY (date_sk)     REFERENCES dim_date(date_sk),
    FOREIGN KEY (risk_band_sk) REFERENCES dim_risk_band(risk_sk)
);

-- ── ETL Run Log ───────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS etl_runs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at         TEXT,
    status         TEXT,
    clients_loaded INTEGER DEFAULT 0,
    loans_loaded   INTEGER DEFAULT 0,
    risk_rows      INTEGER DEFAULT 0,
    duration_ms    INTEGER DEFAULT 0,
    error_message  TEXT
);

-- ── ML Model Performance Log ─────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS model_performance_log (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    logged_at          TEXT NOT NULL,
    model_version      TEXT NOT NULL,
    trained_at         TEXT,
    data_source        TEXT,
    n_samples          INTEGER,
    pd_auc             REAL,
    lgd_mae            REAL,
    decision_threshold REAL,
    etl_run_id         INTEGER
);

-- ── Clean up deprecated v1 flat tables (safe to run multiple times) ───────────
DROP TABLE IF EXISTS ml_features;
DROP TABLE IF EXISTS fact_loans;
DROP TABLE IF EXISTS dim_clients;

-- ── Unique constraint: prevents duplicate fact rows on ETL re-runs ─────────────
CREATE UNIQUE INDEX IF NOT EXISTS uix_fact_loan_id ON fact_credit_decisions(loan_id);
CREATE UNIQUE INDEX IF NOT EXISTS uix_dim_agent_id ON dim_agent(agent_id);
"""


# ─────────────────────────────────────────────────────────────────────────────
#  STATIC LOOKUP DATA
# ─────────────────────────────────────────────────────────────────────────────

RISK_BANDS = [
    #  pk   label         pd_min  pd_max   color_hex
    (1, "Low",       0.00, 0.10, "#1D9E75"),
    (2, "Medium",    0.10, 0.25, "#EF9F27"),
    (3, "High",      0.25, 0.50, "#E24B4A"),
    (4, "Very High", 0.50, 1.00, "#A32D2D"),
]

LOAN_PRODUCTS = [
    #  product_name          loan_type   term_months  max_amount   rate_band
    ("Personal Loan S",  "Personal",   12,    50_000,  "Standard"),
    ("Personal Loan M",  "Personal",   36,   100_000,  "Standard"),
    ("Personal Loan L",  "Personal",   60,   200_000,  "Premium"),
    ("Auto Loan",        "Auto",       48,   150_000,  "Standard"),
    ("Mortgage 15yr",    "Mortgage",  180, 2_000_000,  "Low"),
    ("Mortgage 20yr",    "Mortgage",  240, 3_000_000,  "Low"),
    ("Business Loan",    "Business",   60,   500_000,  "Premium"),
]


# ─────────────────────────────────────────────────────────────────────────────
#  TRANSFORM HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _credit_rating(score: int) -> str:
    """Convert numeric credit score to qualitative label (FICO-aligned)."""
    if score >= 750: return "Excellent"
    if score >= 700: return "Good"
    if score >= 600: return "Fair"
    if score >= 500: return "Poor"
    return "Very Poor"


def _credit_score_bucket(score: int) -> str:
    """Standard FICO buckets — used as slicer in Power BI dashboards."""
    if score >= 800: return "Excellent (800+)"
    if score >= 740: return "Very Good (740-799)"
    if score >= 670: return "Good (670-739)"
    if score >= 580: return "Fair (580-669)"
    return "Poor (<580)"


def _income_bracket(income: float, employment_status: str = "") -> str:
    """Income tier; zero-income clients get their own tier to avoid ratio distortion."""
    if income == 0:      return "No Income"
    if income <  2_000:  return "Low (<2k TND)"
    if income <  8_000:  return "Medium (2k-8k TND)"
    return                      "High (8k+ TND)"


def _compute_age(dob_str) -> int | None:
    """Calculate age from date-of-birth string (ISO format)."""
    if not dob_str:
        return None
    try:
        dob   = date.fromisoformat(str(dob_str)[:10])
        today = date.today()
        return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
    except Exception:
        return None


def _balance_to_income_ratio(balance: float, income: float) -> float | None:
    """balance / income — None when income is zero to avoid division errors."""
    return round(balance / income, 4) if income > 0 else None


def _risk_segment(score: int, income: float, employment_status: str) -> str:
    """
    Composite risk tier combining credit score, income level, and employment
    stability — used as a BI slicer / filter, distinct from the ML-derived PD band.
    """
    emp = str(employment_status or "")
    if score < 500 and income == 0:  return "Critical"
    if score < 580 or income == 0:   return "High Risk"
    if score < 670 or emp == "Self-Employed": return "Subprime"
    if score >= 740 and income > 0 and emp in ("Employed", "Self-Employed", "Retired"):
        return "Preferred"
    return "Standard"


def _risk_band_id(pd: float) -> int:
    """Map PD value → dim_risk_band primary key (1=Low … 4=Very High)."""
    if pd < 0.10: return 1
    if pd < 0.25: return 2
    if pd < 0.50: return 3
    return 4


def _ifrs9_stage(pd: float) -> str:
    """
    IFRS 9 ECL staging rule:
        Stage 1 → 12-month ECL  (PD < 5 %)
        Stage 2 → Lifetime ECL  (5 % ≤ PD < 30 %)
        Stage 3 → Lifetime ECL, credit-impaired  (PD ≥ 30 %)
    """
    if pd < 0.05: return "Stage 1"
    if pd < 0.30: return "Stage 2"
    return "Stage 3"


def _col(row, *names, default=None):
    """Safe column accessor: tries each name in order, returns default if none found."""
    keys = row.keys() if hasattr(row, "keys") else []
    for name in names:
        if name in keys:
            return row[name]
    return default


def _date_to_sk(d) -> int | None:
    """Convert an ISO date string or date object to integer date key (YYYYMMDD)."""
    if not d:
        return None
    try:
        return int(str(d)[:10].replace("-", ""))
    except Exception:
        return None


# ─────────────────────────────────────────────────────────────────────────────
#  PACKAGE 1 — EXTRACT
# ─────────────────────────────────────────────────────────────────────────────

def _last_successful_run(wh: sqlite3.Connection) -> str:
    """Return timestamp of last successful ETL run (epoch string if none)."""
    try:
        row = wh.execute(
            "SELECT run_at FROM etl_runs WHERE status='success' ORDER BY run_at DESC LIMIT 1"
        ).fetchone()
        return row[0] if row else "1900-01-01T00:00:00"
    except Exception:
        return "1900-01-01T00:00:00"


def extract(
    src: sqlite3.Connection,
    wh:  sqlite3.Connection,
    full_reload: bool = False,
) -> tuple[list, list, list]:
    """
    Package 1 — Extract.

    Strategy:
        clients and users → always full reload (small lookup tables)
        loans             → incremental by default (only rows newer than last
                            successful ETL run); --full-reload bypasses this

    Returns
    -------
    clients : list[sqlite3.Row]
    loans   : list[sqlite3.Row]
    users   : list[sqlite3.Row]
    """
    log.info("[Package 1] Extracting from source database …")

    clients = src.execute("SELECT * FROM clients").fetchall()

    try:
        users = src.execute("SELECT * FROM users").fetchall()
    except Exception:
        users = []
        log.warning("  users table not found — dim_agent will be empty")

    last_ts = "1900-01-01T00:00:00" if full_reload else _last_successful_run(wh)
    mode    = "FULL RELOAD" if full_reload else f"incremental (since {last_ts[:10]})"
    log.info("  Loan load mode : %s", mode)

    try:
        loans = src.execute(
            "SELECT * FROM loans WHERE created_at > ? OR created_at IS NULL",
            (last_ts,)
        ).fetchall()
    except Exception:
        loans = src.execute("SELECT * FROM loans").fetchall()
        log.warning("  created_at column missing from loans — fell back to full load")

    log.info("  Extracted : %d clients | %d loans | %d users",
             len(clients), len(loans), len(users))
    return clients, loans, users


# ─────────────────────────────────────────────────────────────────────────────
#  PACKAGE 2 — TRANSFORM
# ─────────────────────────────────────────────────────────────────────────────

def transform_client(client, now: str) -> tuple:
    """
    Package 2 — Transform one client row into a dim_client tuple.

    Derived attributes computed here:
        age                  ← from date_of_birth
        credit_rating        ← from credit_score  (Excellent/Good/Fair/Poor/Very Poor)
        credit_score_bucket  ← FICO-aligned tier label
        income_bracket       ← Low / Medium / High / No Income
        balance_to_income    ← account_balance / income
        risk_segment         ← composite tier (Preferred/Standard/Subprime/…)
        no_income_flag       ← 1 when income = 0 (Unemployed/Student)
    """
    score   = int(_col(client, "credit_score") or 500)
    income  = float(_col(client, "monthly_income", "income") or 0)
    emp     = _col(client, "employment_status") or ""
    balance = float(_col(client, "account_balance") or 0)
    dob     = _col(client, "date_of_birth")

    full  = _col(client, "full_name") or ""
    parts = full.strip().split(" ", 1)

    return (
        _col(client, "id"),                                     # client_id
        full,                                                   # full_name
        parts[0] if parts else "",                             # first_name
        parts[1] if len(parts) > 1 else "",                   # last_name
        _col(client, "cin", "national_id"),                    # cin
        _col(client, "client_type"),                           # client_type
        _col(client, "city"),                                  # city
        _col(client, "region"),                                # region
        _col(client, "country", default="Tunisia"),            # country
        emp,                                                    # employment_status
        score,                                                  # credit_score
        _credit_rating(score),                                 # credit_rating
        income,                                                 # income
        balance,                                               # account_balance
        str(dob)[:10] if dob else None,                       # date_of_birth
        _compute_age(dob),                                     # age
        _income_bracket(income, emp),                          # income_bracket
        _credit_score_bucket(score),                           # credit_score_bucket
        _balance_to_income_ratio(balance, income),             # balance_to_income_ratio
        _risk_segment(score, income, emp),                     # risk_segment
        1 if income == 0 else 0,                              # no_income_flag
        str(_col(client, "created_at", "registration_date") or ""),  # row_effective_date
        None,                                                   # row_expiry_date
        1,                                                      # is_current
        now,                                                    # etl_loaded_at
    )


def transform_loan(loan, client_map: dict, now: str) -> tuple | None:
    """
    Package 2 — Transform one loan row into a fact_credit_decisions tuple.

    Computed measures:
        debt_ratio   = monthly_installment / monthly_income  (DTI)
        loan_to_income = loan_amount / annual_income         (LTI)
        expected_loss  = PD × LGD × EAD                     (EL, Basel III)
        ifrs9_stage    = Stage 1 / 2 / 3 per IFRS 9 ECL rules
        risk_band_id   = 1-4 mapping to dim_risk_band

    Returns None if the loan row is invalid (zero amount or missing client).
    """
    client = client_map.get(_col(loan, "client_id"))
    if not client:
        return None

    income  = float(_col(client, "monthly_income", "income") or 0)
    amount  = float(_col(loan, "amount") or 0)

    if amount <= 0:
        return None  # reject invalid loan amounts

    duration = int(_col(loan, "duration_months", default=12) or 12)
    pd_val   = float(_col(loan, "probability_of_default", "pd_score") or 0)
    lgd      = float(_col(loan, "loss_given_default", "lgd_score") or 0)
    ead      = float(_col(loan, "exposure_at_default", "ead_score") or amount)
    el_src   = _col(loan, "expected_loss")
    el       = float(el_src) if el_src is not None else round(pd_val * lgd * ead, 4)
    monthly  = amount / duration if duration > 0 else 0
    dti      = monthly / income if income > 0 else 1.0
    lti      = amount / (income * 12) if income > 0 else 99.0

    return (
        _col(loan, "client_id"),        # [0]  client_id (resolved to SK in load)
        None,                            # [1]  date_sk   (resolved in load)
        None,                            # [2]  product_sk (resolved in load)
        None,                            # [3]  agent_sk  (resolved in load)
        _risk_band_id(pd_val),          # [4]  risk_band_id (for fact_credit_risk)
        _col(loan, "id"),               # [5]  loan_id
        amount,                          # [6]  loan_amount
        duration,                        # [7]  duration_months
        float(_col(loan, "interest_rate", default=0) or 0),   # [8]  interest_rate
        pd_val,                          # [9]  probability_of_default
        lgd,                             # [10] loss_given_default
        ead,                             # [11] exposure_at_default
        el,                              # [12] expected_loss
        round(dti, 4),                  # [13] debt_ratio
        round(lti, 4),                  # [14] loan_to_income
        round(monthly, 2),              # [15] monthly_installment
        _col(loan, "status") or "Pending",  # [16] decision_status
        _col(loan, "model_version") or "CCMS-scorecard-v1.0",  # [17] model_version
        0,                               # [18] override_flag
        _ifrs9_stage(pd_val),           # [19] ifrs9_stage
        now,                             # [20] etl_loaded_at
    )


# ─────────────────────────────────────────────────────────────────────────────
#  DIM_DATE POPULATION
# ─────────────────────────────────────────────────────────────────────────────

def _populate_dim_date(wh: sqlite3.Connection, start_year: int, end_year: int) -> int:
    """
    Populate dim_date with every calendar day in [start_year, end_year].

    Power BI time-intelligence functions (DATESYTD, TOTALYTD, DATEADD, etc.)
    require a contiguous, gap-free date table — a sparse table containing only
    loan dates will break these calculations.

    Uses INSERT OR IGNORE so repeated ETL runs are idempotent.
    """
    inserted = 0
    d = date(start_year, 1, 1)
    end = date(end_year, 12, 31)
    while d <= end:
        sk = int(d.isoformat().replace("-", ""))
        wh.execute("""
            INSERT OR IGNORE INTO dim_date
              (date_sk, full_date, year, quarter, month, month_name, week, day_of_week, is_weekend)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            sk,
            d.isoformat(),
            d.year,
            (d.month - 1) // 3 + 1,        # quarter 1–4
            d.month,
            d.strftime("%B"),               # e.g. "January"
            d.isocalendar()[1],             # ISO week number
            d.strftime("%A"),               # e.g. "Monday"
            1 if d.weekday() >= 5 else 0,  # is_weekend flag
        ))
        inserted += wh.execute("SELECT changes()").fetchone()[0]
        d += timedelta(days=1)
    return inserted


def _ensure_date_sk(wh: sqlite3.Connection, d_str, now: str) -> int | None:
    """Insert a dim_date row for d_str if it does not already exist; return date_sk."""
    sk = _date_to_sk(d_str)
    if sk is None:
        return None
    if not wh.execute("SELECT 1 FROM dim_date WHERE date_sk=?", (sk,)).fetchone():
        try:
            dt = date.fromisoformat(str(d_str)[:10])
            wh.execute("""
                INSERT OR IGNORE INTO dim_date
                  (date_sk, full_date, year, quarter, month, month_name, week, day_of_week, is_weekend)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                sk, dt.isoformat(), dt.year,
                (dt.month - 1) // 3 + 1,
                dt.month, dt.strftime("%B"),
                dt.isocalendar()[1],
                dt.strftime("%A"),
                1 if dt.weekday() >= 5 else 0,
            ))
        except Exception:
            return None
    return sk


# ─────────────────────────────────────────────────────────────────────────────
#  PACKAGE 3 — LOAD DIMENSIONS
# ─────────────────────────────────────────────────────────────────────────────

def load_dimensions(
    wh:      sqlite3.Connection,
    clients: list,
    users:   list,
    dry_run: bool,
    now:     str,
) -> dict:
    """
    Package 3 — Load all five dimension tables.

    dim_risk_band    → seed from static lookup (INSERT OR IGNORE)
    dim_loan_product → seed once on first run
    dim_agent        → upsert (INSERT OR IGNORE on agent_id)
    dim_client       → SCD Type 2 (expire old row, insert new row on tracked changes)
    dim_date         → populated by the orchestrator after facts are loaded
    """
    log.info("[Package 3] Loading dimensions …")

    if not dry_run:
        # ── Risk Bands (static, INSERT OR IGNORE) ────────────────────────────
        for band in RISK_BANDS:
            wh.execute(
                "INSERT OR IGNORE INTO dim_risk_band (risk_sk, band_label, pd_min, pd_max, color_hex) "
                "VALUES (?, ?, ?, ?, ?)",
                band,
            )

        # ── Loan Products (seed once) ─────────────────────────────────────────
        if not wh.execute("SELECT 1 FROM dim_loan_product LIMIT 1").fetchone():
            wh.executemany(
                "INSERT INTO dim_loan_product (product_name, loan_type, term_months, max_amount, rate_band) "
                "VALUES (?, ?, ?, ?, ?)",
                LOAN_PRODUCTS,
            )
            log.info("  dim_loan_product : seeded %d products", len(LOAN_PRODUCTS))

    # ── dim_client : SCD Type 2 ───────────────────────────────────────────────
    clients_new     = 0
    clients_updated = 0
    _TRACKED_FIELDS = ("income", "account_balance", "credit_score",
                       "employment_status", "city", "region", "country")

    if not dry_run:
        for c in clients:
            cid = _col(c, "id")
            existing = wh.execute(
                "SELECT client_sk, income, account_balance, credit_score, "
                "       employment_status, city, region, country "
                "FROM dim_client WHERE client_id=? AND is_current=1",
                (cid,)
            ).fetchone()

            if existing:
                new_vals = {
                    "income":            float(_col(c, "monthly_income", "income") or 0),
                    "account_balance":   float(_col(c, "account_balance") or 0),
                    "credit_score":      int(_col(c, "credit_score") or 500),
                    "employment_status": _col(c, "employment_status") or "",
                    "city":              _col(c, "city") or "",
                    "region":            _col(c, "region") or "",
                    "country":           _col(c, "country", default="Tunisia") or "Tunisia",
                }
                changed = any(
                    (existing[f] or "") != str(new_vals[f]) if isinstance(new_vals[f], str)
                    else existing[f] != new_vals[f]
                    for f in _TRACKED_FIELDS
                )
                if not changed:
                    continue  # no tracked field changed → skip (no new SCD-2 row)

                # Expire the old row
                wh.execute(
                    "UPDATE dim_client SET is_current=0, row_expiry_date=? WHERE client_sk=?",
                    (now[:10], existing["client_sk"]),
                )
                clients_updated += 1

            # Insert a new current row (both new clients and SCD-2 updates)
            wh.execute("""
                INSERT INTO dim_client
                  (client_id, full_name, first_name, last_name, cin, client_type,
                   city, region, country, employment_status, credit_score, credit_rating,
                   income, account_balance, date_of_birth, age, income_bracket,
                   credit_score_bucket, balance_to_income_ratio, risk_segment,
                   no_income_flag, row_effective_date, row_expiry_date, is_current, etl_loaded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, transform_client(c, now))
            clients_new += 1

    log.info("  dim_client    : %d new | %d SCD-2 updates", clients_new, clients_updated)

    # ── dim_agent ─────────────────────────────────────────────────────────────
    agents_new = 0
    if not dry_run:
        for u in users:
            wh.execute(
                "INSERT OR IGNORE INTO dim_agent (agent_id, username, role, active_since, etl_loaded_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (u["id"], u["username"], u["role"],
                 str(_col(u, "created_at") or ""), now),
            )
            agents_new += wh.execute("SELECT changes()").fetchone()[0]

    log.info("  dim_agent     : %d new rows", agents_new)
    return {"clients_new": clients_new, "clients_updated": clients_updated}


# ─────────────────────────────────────────────────────────────────────────────
#  PACKAGE 4 — LOAD FACTS
# ─────────────────────────────────────────────────────────────────────────────

def load_facts(
    wh:          sqlite3.Connection,
    loans:       list,
    clients:     list,
    dry_run:     bool,
    now:         str,
    run_id:      int | None = None,
    full_reload: bool = False,
) -> dict:
    """
    Package 4 — Load fact_credit_decisions and fact_credit_risk.

    Idempotency:
        On incremental runs, the UNIQUE INDEX on loan_id prevents duplicate rows.
        On full-reload runs, facts are truncated before re-insertion.

    Backdated loans:
        Loans without a created_at timestamp are flagged with backdated_flag=1
        and stamped with today's date to maintain dim_date referential integrity.
    """
    log.info("[Package 4] Loading facts …")

    if not dry_run and full_reload:
        wh.execute("DELETE FROM fact_credit_decisions")
        wh.execute("DELETE FROM fact_credit_risk")
        log.info("  Full reload — fact tables cleared")

    # Build lookup maps
    client_map = {_col(c, "id"): c for c in clients}
    sk_map     = {}
    if not dry_run:
        for row in wh.execute(
            "SELECT client_sk, client_id FROM dim_client WHERE is_current=1"
        ).fetchall():
            sk_map[row[1]] = row[0]

    # Default dimension surrogate keys (used when no specific match is found)
    product_sk = None
    agent_sk   = None
    if not dry_run:
        prod = wh.execute("SELECT product_sk FROM dim_loan_product LIMIT 1").fetchone()
        if prod:
            product_sk = prod[0]
        agt = wh.execute("SELECT agent_sk FROM dim_agent LIMIT 1").fetchone()
        if agt:
            agent_sk = agt[0]

    loans_loaded = 0
    risk_loaded  = 0
    rejected     = 0

    if not dry_run:
        for loan in loans:
            row = transform_loan(loan, client_map, now)
            if row is None:
                rejected += 1
                continue

            csk = sk_map.get(_col(loan, "client_id"))
            if not csk:
                rejected += 1
                continue

            # Resolve date_sk — flag loans with no timestamp
            loan_date_raw = _col(loan, "created_at")
            is_backdated  = 0
            if not loan_date_raw:
                loan_date_raw = datetime.utcnow().strftime("%Y-%m-%d")
                is_backdated  = 1
                log.warning("  Loan %s has no created_at — using today (backdated_flag=1)",
                            _col(loan, "id"))
            date_sk = _ensure_date_sk(wh, loan_date_raw, now)

            # Skip loans already loaded (idempotency)
            if wh.execute(
                "SELECT 1 FROM fact_credit_decisions WHERE loan_id=?",
                (_col(loan, "id"),)
            ).fetchone():
                continue

            # ── fact_credit_decisions ─────────────────────────────────────────
            wh.execute("""
                INSERT INTO fact_credit_decisions
                  (client_sk, date_sk, product_sk, agent_sk, loan_id,
                   loan_amount, duration_months, interest_rate,
                   probability_of_default, loss_given_default, exposure_at_default,
                   expected_loss, debt_ratio, loan_to_income, monthly_installment,
                   decision_status, model_version, override_flag, ifrs9_stage,
                   backdated_flag, etl_run_id, etl_loaded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                csk,          date_sk,      product_sk,   agent_sk,
                row[5],       row[6],       row[7],       row[8],
                row[9],       row[10],      row[11],      row[12],
                row[13],      row[14],      row[15],      row[16],
                row[17],      row[18],      row[19],
                is_backdated, run_id,       now,
            ))
            loans_loaded += 1

            # ── fact_credit_risk ──────────────────────────────────────────────
            wh.execute("""
                INSERT INTO fact_credit_risk
                  (client_sk, date_sk, pd, lgd, ead, expected_loss,
                   risk_band_sk, etl_run_id, etl_loaded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                csk,     date_sk,
                row[9],  row[10], row[11], row[12],
                row[4],  run_id,  now,
            ))
            risk_loaded += 1

    if rejected:
        log.warning("  Rejected : %d invalid loan rows", rejected)
    log.info("  fact_credit_decisions : %d rows loaded", loans_loaded)
    log.info("  fact_credit_risk      : %d rows loaded", risk_loaded)

    return {
        "loans_loaded": loans_loaded,
        "risk_rows":    risk_loaded,
        "rejected":     rejected,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  SCHEMA MIGRATIONS  (forward-only; safe on every run)
# ─────────────────────────────────────────────────────────────────────────────

def _run_migrations(wh: sqlite3.Connection) -> None:
    """
    Apply schema migrations for warehouses created before the current DDL version.
    Each migration is guarded by a column-existence check — safe to re-run.
    """
    def _columns(table: str) -> set:
        return {row[1] for row in wh.execute(f"PRAGMA table_info({table})").fetchall()}

    # dim_client: add derived BI columns (STB data augmentation)
    dc_cols = _columns("dim_client") if wh.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='dim_client'"
    ).fetchone() else set()

    for col_name, col_type in [
        ("first_name",              "TEXT"),
        ("last_name",               "TEXT"),
        ("date_of_birth",           "TEXT"),
        ("age",                     "INTEGER"),
        ("income_bracket",          "TEXT"),
        ("credit_score_bucket",     "TEXT"),
        ("balance_to_income_ratio", "REAL"),
        ("risk_segment",            "TEXT"),
        ("no_income_flag",          "INTEGER DEFAULT 0"),
    ]:
        if dc_cols and col_name not in dc_cols:
            wh.execute(f"ALTER TABLE dim_client ADD COLUMN {col_name} {col_type}")
            log.info("  Migration: added dim_client.%s", col_name)

    # etl_runs: rename legacy column
    er_cols = _columns("etl_runs") if wh.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='etl_runs'"
    ).fetchone() else set()
    if er_cols and "risk_rows" not in er_cols and "features_built" in er_cols:
        wh.execute("ALTER TABLE etl_runs RENAME COLUMN features_built TO risk_rows")
        log.info("  Migration: renamed etl_runs.features_built → risk_rows")

    # fact_credit_risk: add etl_loaded_at if missing
    fcr_cols = _columns("fact_credit_risk") if wh.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='fact_credit_risk'"
    ).fetchone() else set()
    if fcr_cols and "etl_loaded_at" not in fcr_cols:
        wh.execute("ALTER TABLE fact_credit_risk ADD COLUMN etl_loaded_at TEXT")
        log.info("  Migration: added fact_credit_risk.etl_loaded_at")

    # fact_credit_decisions: add lineage columns
    fcd_cols = _columns("fact_credit_decisions") if wh.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='fact_credit_decisions'"
    ).fetchone() else set()
    for col_name, col_type in [
        ("override_flag",  "INTEGER DEFAULT 0"),
        ("ifrs9_stage",    "TEXT"),
        ("backdated_flag", "INTEGER DEFAULT 0"),
        ("etl_run_id",     "INTEGER"),
    ]:
        if fcd_cols and col_name not in fcd_cols:
            wh.execute(f"ALTER TABLE fact_credit_decisions ADD COLUMN {col_name} {col_type}")
            log.info("  Migration: added fact_credit_decisions.%s", col_name)


# ─────────────────────────────────────────────────────────────────────────────
#  ORCHESTRATOR
# ─────────────────────────────────────────────────────────────────────────────

def run_pipeline(
    source:      Path,
    warehouse:   Path,
    dry_run:     bool = False,
    full_reload: bool = False,
) -> dict:
    """
    Main orchestrator — runs all four ETL packages in sequence.

    Execution flow:
        1. Open connections + apply DDL (CREATE TABLE IF NOT EXISTS)
        2. Run schema migrations (forward-only, idempotent)
        3. Register ETL run record (for lineage tracking)
        4. Package 1 — Extract
        5. Package 3 — Load Dimensions
        6. Package 4 — Load Facts
        7. Populate dim_date with full contiguous calendar
        8. Update ETL run record (success / failure + row counts)

    Parameters
    ----------
    source      : Path to the CCMS operational database (bank.db)
    warehouse   : Path to the data warehouse (warehouse.db); created if absent
    dry_run     : Validate extract and transform without writing to warehouse
    full_reload : Bypass incremental filter; truncate facts and reload all data

    Returns
    -------
    dict with keys: status, duration_ms, clients_loaded, loans_loaded,
                    risk_rows, rejected
    """
    t0  = datetime.utcnow()
    now = t0.isoformat()

    log.info("=" * 70)
    log.info("  CCMS ETL Pipeline — Star Schema v2.0")
    log.info("  Started  : %s", now[:19])
    log.info("  Mode     : %s", "DRY RUN" if dry_run else ("FULL RELOAD" if full_reload else "INCREMENTAL"))
    log.info("=" * 70)

    src = open_source(source)
    wh  = open_warehouse(warehouse)

    wh.executescript(WAREHOUSE_DDL)
    wh.execute("PRAGMA foreign_keys = ON")
    _run_migrations(wh)

    run_id = None
    if not dry_run:
        wh.execute("INSERT INTO etl_runs (run_at, status) VALUES (?, 'running')", (now,))
        wh.commit()
        run_id = wh.execute("SELECT last_insert_rowid()").fetchone()[0]
        log.info("  ETL Run ID : %d", run_id)

    try:
        # ── Extract ──────────────────────────────────────────────────────────
        clients, loans, users = extract(src, wh, full_reload=full_reload)

        # ── Load Dimensions ──────────────────────────────────────────────────
        dim_counts = load_dimensions(wh, clients, users, dry_run, now)

        # ── Load Facts ───────────────────────────────────────────────────────
        fact_counts = load_facts(wh, loans, clients, dry_run, now,
                                 run_id=run_id, full_reload=full_reload)

        # ── Populate dim_date with continuous calendar ────────────────────────
        if not dry_run:
            current_year = datetime.utcnow().year
            date_rows = _populate_dim_date(wh, current_year - 1, current_year + 1)
            if date_rows:
                log.info("  dim_date : added %d new calendar days (%d–%d)",
                         date_rows, current_year - 1, current_year + 1)
            wh.commit()

        ms = int((datetime.utcnow() - t0).total_seconds() * 1000)

        if not dry_run:
            wh.execute("""
                UPDATE etl_runs
                   SET status='success',
                       clients_loaded=?,
                       loans_loaded=?,
                       risk_rows=?,
                       duration_ms=?
                 WHERE id=?
            """, (
                dim_counts["clients_new"],
                fact_counts["loans_loaded"],
                fact_counts["risk_rows"],
                ms, run_id,
            ))
            wh.commit()

        log.info("=" * 70)
        log.info("  Pipeline completed in %d ms — %s",
                 ms, "DRY RUN (no data written)" if dry_run else "SUCCESS ✓")
        log.info("  clients_loaded : %d (new) + %d (SCD-2 updates)",
                 dim_counts["clients_new"], dim_counts["clients_updated"])
        log.info("  loans_loaded   : %d", fact_counts["loans_loaded"])
        log.info("  risk_rows      : %d", fact_counts["risk_rows"])
        log.info("  rejected       : %d", fact_counts["rejected"])
        log.info("=" * 70)

        return {
            "status":         "success",
            "duration_ms":    ms,
            "clients_loaded": dim_counts["clients_new"],
            "loans_loaded":   fact_counts["loans_loaded"],
            "risk_rows":      fact_counts["risk_rows"],
            "rejected":       fact_counts["rejected"],
        }

    except Exception as exc:
        ms = int((datetime.utcnow() - t0).total_seconds() * 1000)
        err = str(exc)
        try:
            if run_id is not None:
                wh.execute(
                    "UPDATE etl_runs SET status='failed', duration_ms=?, error_message=? WHERE id=?",
                    (ms, err, run_id),
                )
            else:
                wh.execute(
                    "INSERT INTO etl_runs (run_at, status, duration_ms, error_message) VALUES (?,?,?,?)",
                    (now, "failed", ms, err),
                )
            wh.commit()
        except Exception:
            pass
        log.error("Pipeline FAILED after %d ms: %s", ms, err, exc_info=True)
        raise

    finally:
        src.close()
        wh.close()


# ─────────────────────────────────────────────────────────────────────────────
#  CLI entry point
# ─────────────────────────────────────────────────────────────────────────────

def _default_source() -> Path:
    """Locate the CCMS operational database automatically."""
    for name in ("bank.db", "ccms.db"):
        p = HERE / name
        if p.exists():
            return p
    return HERE / "bank.db"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="CCMS ETL Pipeline — OLTP → Star Schema Data Warehouse",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--source",
        default=str(_default_source()),
        help="Path to the CCMS operational database (bank.db)",
    )
    parser.add_argument(
        "--warehouse",
        default=str(HERE / "warehouse.db"),
        help="Path to the data warehouse (created if it does not exist)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate extraction and transformation — no data is written",
    )
    parser.add_argument(
        "--full-reload",
        action="store_true",
        help="Truncate fact tables and reload all data from source (bypasses incremental filter)",
    )
    args = parser.parse_args()

    try:
        result = run_pipeline(
            source      = Path(args.source),
            warehouse   = Path(args.warehouse),
            dry_run     = args.dry_run,
            full_reload = args.full_reload,
        )
        sys.exit(0)
    except Exception:
        sys.exit(1)
