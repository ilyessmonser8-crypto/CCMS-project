"""
CCMS ETL Pipeline — Python replication of the SSIS packages
Replicates Master_Pipeline.dtsx logic against ccms.db → SQLite warehouse.db
(For SQL Server, swap sqlite3 for pyodbc with the appropriate connection string)

Usage:
    python 03_etl_pipeline.py                     # runs full pipeline
    python 03_etl_pipeline.py --source ccms.db    # explicit source path
    python 03_etl_pipeline.py --dry-run           # validate only, no load
"""

import argparse
import logging
import sqlite3
import sys
from datetime import datetime, date
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("ccms.etl")

HERE = Path(__file__).resolve().parent

# ── Connection helpers ────────────────────────────────────────────────────────

def source_conn(path: Path):
    """Open the operational (OLTP) database."""
    if not path.exists():
        raise FileNotFoundError(f"Source DB not found: {path}")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    log.info("Source DB  : %s", path)
    return conn


def warehouse_conn(path: Path):
    """Open (or create) the data warehouse."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row   # lets callers access columns by name
    log.info("Warehouse  : %s", path)
    return conn


# ── Warehouse schema ──────────────────────────────────────────────────────────
WAREHOUSE_DDL = """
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
CREATE TABLE IF NOT EXISTS dim_loan_product (
    product_sk   INTEGER PRIMARY KEY AUTOINCREMENT,
    product_name TEXT NOT NULL,
    loan_type    TEXT NOT NULL,
    term_months  INTEGER,
    max_amount   REAL,
    rate_band    TEXT
);
CREATE TABLE IF NOT EXISTS dim_agent (
    agent_sk      INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id      INTEGER NOT NULL,
    username      TEXT NOT NULL,
    role          TEXT,
    active_since  TEXT,
    etl_loaded_at TEXT
);
CREATE TABLE IF NOT EXISTS dim_risk_band (
    risk_sk    INTEGER PRIMARY KEY AUTOINCREMENT,
    band_label TEXT NOT NULL,
    pd_min     REAL NOT NULL,
    pd_max     REAL NOT NULL,
    color_hex  TEXT
);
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
    FOREIGN KEY (client_sk) REFERENCES dim_client(client_sk),
    FOREIGN KEY (date_sk) REFERENCES dim_date(date_sk),
    FOREIGN KEY (product_sk) REFERENCES dim_loan_product(product_sk),
    FOREIGN KEY (agent_sk) REFERENCES dim_agent(agent_sk)
);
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
    FOREIGN KEY (client_sk) REFERENCES dim_client(client_sk),
    FOREIGN KEY (date_sk) REFERENCES dim_date(date_sk),
    FOREIGN KEY (risk_band_sk) REFERENCES dim_risk_band(risk_sk)
);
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
-- Drop deprecated v1 flat-schema tables
DROP TABLE IF EXISTS ml_features;
DROP TABLE IF EXISTS fact_loans;
DROP TABLE IF EXISTS dim_clients;
-- Prevent duplicate fact rows from re-running the ETL
CREATE UNIQUE INDEX IF NOT EXISTS uix_fact_loan_id   ON fact_credit_decisions(loan_id);
-- Prevent dim_agent from accumulating duplicate rows across ETL runs
CREATE UNIQUE INDEX IF NOT EXISTS uix_dim_agent_id   ON dim_agent(agent_id);
"""

# ── Static lookups ────────────────────────────────────────────────────────────
RISK_BANDS = [
    (1, "Low",       0.00, 0.10, "#1D9E75"),
    (2, "Medium",    0.10, 0.25, "#EF9F27"),
    (3, "High",      0.25, 0.50, "#E24B4A"),
    (4, "Very High", 0.50, 1.00, "#A32D2D"),
]
LOAN_PRODUCTS = [
    ("Personal Loan S",  "Personal",  12,   50000,  "Standard"),
    ("Personal Loan M",  "Personal",  36,  100000,  "Standard"),
    ("Personal Loan L",  "Personal",  60,  200000,  "Premium"),
    ("Auto Loan",        "Auto",      48,  150000,  "Standard"),
    ("Mortgage 15yr",    "Mortgage", 180, 2000000,  "Low"),
    ("Mortgage 20yr",    "Mortgage", 240, 3000000,  "Low"),
    ("Business Loan",    "Business",  60,  500000,  "Premium"),
]

# ── Transform helpers ─────────────────────────────────────────────────────────

def credit_rating(score: int) -> str:
    if score >= 750: return "Excellent"
    if score >= 700: return "Good"
    if score >= 600: return "Fair"
    if score >= 500: return "Poor"
    return "Very Poor"


def credit_score_bucket(score: int) -> str:
    """Standard FICO-aligned buckets for BI slicers."""
    if score >= 800: return "Excellent"
    if score >= 740: return "Very Good"
    if score >= 670: return "Good"
    if score >= 580: return "Fair"
    return "Poor"


def income_bracket(income: float, employment_status: str = "") -> str:
    """Bracket income; flag zero-income clients separately to avoid distorting ratios."""
    if income == 0 or (employment_status in ("Unemployed", "Student") and income == 0):
        return "No Income"
    if income < 2000:
        return "Low"
    if income < 8000:
        return "Medium"
    return "High"


def compute_age(dob_str) -> int | None:
    if not dob_str:
        return None
    try:
        dob = date.fromisoformat(str(dob_str)[:10])
        today = date.today()
        return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
    except Exception:
        return None


def balance_to_income_ratio(balance: float, income: float):
    if income <= 0:
        return None
    return round(balance / income, 4)


def risk_segment(score: int, income: float, employment_status: str) -> str:
    """
    Composite risk tier combining credit score, income, and employment stability.
    Used as a BI filter — not the same as the ML-derived PD band.
    """
    emp = str(employment_status or "")
    no_income = income == 0
    if score < 500 and no_income:
        return "Critical"
    if score < 580 or no_income:
        return "High Risk"
    if score < 670 or emp == "Self-Employed":
        return "Subprime"
    if score >= 740 and not no_income and emp in ("Employed", "Self-Employed", "Retired"):
        return "Preferred"
    return "Standard"


def risk_band_id(pd: float) -> int:
    if pd < 0.10: return 1
    if pd < 0.25: return 2
    if pd < 0.50: return 3
    return 4


def risk_band_label(pd: float) -> str:
    return RISK_BANDS[risk_band_id(pd) - 1][1]


def ifrs9_stage(pd: float) -> str:
    """IFRS 9 ECL staging — must match thresholds in scoring.py."""
    if pd < 0.05:
        return "Stage 1"
    if pd < 0.30:
        return "Stage 2"
    return "Stage 3"


def churn_risk(score: int, pd: float, active: int) -> str:
    sc = sum([score < 550, pd > 0.40, active == 0, pd > 0.30]) * 1
    if sc >= 3: return "High"
    if sc >= 2: return "Medium"
    return "Low"


def _ensure_date_range(wh, start_year: int, end_year: int) -> int:
    """
    Populate dim_date with every calendar day from Jan 1 start_year to Dec 31 end_year.
    Power BI time-intelligence (DATESYTD, TOTALYTD, DATEADD) requires a
    contiguous, gap-free date table — a sparse table with only loan dates breaks it.
    Uses INSERT OR IGNORE so re-runs are safe.
    """
    from datetime import timedelta
    inserted = 0
    d = date(start_year, 1, 1)
    end = date(end_year, 12, 31)
    while d <= end:
        sk = int(d.isoformat().replace("-", ""))
        wh.execute("""
            INSERT OR IGNORE INTO dim_date
              (date_sk,full_date,year,quarter,month,month_name,week,day_of_week,is_weekend)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, (
            sk, d.isoformat(), d.year,
            (d.month - 1) // 3 + 1,
            d.month, d.strftime("%B"),
            d.isocalendar()[1],
            d.strftime("%A"),
            1 if d.weekday() >= 5 else 0,
        ))
        inserted += wh.execute("SELECT changes()").fetchone()[0]
        d += timedelta(days=1)
    return inserted


def date_to_sk(d) -> int | None:
    if not d: return None
    try:
        return int(str(d)[:10].replace("-", ""))
    except Exception:
        return None


def _ensure_date_sk(wh, d_str, now: str) -> int | None:
    """Insert a dim_date row if missing; return date_sk or None."""
    sk = date_to_sk(d_str)
    if sk is None:
        return None
    if not wh.execute("SELECT 1 FROM dim_date WHERE date_sk=?", (sk,)).fetchone():
        try:
            dt = date.fromisoformat(str(d_str)[:10])
            wh.execute(
                """INSERT OR IGNORE INTO dim_date
                   (date_sk,full_date,year,quarter,month,month_name,week,day_of_week,is_weekend)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    sk, dt.isoformat(), dt.year,
                    (dt.month - 1) // 3 + 1,
                    dt.month,
                    dt.strftime("%B"),
                    dt.isocalendar()[1],
                    dt.strftime("%A"),
                    1 if dt.weekday() >= 5 else 0,
                ),
            )
        except Exception:
            return None
    return sk


def col(row, *names, default=None):
    keys = row.keys() if hasattr(row, "keys") else []
    for n in names:
        if n in keys:
            return row[n]
    return default


# ── PACKAGE 1 — Extract ───────────────────────────────────────────────────────

def _last_successful_run(wh) -> str:
    """Return timestamp of last successful ETL run, or epoch if none."""
    try:
        row = wh.execute(
            "SELECT run_at FROM etl_runs WHERE status='success' ORDER BY run_at DESC LIMIT 1"
        ).fetchone()
        return row[0] if row else "1900-01-01T00:00:00"
    except Exception:
        return "1900-01-01T00:00:00"


def extract(src, wh, full_reload: bool = False) -> tuple[list, list, list]:
    """
    Package 1 — Extract.
    Clients and users: always full reload (small tables).
    Loans: incremental — only rows newer than last successful run.
    Pass full_reload=True to bypass the incremental filter.
    """
    log.info("[Package 1] Extracting from source…")
    clients = src.execute("SELECT * FROM clients").fetchall()
    try:
        users = src.execute("SELECT * FROM users").fetchall()
    except Exception:
        users = []

    if full_reload:
        last_ts = "1900-01-01T00:00:00"
        log.info("  Full reload — loading all loans")
    else:
        last_ts = _last_successful_run(wh)
        log.info("  Incremental — loans newer than %s", last_ts)

    try:
        loans = src.execute(
            "SELECT * FROM loans WHERE created_at > ? OR created_at IS NULL",
            (last_ts,)
        ).fetchall()
    except Exception:
        loans = src.execute("SELECT * FROM loans").fetchall()
        log.warning("  created_at not on loans table — fell back to full load")

    log.info("  Extracted: %d clients, %d loans, %d users",
             len(clients), len(loans), len(users))
    return clients, loans, users


# ── PACKAGE 2 — Transform ─────────────────────────────────────────────────────

def transform_client(c, now: str) -> tuple:
    score   = col(c, "credit_score") or 500
    income_val = float(col(c, "monthly_income", "income") or 0)
    emp     = col(c, "employment_status") or ""
    balance = float(col(c, "account_balance") or 0)
    dob     = col(c, "date_of_birth")

    # Split full name into first / last for BI convenience
    full  = col(c, "full_name") or ""
    parts = full.strip().split(" ", 1)
    first = parts[0] if parts else ""
    last  = parts[1] if len(parts) > 1 else ""

    return (
        col(c, "id"),                                       # client_id
        full,                                               # full_name
        first,                                              # first_name
        last,                                               # last_name
        col(c, "cin", "national_id"),                      # cin
        col(c, "client_type"),                             # client_type
        col(c, "city"),                                    # city
        col(c, "region"),                                  # region
        col(c, "country", default="Tunisia"),              # country
        emp,                                               # employment_status
        score,                                             # credit_score
        credit_rating(score),                              # credit_rating
        income_val,                                        # income
        balance,                                           # account_balance
        str(dob)[:10] if dob else None,                   # date_of_birth (ISO text)
        compute_age(dob),                                  # age
        income_bracket(income_val, emp),                   # income_bracket
        credit_score_bucket(score),                        # credit_score_bucket
        balance_to_income_ratio(balance, income_val),      # balance_to_income_ratio
        risk_segment(score, income_val, emp),              # risk_segment
        1 if income_val == 0 else 0,                      # no_income_flag
        str(col(c, "created_at", "registration_date") or ""),  # row_effective_date
        None,                                              # row_expiry_date
        1,                                                 # is_current
        now,                                              # etl_loaded_at
    )


def transform_loan(l, client_map: dict, now: str) -> tuple | None:
    c      = client_map.get(col(l, "client_id"))
    if not c: return None
    income = col(c, "monthly_income", "income") or 0
    amount = col(l, "amount") or 0
    dur    = col(l, "duration_months", default=12) or 12
    pd_val = col(l, "probability_of_default", "pd_score") or 0
    lgd    = col(l, "loss_given_default", "lgd_score") or 0
    ead    = col(l, "exposure_at_default", "ead_score") or amount
    # Trust pre-computed EL from scoring model; derive only if genuinely absent
    el_src = col(l, "expected_loss")
    el     = el_src if el_src is not None else round(pd_val * lgd * ead, 4)
    monthly = amount / dur if dur > 0 else 0
    dti    = monthly / income if income > 0 else 1.0
    lti    = amount / (income * 12) if income > 0 else 99.0
    status = col(l, "status") or "Pending"

    # Reject row if invalid
    if amount <= 0:
        log.warning("  Rejected loan %s — zero amount", col(l, "id"))
        return None

    # override_flag: 1 when the agent overrode the model's recommendation.
    # Requires a model_recommendation column on the loans table — set to 0 until available.
    override = 0

    return (
        col(l, "client_id"),
        None,           # date_sk — resolved via _ensure_date_sk in load_facts
        None,           # product_sk
        None,           # agent_sk
        risk_band_id(pd_val),
        col(l, "id"),
        amount,
        dur,
        col(l, "interest_rate", default=0),
        pd_val, lgd, ead, el,
        round(dti, 4), round(lti, 4), round(monthly, 2),
        status,
        col(l, "model_version") or "CCMS-scorecard-v1.0",
        override,
        ifrs9_stage(pd_val),
        now,
    )


# ── PACKAGE 3 — Load ──────────────────────────────────────────────────────────

# ── PACKAGE 3 — Load Dimensions ────────────────────────────────────────────────
def load_dimensions(wh, clients, users, dry_run: bool, now: str) -> dict:
    log.info("[Package 3] Loading dimensions into warehouse…")
    
    if not dry_run:
        # Never delete any dimension — deleting dim_agent rotates its auto-increment
        # PK every run, breaking FK references in existing fact rows.
        pass
        
    if not dry_run:
        for r in RISK_BANDS:
            # INSERT OR IGNORE prevents duplicate rows on every ETL run
            wh.execute("INSERT OR IGNORE INTO dim_risk_band (risk_sk, band_label, pd_min, pd_max, color_hex) VALUES (?,?,?,?,?)", r)
            
        if not wh.execute("SELECT 1 FROM dim_loan_product LIMIT 1").fetchone():
            wh.executemany(
                "INSERT INTO dim_loan_product(product_name,loan_type,term_months,max_amount,rate_band) VALUES(?,?,?,?,?)",
                LOAN_PRODUCTS,
            )

    clients_loaded  = 0
    clients_updated = 0
    if not dry_run:
        for c in clients:
            cid = col(c, "id")
            existing = wh.execute(
                """SELECT client_sk, income, account_balance, credit_score,
                          employment_status, city, region, country
                   FROM dim_client WHERE client_id=? AND is_current=1""", (cid,)
            ).fetchone()
            if existing:
                # SCD-2: expire and re-insert only when tracked fields actually changed.
                new_income  = float(col(c, "monthly_income", "income") or 0)
                new_balance = float(col(c, "account_balance") or 0)
                new_score   = int(col(c, "credit_score") or 500)
                new_emp     = col(c, "employment_status") or ""
                new_city    = col(c, "city") or ""
                new_region  = col(c, "region") or ""
                new_country = col(c, "country", default="Tunisia") or "Tunisia"
                changed = (
                    existing["income"]               != new_income
                    or existing["account_balance"]   != new_balance
                    or existing["credit_score"]      != new_score
                    or (existing["employment_status"] or "") != new_emp
                    or (existing["city"] or "")      != new_city
                    or (existing["region"] or "")    != new_region
                    or (existing["country"] or "")   != new_country
                )
                if changed:
                    # Expire the old row
                    wh.execute(
                        "UPDATE dim_client SET is_current=0, row_expiry_date=? WHERE client_sk=?",
                        (now[:10], existing["client_sk"])
                    )
                    # Insert a new current row
                    wh.execute("""
                        INSERT INTO dim_client
                          (client_id,full_name,first_name,last_name,cin,client_type,
                           city,region,country,employment_status,credit_score,credit_rating,
                           income,account_balance,date_of_birth,age,income_bracket,
                           credit_score_bucket,balance_to_income_ratio,risk_segment,
                           no_income_flag,row_effective_date,row_expiry_date,is_current,etl_loaded_at)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """, transform_client(c, now))
                    clients_updated += 1
                continue
            wh.execute("""
                INSERT INTO dim_client
                  (client_id,full_name,first_name,last_name,cin,client_type,
                   city,region,country,employment_status,credit_score,credit_rating,
                   income,account_balance,date_of_birth,age,income_bracket,
                   credit_score_bucket,balance_to_income_ratio,risk_segment,
                   no_income_flag,row_effective_date,row_expiry_date,is_current,etl_loaded_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, transform_client(c, now))
            clients_loaded += 1
    log.info("  dim_client : %d new, %d SCD-2 updates", clients_loaded, clients_updated)

    agents_loaded = 0
    if not dry_run:
        for u in users:
            wh.execute("""
                INSERT OR IGNORE INTO dim_agent (agent_id,username,role,active_since,etl_loaded_at)
                VALUES (?,?,?,?,?)
            """, (u["id"], u["username"], u["role"],
                  str(col(u, "created_at") or ""), now))
            agents_loaded += wh.execute("SELECT changes()").fetchone()[0]
    log.info("  dim_agent  : %d new rows", agents_loaded)

    return {
        "clients_loaded": clients_loaded,
        "agents_loaded": agents_loaded,
    }


# ── PACKAGE 4 — Load Facts (Credit Decisions & Risks) ─────────────────────────
def load_facts(wh, loans, clients, dry_run: bool, now: str, run_id: int | None = None,
               full_reload: bool = False) -> dict:
    log.info("[Package 4] Loading facts into warehouse…")

    if not dry_run and full_reload:
        # Hard truncate so full-reload starts with a clean slate.
        wh.execute("DELETE FROM fact_credit_decisions")
        wh.execute("DELETE FROM fact_credit_risk")
        log.info("  Full reload — cleared existing fact rows")

    client_map = {col(c, "id"): c for c in clients}
    sk_map = {}
    if not dry_run:
        for row in wh.execute("SELECT client_sk, client_id FROM dim_client WHERE is_current=1").fetchall():
            sk_map[row[1]] = row[0]

    product_sk = 1
    if not dry_run:
        prod_row = wh.execute("SELECT product_sk FROM dim_loan_product LIMIT 1").fetchone()
        if prod_row:
            product_sk = prod_row[0]

    agent_sk = None
    if not dry_run:
        agent_row = wh.execute("SELECT agent_sk FROM dim_agent LIMIT 1").fetchone()
        if agent_row:
            agent_sk = agent_row[0]

    loans_loaded = 0
    risk_rows_loaded = 0
    reject_count = 0

    if not dry_run:
        for l in loans:
            row = transform_loan(l, client_map, now)
            if row is None:
                reject_count += 1
                continue
            
            csk = sk_map.get(col(l, "client_id"))
            if not csk:
                reject_count += 1
                continue

            # Resolve date_sk — warn and flag when loan has no created_at.
            loan_date_raw = col(l, "created_at")
            is_backdated = 0
            if not loan_date_raw:
                loan_date_raw = datetime.utcnow().strftime("%Y-%m-%d")
                is_backdated = 1
                log.warning(
                    "  Loan %s has no created_at — using today as date (backdated_flag=1)",
                    col(l, "id"),
                )
            date_sk = _ensure_date_sk(wh, loan_date_raw, now)

            # Skip loans already loaded in a previous run
            already_loaded = wh.execute(
                "SELECT 1 FROM fact_credit_decisions WHERE loan_id=?", (col(l, "id"),)
            ).fetchone()
            if already_loaded:
                continue

            wh.execute("""
                INSERT INTO fact_credit_decisions
                  (client_sk,date_sk,product_sk,agent_sk,loan_id,
                   loan_amount,duration_months,interest_rate,
                   probability_of_default,loss_given_default,exposure_at_default,
                   expected_loss,debt_ratio,loan_to_income,monthly_installment,
                   decision_status,model_version,override_flag,ifrs9_stage,
                   backdated_flag,etl_run_id,etl_loaded_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                csk,
                date_sk,
                product_sk,
                agent_sk,
                row[5],              # loan_id
                row[6],              # loan_amount
                row[7],              # duration_months
                row[8],              # interest_rate
                row[9],              # pd
                row[10],             # lgd
                row[11],             # ead
                row[12],             # expected_loss
                row[13],             # debt_ratio
                row[14],             # loan_to_income
                row[15],             # monthly_installment
                row[16],             # decision_status
                row[17],             # model_version
                row[18],             # override_flag
                row[19],             # ifrs9_stage
                is_backdated,        # backdated_flag
                run_id,              # etl_run_id
                now,                 # etl_loaded_at
            ))
            loans_loaded += 1

            wh.execute("""
                INSERT INTO fact_credit_risk
                  (client_sk, date_sk, pd, lgd, ead, expected_loss, risk_band_sk,
                   etl_run_id, etl_loaded_at)
                VALUES (?,?,?,?,?,?,?,?,?)
            """, (
                csk,
                date_sk,
                row[9],              # pd
                row[10],             # lgd
                row[11],             # ead
                row[12],             # expected_loss
                row[4],              # risk_band_sk
                run_id,              # etl_run_id
                now,                 # etl_loaded_at
            ))
            risk_rows_loaded += 1

    if reject_count:
        log.warning("  Rejected   : %d invalid loan rows", reject_count)
    log.info("  fact_credit_decisions : %d rows", loans_loaded)
    log.info("  fact_credit_risk      : %d rows", risk_rows_loaded)

    return {
        "loans_loaded": loans_loaded,
        "risk_rows": risk_rows_loaded,
        "rejected": reject_count,
    }


# ── PACKAGE 4 — Power BI refresh (stub) ──────────────────────────────────────

def trigger_powerbi_refresh():
    """
    POST to Power BI REST API to refresh the CCMS dataset.
    Requires env vars: PBI_CLIENT_ID, PBI_CLIENT_SECRET, PBI_TENANT_ID,
                       PBI_WORKSPACE_ID, PBI_DATASET_ID
    """
    import os, urllib.request, json
    tenant   = os.getenv("PBI_TENANT_ID")
    client   = os.getenv("PBI_CLIENT_ID")
    secret   = os.getenv("PBI_CLIENT_SECRET")
    ws       = os.getenv("PBI_WORKSPACE_ID")
    dataset  = os.getenv("PBI_DATASET_ID")

    if not all([tenant, client, secret, ws, dataset]):
        log.info("[Package 4] Power BI env vars not set — skipping refresh.")
        return

    # Acquire token
    token_url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
    body = f"grant_type=client_credentials&client_id={client}&client_secret={secret}" \
           f"&scope=https://analysis.windows.net/powerbi/api/.default"
    req = urllib.request.Request(token_url, body.encode(), method="POST")
    with urllib.request.urlopen(req) as r:
        token = json.loads(r.read())["access_token"]

    # Trigger refresh
    refresh_url = f"https://api.powerbi.com/v1.0/myorg/groups/{ws}/datasets/{dataset}/refreshes"
    req = urllib.request.Request(
        refresh_url, b"{}",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as r:
        log.info("[Package 4] Power BI refresh triggered — HTTP %s", r.status)


# ── Main orchestrator ─────────────────────────────────────────────────────────

_ALLOWED_DIM_CLIENT_ALTER_COLS = frozenset({
    "first_name", "last_name", "date_of_birth", "age",
    "income_bracket", "credit_score_bucket", "balance_to_income_ratio",
    "risk_segment", "no_income_flag",
})


def _migrate_dim_client_schema(wh) -> None:
    """Add derived/BI columns to dim_client for warehouses created before the STB update."""
    cols = {row[1] for row in wh.execute("PRAGMA table_info(dim_client)").fetchall()}
    if not cols:
        return
    new_cols = [
        ("first_name",              "TEXT"),
        ("last_name",               "TEXT"),
        ("date_of_birth",           "TEXT"),
        ("age",                     "INTEGER"),
        ("income_bracket",          "TEXT"),
        ("credit_score_bucket",     "TEXT"),
        ("balance_to_income_ratio", "REAL"),
        ("risk_segment",            "TEXT"),
        ("no_income_flag",          "INTEGER DEFAULT 0"),
    ]
    for col_name, col_type in new_cols:
        if col_name not in cols and col_name in _ALLOWED_DIM_CLIENT_ALTER_COLS:
            wh.execute(f"ALTER TABLE dim_client ADD COLUMN {col_name} {col_type}")


def _migrate_etl_runs_schema(wh) -> None:
    """Rename features_built → risk_rows on warehouses created before v2 migration."""
    cols = {row[1] for row in wh.execute("PRAGMA table_info(etl_runs)").fetchall()}
    if not cols:
        return
    if "risk_rows" not in cols and "features_built" in cols:
        wh.execute("ALTER TABLE etl_runs RENAME COLUMN features_built TO risk_rows")


def _migrate_fact_credit_risk_schema(wh) -> None:
    """Add etl_loaded_at to fact_credit_risk if missing (pre-fix warehouse.db)."""
    cols = {row[1] for row in wh.execute("PRAGMA table_info(fact_credit_risk)").fetchall()}
    if cols and "etl_loaded_at" not in cols:
        wh.execute("ALTER TABLE fact_credit_risk ADD COLUMN etl_loaded_at TEXT")


def _migrate_fact_credit_decisions_schema(wh) -> None:
    """Add columns introduced after initial warehouse creation."""
    cols = {row[1] for row in wh.execute("PRAGMA table_info(fact_credit_decisions)").fetchall()}
    if not cols:
        return
    if "override_flag" not in cols:
        wh.execute("ALTER TABLE fact_credit_decisions ADD COLUMN override_flag INTEGER DEFAULT 0")
    if "ifrs9_stage" not in cols:
        wh.execute("ALTER TABLE fact_credit_decisions ADD COLUMN ifrs9_stage TEXT")


def _migrate_fact_lineage_schema(wh) -> None:
    """Add etl_run_id and backdated_flag to fact tables (v3 lineage columns)."""
    for table, new_cols in [
        ("fact_credit_decisions", [("backdated_flag", "INTEGER DEFAULT 0"), ("etl_run_id", "INTEGER")]),
        ("fact_credit_risk",      [("etl_run_id", "INTEGER")]),
    ]:
        cols = {row[1] for row in wh.execute(f"PRAGMA table_info({table})").fetchall()}
        if not cols:
            continue
        for col_name, col_type in new_cols:
            if col_name not in cols:
                wh.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type}")


def _log_model_performance(wh, run_id: int, now: str) -> None:
    """Record ML artifact metrics in the warehouse for drift tracking."""
    try:
        import joblib as _jl
        artifact_path = HERE / "ml_models" / "credit_risk_model.joblib"
        if not artifact_path.exists():
            return
        art = _jl.load(artifact_path)
        # Skip DW-only models that are not valid for inference
        if art.get("requires_warehouse_features"):
            return
        m = art.get("metrics", {})
        wh.execute("""
            INSERT INTO model_performance_log
              (logged_at, model_version, trained_at, data_source, n_samples,
               pd_auc, lgd_mae, decision_threshold, etl_run_id)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, (
            now,
            art.get("model_version", "unknown"),
            art.get("trained_at"),
            art.get("data_source", "unknown"),
            art.get("n_samples"),
            m.get("pd_auc"),
            m.get("lgd_mae"),
            art.get("decision_threshold"),
            run_id,
        ))
        log.info("[Model log] Recorded metrics for %s (AUC=%s)",
                 art.get("model_version"), m.get("pd_auc", "N/A"))
    except Exception as e:
        log.warning("Could not log model performance metrics: %s", e)


def run_pipeline(source: Path, warehouse: Path, dry_run: bool = False, full_reload: bool = False) -> dict:
    t0  = datetime.utcnow()
    now = t0.isoformat()

    src = source_conn(source)
    wh  = warehouse_conn(warehouse)
    wh.executescript(WAREHOUSE_DDL)
    wh.execute("PRAGMA foreign_keys = ON")
    _migrate_dim_client_schema(wh)
    _migrate_etl_runs_schema(wh)
    _migrate_fact_credit_risk_schema(wh)
    _migrate_fact_credit_decisions_schema(wh)
    _migrate_fact_lineage_schema(wh)

    # Pre-insert the run record so fact rows can reference its ID for lineage.
    run_id = None
    if not dry_run:
        wh.execute("INSERT INTO etl_runs (run_at, status) VALUES (?, 'running')", (now,))
        wh.commit()
        run_id = wh.execute("SELECT last_insert_rowid()").fetchone()[0]
        log.info("ETL run ID : %d", run_id)

    try:
        clients, loans, users = extract(src, wh, full_reload=full_reload)
        dim_counts  = load_dimensions(wh, clients, users, dry_run, now)
        fact_counts = load_facts(wh, loans, clients, dry_run, now, run_id=run_id, full_reload=full_reload)

        counts = {
            "clients_loaded": dim_counts["clients_loaded"],
            "loans_loaded":   fact_counts["loans_loaded"],
            "risk_rows":      fact_counts["risk_rows"],
            "rejected":       fact_counts["rejected"],
        }

        if not dry_run:
            # Ensure dim_date has a full continuous calendar so Power BI
            # time-intelligence functions (DATESYTD, TOTALYTD, DATEADD) work.
            current_year = datetime.utcnow().year
            date_rows = _ensure_date_range(wh, current_year - 1, current_year + 1)
            if date_rows:
                log.info("  dim_date: populated %d new calendar days (%d-%d)",
                         date_rows, current_year - 1, current_year + 1)
            wh.commit()

        ms = int((datetime.utcnow() - t0).total_seconds() * 1000)

        if not dry_run:
            wh.execute("""
                UPDATE etl_runs
                   SET status='success', clients_loaded=?, loans_loaded=?,
                       risk_rows=?, duration_ms=?
                 WHERE id=?
            """, (counts["clients_loaded"], counts["loans_loaded"],
                  counts["risk_rows"], ms, run_id))
            _log_model_performance(wh, run_id, now)
            wh.commit()

        log.info("Pipeline completed in %dms — %s", ms,
                 "DRY RUN (no data written)" if dry_run else "SUCCESS")

        # Power BI refresh is a separate step — its failure must not mark
        # the ETL as failed, since the warehouse data was loaded correctly.
        if not dry_run:
            try:
                trigger_powerbi_refresh()
            except Exception as pbi_err:
                log.warning("[Package 5] Power BI refresh failed (data load was successful): %s", pbi_err)

        return {"status": "success", "duration_ms": ms, **counts}

    except Exception as e:
        ms = int((datetime.utcnow() - t0).total_seconds() * 1000)
        try:
            if run_id is not None:
                wh.execute(
                    "UPDATE etl_runs SET status='failed', duration_ms=?, error_message=? WHERE id=?",
                    (ms, str(e), run_id),
                )
            else:
                wh.execute(
                    "INSERT INTO etl_runs (run_at,status,duration_ms,error_message) VALUES(?,?,?,?)",
                    (now, "failed", ms, str(e)),
                )
            wh.commit()
        except Exception:
            pass
        log.error("Pipeline FAILED: %s", e, exc_info=True)
        raise

    finally:
        src.close()
        wh.close()


def _default_source() -> Path:
    for name in ("bank.db", "ccms.db"):
        p = HERE / name
        if p.exists():
            return p
    return HERE / "bank.db"


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="CCMS ETL pipeline")
    p.add_argument("--source",      default=str(_default_source()), help="Source SQLite DB path")
    p.add_argument("--warehouse",   default="warehouse.db",  help="Target warehouse DB path")
    p.add_argument("--dry-run",     action="store_true",     help="Validate only, no writes")
    p.add_argument("--full-reload", action="store_true",     help="Bypass incremental filter; reload all loans")
    args = p.parse_args()

    result = run_pipeline(
        Path(args.source),
        Path(args.warehouse),
        dry_run=args.dry_run,
        full_reload=args.full_reload,
    )
    sys.exit(0 if result["status"] == "success" else 1)
