"""
CCMS — Warehouse-based ML model training  (CRISP-DM Phase 3–6 from data warehouse)
====================================================================================
Trains PD, LGD, and EAD models from aggregated client/loan features stored in the
star-schema warehouse (warehouse.db) produced by the ETL pipeline.

⚠️  IMPORTANT — Feature availability constraint (CRISP-DM Phase 1):
    This script trains on 15 portfolio-level features (avg_pd, total_loans, …)
    that exist in the warehouse but are NOT available at loan-application inference
    time for NEW clients who have no prior loan history.

    Use cases:
      ✅  Returning clients with ≥ 1 completed loan in the warehouse
      ❌  New clients (no history) — falls back to train_ml_model.py scorecard

    For a model that works for ALL clients at inference, use train_ml_model.py
    (8 features available at application time).

Usage:
    python train_ml_model_dw.py
    python train_ml_model_dw.py --warehouse warehouse.db --out ml_models/credit_risk_model.joblib
"""

import argparse
import logging
import sqlite3
import warnings
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import GradientBoostingClassifier, GradientBoostingRegressor
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (classification_report, mean_absolute_error,
                             roc_auc_score)
from sklearn.model_selection import cross_val_score, train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

warnings.filterwarnings("ignore")
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s  %(levelname)-8s  %(message)s",
                    datefmt="%H:%M:%S")
log = logging.getLogger("ccms.ml")

# ── Feature columns used by all three models ──────────────────────────────────
# Encoding is handled inside each Pipeline (OneHotEncoder) — pass raw strings.
DW_NUMERIC_FEATURES = [
    "income", "account_balance", "credit_score",
    "total_loans", "total_loan_amount", "avg_pd", "avg_lgd", "avg_ead",
    "total_expected_loss", "active_loans", "defaulted_loans", "approved_loans",
    "max_debt_ratio", "avg_loan_to_income",
]
DW_CATEGORICAL_FEATURES = ["employment_status"]
FEATURE_COLS = DW_NUMERIC_FEATURES + DW_CATEGORICAL_FEATURES
MODEL_VERSION       = "CCMS-ML-v2.0"
DECISION_THRESHOLD  = 0.30   # PD < 30% → Approved (matches scoring.py)
MIN_SAMPLES         = 50     # minimum rows before training is meaningful


def _make_dw_preprocessor() -> ColumnTransformer:
    """Scale numerics + OHE categorical; unknown employment values are ignored gracefully."""
    return ColumnTransformer([
        ("num", StandardScaler(), DW_NUMERIC_FEATURES),
        ("cat", OneHotEncoder(handle_unknown="ignore", sparse_output=False), DW_CATEGORICAL_FEATURES),
    ])


# ── Load data ─────────────────────────────────────────────────────────────────

def load_features(warehouse: Path) -> pd.DataFrame:
    if not warehouse.exists():
        raise FileNotFoundError(f"Warehouse DB not found: {warehouse}. Run the ETL first.")
    conn = sqlite3.connect(warehouse)
    query = """
        SELECT 
            c.client_id,
            c.income,
            c.account_balance,
            c.credit_score,
            c.employment_status,
            COUNT(f.loan_id) AS total_loans,
            COALESCE(SUM(f.loan_amount), 0) AS total_loan_amount,
            COALESCE(AVG(f.probability_of_default), 0) AS avg_pd,
            COALESCE(AVG(f.loss_given_default), 0) AS avg_lgd,
            COALESCE(AVG(f.exposure_at_default), 0) AS avg_ead,
            COALESCE(SUM(f.expected_loss), 0) AS total_expected_loss,
            SUM(CASE WHEN LOWER(f.decision_status) IN ('pending', 'approved', 'active') THEN 1 ELSE 0 END) AS active_loans,
            SUM(CASE WHEN LOWER(f.decision_status) IN ('rejected', 'defaulted') THEN 1 ELSE 0 END) AS defaulted_loans,
            SUM(CASE WHEN LOWER(f.decision_status) = 'approved' THEN 1 ELSE 0 END) AS approved_loans,
            COALESCE(MAX(f.debt_ratio), 0) AS max_debt_ratio,
            COALESCE(AVG(f.loan_to_income), 0) AS avg_loan_to_income
        FROM dim_client c
        LEFT JOIN fact_credit_decisions f ON c.client_sk = f.client_sk
        WHERE c.is_current = 1
        GROUP BY c.client_id, c.income, c.account_balance, c.credit_score, c.employment_status
    """
    df = pd.read_sql(query, conn)
    conn.close()
    log.info("Loaded %d client feature records dynamically from warehouse tables", len(df))
    return df


# ── Feature engineering ───────────────────────────────────────────────────────

def engineer_features(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    # Encoding is delegated to the Pipeline's OneHotEncoder — keep the raw string column.
    df["employment_status"] = df["employment_status"].fillna("Unknown")
    df["credit_score"]      = df["credit_score"].fillna(500)
    df["income"]            = df["income"].fillna(0)
    df["account_balance"]   = df["account_balance"].fillna(0)
    df["max_debt_ratio"]    = df["max_debt_ratio"].fillna(1.0)
    df.fillna(0, inplace=True)
    return df


# ── Synthetic targets (no historical default column → derive from rules) ──────

def derive_targets(df: pd.DataFrame) -> pd.DataFrame:
    """
    Derive PD / LGD / EAD targets from warehouse features.
    In production, replace with real historical default flags.
    """
    df = df.copy()
    # PD: defaulted_loans > 0 or avg_pd > 0.40
    df["target_default"] = (
        (df["defaulted_loans"] > 0) | (df["avg_pd"] > 0.40)
    ).astype(int)

    # LGD: continuous — use avg_lgd directly as target
    df["target_lgd"] = df["avg_lgd"].clip(0.25, 0.75)

    # EAD: continuous — avg_ead
    df["target_ead"] = df["avg_ead"].clip(lower=0)

    n_default = df["target_default"].sum()
    log.info("Target distribution — defaulted: %d / %d (%.1f%%)",
             n_default, len(df), 100 * n_default / max(len(df), 1))
    return df


# ── Train models ──────────────────────────────────────────────────────────────

def train_pd_model(X_train, y_train, X_test, y_test):
    """PD — binary classifier (Gradient Boosting)."""
    log.info("Training PD model (GradientBoostingClassifier)…")
    pipe = Pipeline([
        ("prep", _make_dw_preprocessor()),
        ("clf", GradientBoostingClassifier(
            n_estimators=200,
            learning_rate=0.05,
            max_depth=4,
            subsample=0.8,
            random_state=42,
        )),
    ])
    pipe.fit(X_train, y_train)

    if len(np.unique(y_test)) > 1:
        y_prob = pipe.predict_proba(X_test)[:, 1]
        auc    = roc_auc_score(y_test, y_prob)
        log.info("PD model — ROC-AUC: %.4f", auc)
    else:
        log.warning("PD test set has only one class — AUC not computed")

    log.info("PD classification report:\n%s",
             classification_report(y_test, pipe.predict(X_test),
                                   target_names=["No default", "Default"]))
    return pipe


def train_lgd_model(X_train, y_train, X_test, y_test):
    """LGD — regression (Gradient Boosting)."""
    log.info("Training LGD model (GradientBoostingRegressor)…")
    pipe = Pipeline([
        ("prep", _make_dw_preprocessor()),
        ("reg", GradientBoostingRegressor(
            n_estimators=150,
            learning_rate=0.05,
            max_depth=3,
            subsample=0.8,
            random_state=42,
        )),
    ])
    pipe.fit(X_train, y_train)
    mae = mean_absolute_error(y_test, pipe.predict(X_test))
    log.info("LGD model  — MAE: %.4f", mae)
    return pipe


def train_ead_model(X_train, y_train, X_test, y_test):
    """EAD — regression (Gradient Boosting)."""
    log.info("Training EAD model (GradientBoostingRegressor)…")
    pipe = Pipeline([
        ("prep", _make_dw_preprocessor()),
        ("reg", GradientBoostingRegressor(
            n_estimators=150,
            learning_rate=0.05,
            max_depth=3,
            subsample=0.8,
            random_state=42,
        )),
    ])
    pipe.fit(X_train, y_train)
    mae = mean_absolute_error(y_test, pipe.predict(X_test))
    log.info("EAD model  — MAE: %.2f TND", mae)
    return pipe


# ── Main ──────────────────────────────────────────────────────────────────────

def train(warehouse: Path, output: Path):
    log.info("=== CCMS DW ML Training ===")
    df = load_features(warehouse)

    if len(df) < MIN_SAMPLES:
        raise ValueError(
            f"Only {len(df)} client feature rows — need at least {MIN_SAMPLES} for a "
            "meaningful model.  Run the ETL pipeline to populate the warehouse, or use "
            "train_ml_model.py (synthetic data) for development."
        )

    df = engineer_features(df)
    df = derive_targets(df)

    log.info("Dataset: %d rows, default rate: %.2f%%",
             len(df), df["target_default"].sum() / len(df) * 100)

    # Pass DataFrames (not numpy arrays) so the ColumnTransformer can select
    # columns by name and apply OHE to employment_status correctly.
    X = df[FEATURE_COLS]
    y_pd  = df["target_default"].values
    y_lgd = df["target_lgd"].values
    y_ead = df["target_ead"].values

    X_train, X_test, y_pd_tr, y_pd_te = train_test_split(
        X, y_pd, test_size=0.2, random_state=42, stratify=y_pd if y_pd.sum() > 5 else None
    )
    _, _, y_lgd_tr, y_lgd_te = train_test_split(X, y_lgd, test_size=0.2, random_state=42)
    _, _, y_ead_tr, y_ead_te = train_test_split(X, y_ead, test_size=0.2, random_state=42)

    pd_model  = train_pd_model(X_train, y_pd_tr,  X_test, y_pd_te)
    lgd_model = train_lgd_model(X_train, y_lgd_tr, X_test, y_lgd_te)
    ead_model = train_ead_model(X_train, y_ead_tr, X_test, y_ead_te)

    # ── Phase 5 — Evaluation metrics ────────────────────────────────────────
    from sklearn.metrics import (
        accuracy_score, mean_absolute_error, roc_auc_score,
        precision_score, recall_score, f1_score, confusion_matrix,
    )
    y_prob = pd_model.predict_proba(X_test)[:, 1]
    y_pred = (y_prob >= DECISION_THRESHOLD).astype(int)

    metrics = {}
    if len(np.unique(y_pd_te)) > 1:
        metrics["pd_auc"]       = round(float(roc_auc_score(y_pd_te, y_prob)), 4)
    else:
        metrics["pd_auc"]       = None
        log.warning("Only one class in test set — AUC not computed.")
    metrics["pd_accuracy"]      = round(float(accuracy_score(y_pd_te, y_pred)), 4)
    metrics["pd_precision"]     = round(float(precision_score(y_pd_te, y_pred, zero_division=0)), 4)
    metrics["pd_recall"]        = round(float(recall_score(y_pd_te, y_pred, zero_division=0)), 4)
    metrics["pd_f1"]            = round(float(f1_score(y_pd_te, y_pred, zero_division=0)), 4)
    metrics["confusion_matrix"] = confusion_matrix(y_pd_te, y_pred).tolist()
    metrics["lgd_mae"]          = round(float(mean_absolute_error(y_lgd_te, lgd_model.predict(X_test))), 4)
    metrics["ead_mae"]          = round(float(mean_absolute_error(y_ead_te, ead_model.predict(X_test))), 2)
    metrics["training_rows"]    = int(len(X_train))
    metrics["test_rows"]        = int(len(X_test))

    log.info("=== Phase 5 — Evaluation ===")
    for k, v in metrics.items():
        if k != "confusion_matrix":
            log.info("  %s: %s", k, v)

    # ── Phase 6 — Deployment ────────────────────────────────────────────────
    output.parent.mkdir(parents=True, exist_ok=True)
    artifact = {
        "model_version":               MODEL_VERSION,
        "feature_columns":             FEATURE_COLS,
        # Encoding is inside each Pipeline — no separate encoder object needed.
        "requires_warehouse_features": True,   # signals scoring.py to fall back to scorecard
        "pd_model":                    pd_model,
        "lgd_model":                   lgd_model,
        "ead_model":                   ead_model,
        "decision_threshold":          DECISION_THRESHOLD,
        "metrics":                     metrics,
        "trained_at":                  pd.Timestamp.utcnow().isoformat(),
        "n_samples":                   len(df),
        "inference_note": (
            "Warehouse-derived features (portfolio aggregates). "
            "Only valid for returning clients with prior loan history in warehouse.db. "
            "For new clients, use train_ml_model.py (8 inference-time features)."
        ),
    }
    joblib.dump(artifact, output)
    log.info("=== Phase 6 — Deployment ===")
    log.info("  Artifact saved → %s  (%.1f KB)", output, output.stat().st_size / 1024)
    log.info("  Version: %s  |  Threshold: %.2f  |  AUC: %s",
             MODEL_VERSION, DECISION_THRESHOLD, metrics.get("pd_auc", "N/A"))
    return artifact


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="CCMS ML training")
    p.add_argument("--warehouse", default="warehouse.db",
                   help="Warehouse DB path (v2 star schema)")
    p.add_argument("--out",       default="ml_models/credit_risk_model_dw.joblib",
                   help="Output .joblib artifact path (separate from the primary inference model)")
    args = p.parse_args()
    train(Path(args.warehouse), Path(args.out))
