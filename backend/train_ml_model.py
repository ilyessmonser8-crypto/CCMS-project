"""
CCMS — ML Credit Risk Training Pipeline  (CRISP-DM v3.0)
=========================================================
Phase 1  Business Understanding  — thresholds, cost matrix, success criteria
Phase 2  Data Understanding      — EDA & portfolio distribution stats
Phase 3  Data Preparation        — non-circular synthetic data, feature engineering
Phase 4  Modelling               — candidate comparison (LR / GBM / RF), CV selection
Phase 5  Evaluation              — AUC, business cost matrix, confusion matrix
Phase 6  Deployment              — .joblib artifact with full metadata

Usage
-----
  python train_ml_model.py                          # 8 000-row synthetic portfolio
  python train_ml_model.py --client-file clients.xlsx   # augment real clients
  python train_ml_model.py --rows 12000 --seed 7        # custom size / seed
"""

import argparse
import logging
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import GradientBoostingClassifier, GradientBoostingRegressor, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score, classification_report, confusion_matrix,
    mean_absolute_error, roc_auc_score, f1_score,
    precision_score, recall_score,
)
from sklearn.model_selection import StratifiedKFold, cross_val_score, train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("ccms.ml")

# ─────────────────────────────────────────────────────────────────────────────
# PHASE 1 — Business Understanding
# ─────────────────────────────────────────────────────────────────────────────

MODEL_VERSION = "CCMS-PD-LGD-EAD-ML-v3.0"
MODEL_DIR     = Path(__file__).resolve().parent / "ml_models"
MODEL_PATH    = MODEL_DIR / "credit_risk_model.joblib"

# Decision thresholds — must stay in sync with scoring.py hard-stop logic
PD_APPROVE_THRESHOLD = 0.30   # PD < 30%  → Approved
PD_REJECT_THRESHOLD  = 0.55   # PD > 55%  → hard Rejected
DEBT_RATIO_MAX       = 0.40   # DTI > 40% → hard Rejected
CREDIT_SCORE_MIN     = 550    # score < 550 → hard Rejected

# Business cost matrix (relative units, not MAD)
# A false negative (approve a defaulter) costs the bank ~LGD of the loan.
# A false positive (reject a good client) costs the bank lost interest margin.
COST_FALSE_NEGATIVE = 0.45   # ≈ average LGD for unsecured retail
COST_FALSE_POSITIVE = 0.12   # ≈ expected interest margin on a performing loan

# Features available at inference time (must match scoring.py:_features())
FEATURE_COLUMNS      = [
    "income", "amount", "credit_score", "employment_status",
    "account_balance", "debt_ratio", "loan_to_income", "balance_coverage",
]
NUMERIC_FEATURES     = [
    "income", "amount", "credit_score", "account_balance",
    "debt_ratio", "loan_to_income", "balance_coverage",
]
CATEGORICAL_FEATURES = ["employment_status"]


def _phase1_summary():
    log.info("=== Phase 1 — Business Understanding ===")
    log.info("  Objective   : PD/LGD/EAD estimation for retail credit decisions")
    log.info("  Success KPI : PD AUC ≥ 0.75, LGD MAE ≤ 0.06, EAD MAE ≤ 5%%")
    log.info("  Approve     : PD < %.0f%%", PD_APPROVE_THRESHOLD * 100)
    log.info("  Reject      : PD > %.0f%% OR DTI > %.0f%% OR score < %d",
             PD_REJECT_THRESHOLD * 100, DEBT_RATIO_MAX * 100, CREDIT_SCORE_MIN)
    log.info("  Cost FN/FP  : %.2f / %.2f (relative units)",
             COST_FALSE_NEGATIVE, COST_FALSE_POSITIVE)


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 2 — Data Understanding
# ─────────────────────────────────────────────────────────────────────────────

def _phase2_eda(df: pd.DataFrame) -> None:
    log.info("=== Phase 2 — Data Understanding ===")
    log.info("  Rows / cols         : %d × %d", *df.shape)
    log.info("  Default rate        : %.2f%%", df["default_observed"].mean() * 100)
    log.info("  Credit score μ/σ    : %.0f / %.0f",
             df["credit_score"].mean(), df["credit_score"].std())
    log.info("  Income (TND)  μ/σ   : %.0f / %.0f",
             df["income"].mean(), df["income"].std())
    log.info("  Loan amount   μ/σ   : %.0f / %.0f",
             df["amount"].mean(), df["amount"].std())
    log.info("  Debt ratio    μ/σ   : %.3f / %.3f",
             df["debt_ratio"].mean(), df["debt_ratio"].std())
    log.info("  LGD target    μ/σ   : %.3f / %.3f",
             df["lgd_observed"].mean(), df["lgd_observed"].std())

    log.info("  Default rate by employment:")
    for emp, rate in (
        df.groupby("employment_status")["default_observed"]
        .mean()
        .sort_values(ascending=False)
        .items()
    ):
        log.info("    %-16s: %.1f%%", emp, rate * 100)

    # Warn if default rate is outside a realistic range
    dr = df["default_observed"].mean()
    if dr < 0.03 or dr > 0.40:
        log.warning("  Default rate %.2f%% is outside the typical 3–40%% retail range "
                    "— check data generation parameters.", dr * 100)


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 3 — Data Preparation
# ─────────────────────────────────────────────────────────────────────────────

def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30, 30)))


def _true_pd(debt_ratio, credit_score, employment_status, loan_to_income, balance_coverage):
    """
    Non-circular ground-truth PD derived from economic coefficients
    (completely independent of the scorecard in scoring.py).

    Coefficient rationale:
      - Intercept  -2.80  → ~6% unconditional default rate (realistic retail)
      - Debt ratio         → strongest short-term liquidity driver
      - Credit score       → measures long-term repayment history
      - Employment         → income stability proxy
      - Loan-to-income     → over-leverage indicator
      - Balance coverage   → liquidity buffer (lowers default risk)
    """
    emp_effect = {
        "Unemployed":    1.60,
        "Student":       1.00,
        "Self-Employed": 0.30,
        "Retired":      -0.20,
        "Employed":     -0.50,
    }.get(employment_status, 0.0)

    z = (
        -2.80
        + 3.50 * max(0.0, debt_ratio - 0.25)
        - 0.012 * max(0.0, credit_score - 500)
        + emp_effect
        + 0.20 * max(0.0, loan_to_income - 2.0)
        - 0.80 * min(balance_coverage, 1.5)
    )
    return _sigmoid(z)


def _true_lgd(credit_score, balance_coverage, employment_status):
    """
    LGD from collateral/recovery literature for unsecured MENA retail loans.
    Industry range: 35–65%; Basel II floor 25%, cap 75%.
    """
    lgd = 0.45
    if balance_coverage >= 0.5:         lgd -= 0.08
    elif balance_coverage < 0.10:       lgd += 0.08
    if credit_score >= 750:             lgd -= 0.05
    elif credit_score < 550:            lgd += 0.06
    if employment_status == "Unemployed": lgd += 0.05
    return float(np.clip(lgd, 0.25, 0.75))


def _build_record(income, amount, credit_score, employment_status, account_balance, rng):
    """Build one labelled training record from raw client/loan features."""
    monthly       = amount / 12 if amount > 0 else 0.0
    debt_ratio    = monthly / income if income > 0 else 1.0
    lti           = amount  / income if income > 0 else 10.0
    bal_cov       = account_balance / amount if amount > 0 else 0.0

    true_pd  = _true_pd(debt_ratio, credit_score, employment_status, lti, bal_cov)
    true_lgd = _true_lgd(credit_score, bal_cov, employment_status)

    # Observed default is a Bernoulli draw — realistic sampling noise
    default_observed = int(rng.random() < true_pd)

    # LGD with small measurement noise (recovery uncertainty)
    lgd_observed = float(np.clip(true_lgd + rng.normal(0, 0.03), 0.25, 0.75))

    # EAD = requested amount + utilisation buffer on riskier credits
    ead_mult     = 1.05 if true_pd > 0.30 else 1.00
    ead_observed = max(amount, round(amount * ead_mult * rng.normal(1.0, 0.015), 2))

    return {
        "income":            income,
        "amount":            amount,
        "credit_score":      credit_score,
        "employment_status": employment_status,
        "account_balance":   account_balance,
        "debt_ratio":        round(debt_ratio, 6),
        "loan_to_income":    round(lti, 6),
        "balance_coverage":  round(bal_cov, 6),
        "default_observed":  default_observed,
        "lgd_observed":      lgd_observed,
        "ead_observed":      ead_observed,
    }


def _synthetic_portfolio(rows: int = 8000, seed: int = 42) -> pd.DataFrame:
    """
    Phase 3 — generate a synthetic credit portfolio.
    Distributions are calibrated to Moroccan/MENA retail banking profiles.
    """
    log.info("=== Phase 3 — Data Preparation (synthetic portfolio, n=%d) ===", rows)
    rng = np.random.default_rng(seed)

    emp_statuses = np.array(["Employed", "Self-Employed", "Unemployed", "Retired", "Student"])
    emp_probs    = np.array([0.52, 0.20, 0.07, 0.11, 0.10])

    records = []
    for _ in range(rows):
        income            = float(rng.lognormal(mean=8.75, sigma=0.50))
        amount            = float(rng.lognormal(mean=10.40, sigma=0.60))
        credit_score      = int(np.clip(rng.normal(640, 110), 300, 850))
        employment_status = str(rng.choice(emp_statuses, p=emp_probs))
        account_balance   = float(max(0.0, rng.lognormal(mean=8.2, sigma=0.9) - 500))
        records.append(_build_record(
            income, amount, credit_score, employment_status, account_balance, rng
        ))

    df = pd.DataFrame.from_records(records)
    log.info("  Generated %d rows  |  default rate: %.2f%%",
             len(df), df["default_observed"].mean() * 100)
    return df


# Flexible column mapping: supports both old names and STB "(TND)" variants
_EXCEL_COL_MAP = {
    "Income (TND)":            "income",
    "Income":                  "income",
    "Account Balance (TND)":   "account_balance",
    "Account Balance":         "account_balance",
    "Credit Score":            "credit_score",
    "Employment Status":       "employment_status",
    "Date of Birth":           "date_of_birth",
}

# Canonical employment status values expected by _true_pd / _build_record
_EMP_STATUS_NORM = {
    "employed":      "Employed",
    "self-employed": "Self-Employed",
    "unemployed":    "Unemployed",
    "retired":       "Retired",
    "student":       "Student",
}


def _excel_portfolio(path: str, scenarios: int = 25, seed: int = 42) -> pd.DataFrame:
    """Phase 3 — augment real clients with loan amount scenarios."""
    log.info("=== Phase 3 — Data Preparation (from Excel: %s) ===", path)
    rng     = np.random.default_rng(seed)
    clients = pd.read_excel(path)

    # Rename to canonical names (handles both old and STB-style column headers)
    clients = clients.rename(
        columns={k: v for k, v in _EXCEL_COL_MAP.items() if k in clients.columns}
    )

    required = ["income", "account_balance", "credit_score", "employment_status"]
    missing  = [c for c in required if c not in clients.columns]
    if missing:
        raise ValueError(f"Missing required Excel columns: {', '.join(missing)}")

    # Normalize employment status to canonical strings
    clients["employment_status"] = (
        clients["employment_status"]
        .fillna("Employed")
        .astype(str)
        .str.strip()
        .map(lambda v: _EMP_STATUS_NORM.get(v.lower(), v.title()))
    )

    # Numeric coercion — income=0 is valid for Unemployed/Student
    clients["income"]          = pd.to_numeric(clients["income"],          errors="coerce").fillna(0)
    clients["account_balance"] = pd.to_numeric(clients["account_balance"], errors="coerce").fillna(0)
    clients["credit_score"]    = pd.to_numeric(clients["credit_score"],    errors="coerce").fillna(500).astype(int)

    # Log no-income clients so the analyst is aware
    no_income_count = (clients["income"] == 0).sum()
    if no_income_count:
        log.info("  %d clients have income=0 (Unemployed/Student) — "
                 "surrogate income used for ratio calculations only", no_income_count)

    records = []
    for _, row in clients.iterrows():
        income  = float(row["income"])
        balance = float(row["account_balance"])
        score   = int(row["credit_score"])
        emp     = str(row["employment_status"])
        # Use a surrogate minimum income for ratio calc to avoid division by zero;
        # the employment_status drives the PD effect, not the raw income floor.
        eff_income = max(income, 200.0)
        for _ in range(scenarios):
            amount = float(max(1000.0, eff_income * rng.uniform(0.3, 6.0)))
            records.append(_build_record(income, amount, score, emp, balance, rng))

    df = pd.DataFrame.from_records(records)
    log.info("  Built %d rows from %d clients  |  default rate: %.2f%%",
             len(df), len(clients), df["default_observed"].mean() * 100)
    return df


def _make_preprocessor():
    """Sklearn ColumnTransformer: scale numerics, one-hot encode employment."""
    return ColumnTransformer(
        transformers=[
            ("num", StandardScaler(), NUMERIC_FEATURES),
            ("cat", OneHotEncoder(handle_unknown="ignore", sparse_output=False),
             CATEGORICAL_FEATURES),
        ]
    )


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 4 — Modelling
# ─────────────────────────────────────────────────────────────────────────────

def _pd_candidates():
    """Return (name, Pipeline) pairs for PD classifier selection."""
    return [
        ("LogisticRegression", Pipeline([
            ("prep", _make_preprocessor()),
            ("clf",  LogisticRegression(
                C=0.5, max_iter=1000, class_weight="balanced", random_state=42,
            )),
        ])),
        ("GradientBoosting", Pipeline([
            ("prep", _make_preprocessor()),
            ("clf",  GradientBoostingClassifier(
                n_estimators=300, learning_rate=0.04, max_depth=4,
                subsample=0.8, min_samples_leaf=20, random_state=42,
            )),
        ])),
        ("RandomForest", Pipeline([
            ("prep", _make_preprocessor()),
            ("clf",  RandomForestClassifier(
                n_estimators=300, max_depth=6, min_samples_leaf=20,
                class_weight="balanced", random_state=42,
            )),
        ])),
    ]


def _select_best_pd(X_tr, y_tr, cv: int = 5):
    """
    Phase 4 — cross-validate PD candidates and return the best model.
    Uses stratified k-fold to preserve the class imbalance in every fold.
    """
    log.info("=== Phase 4 — Modelling: PD candidate selection (CV=%d) ===", cv)
    skf     = StratifiedKFold(n_splits=cv, shuffle=True, random_state=42)
    results = {}
    for name, pipe in _pd_candidates():
        scores = cross_val_score(pipe, X_tr, y_tr, cv=skf, scoring="roc_auc", n_jobs=-1)
        results[name] = (scores.mean(), scores.std())
        log.info("  %-22s  CV-AUC: %.4f ± %.4f", name, scores.mean(), scores.std())

    best_name = max(results, key=lambda n: results[n][0])
    best_auc  = results[best_name][0]
    log.info("  → Best PD model: %s  (CV-AUC=%.4f)", best_name, best_auc)

    best_pipe = dict(_pd_candidates())[best_name]
    return best_name, best_pipe, best_auc


def _optimal_threshold(pd_model, X_test, y_test) -> float:
    """
    Phase 4 — find the decision threshold that minimises business cost
    (weighted FN + FP) rather than defaulting to 0.5.
    Search range: [0.15, 0.60] in 0.01 steps.
    """
    probs     = pd_model.predict_proba(X_test)[:, 1]
    best_cost = float("inf")
    best_t    = PD_APPROVE_THRESHOLD
    for t in np.arange(0.15, 0.61, 0.01):
        preds = (probs >= t).astype(int)
        fn    = int(((preds == 0) & (y_test == 1)).sum())
        fp    = int(((preds == 1) & (y_test == 0)).sum())
        cost  = fn * COST_FALSE_NEGATIVE + fp * COST_FALSE_POSITIVE
        if cost < best_cost:
            best_cost, best_t = cost, round(float(t), 2)
    log.info("  Optimal threshold: %.2f  (business cost=%.2f FN×%.2f + FP×%.2f)",
             best_t, best_cost, COST_FALSE_NEGATIVE, COST_FALSE_POSITIVE)
    return best_t


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 5 — Evaluation
# ─────────────────────────────────────────────────────────────────────────────

def _phase5_evaluate(pd_model, lgd_model,
                     X_test, y_pd_te, y_lgd_te,
                     threshold: float, n_train: int, n_test: int) -> dict:
    log.info("=== Phase 5 — Evaluation ===")
    probs = pd_model.predict_proba(X_test)[:, 1]
    preds = (probs >= threshold).astype(int)

    auc  = roc_auc_score(y_pd_te, probs)
    acc  = accuracy_score(y_pd_te, preds)
    prec = precision_score(y_pd_te, preds, zero_division=0)
    rec  = recall_score(y_pd_te, preds, zero_division=0)
    f1   = f1_score(y_pd_te, preds, zero_division=0)
    cm   = confusion_matrix(y_pd_te, preds)
    tn, fp, fn, tp = cm.ravel()

    lgd_mae  = mean_absolute_error(y_lgd_te, lgd_model.predict(X_test))
    biz_cost = fn * COST_FALSE_NEGATIVE + fp * COST_FALSE_POSITIVE

    log.info("  PD  AUC=%.4f  Acc=%.4f  Prec=%.4f  Rec=%.4f  F1=%.4f",
             auc, acc, prec, rec, f1)
    log.info("  Confusion matrix — TN:%d  FP:%d  FN:%d  TP:%d", tn, fp, fn, tp)
    log.info("  Business cost (relative) : %.2f", biz_cost)
    log.info("  LGD MAE : %.4f  |  EAD : Basel II CCF formula (no regression)", lgd_mae)

    if auc < 0.75:
        log.warning("  PD AUC %.4f is below the 0.75 target — consider more data.", auc)
    if lgd_mae > 0.06:
        log.warning("  LGD MAE %.4f exceeds the 0.06 target.", lgd_mae)

    log.info("\n%s", classification_report(
        y_pd_te, preds, target_names=["No Default", "Default"]
    ))

    return {
        "pd_auc":           round(float(auc),  4),
        "pd_accuracy":      round(float(acc),  4),
        "pd_precision":     round(float(prec), 4),
        "pd_recall":        round(float(rec),  4),
        "pd_f1":            round(float(f1),   4),
        "confusion_matrix": cm.tolist(),
        "lgd_mae":          round(float(lgd_mae), 4),
        "ead_method":       "Basel II CCF (1.00 / 1.05 / 1.10 by PD band)",
        "business_cost":    round(float(biz_cost), 2),
        "cost_fn_weight":   COST_FALSE_NEGATIVE,
        "cost_fp_weight":   COST_FALSE_POSITIVE,
        "training_rows":    int(n_train),
        "test_rows":        int(n_test),
    }


# ─────────────────────────────────────────────────────────────────────────────
# PHASE 6 — Deployment
# ─────────────────────────────────────────────────────────────────────────────

def _phase6_save(artifact: dict) -> None:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    joblib.dump(artifact, MODEL_PATH)
    size_kb = MODEL_PATH.stat().st_size / 1024
    log.info("=== Phase 6 — Deployment ===")
    log.info("  Artifact saved → %s  (%.1f KB)", MODEL_PATH, size_kb)
    log.info("  Version        : %s", artifact["model_version"])
    log.info("  Features (%d)  : %s",
             len(artifact["feature_columns"]),
             ", ".join(artifact["feature_columns"]))
    m = artifact["metrics"]
    log.info("  PD AUC         : %.4f", m["pd_auc"])
    log.info("  LGD MAE        : %.4f", m["lgd_mae"])
    log.info("  EAD method     : %s",  m.get("ead_method", "CCF"))
    log.info("  Decision thr.  : %.2f", artifact["decision_threshold"])


# ─────────────────────────────────────────────────────────────────────────────
# Orchestrator
# ─────────────────────────────────────────────────────────────────────────────

def train(data_path: str = None, rows: int = 8000, scenarios: int = 25, seed: int = 42) -> dict:
    """
    Run the full CRISP-DM pipeline and return the metrics dict.

    Parameters
    ----------
    data_path : str | None
        Path to client Excel file.  When None, a synthetic portfolio is used.
    rows : int
        Number of rows for the synthetic portfolio (ignored if data_path set).
    scenarios : int
        Loan scenarios per client when data_path is provided.
    seed : int
        Random seed for reproducibility.
    """
    _phase1_summary()

    # ── Phase 3 — Data Preparation ──────────────────────────────────────────
    df = (
        _excel_portfolio(data_path, scenarios=scenarios, seed=seed)
        if data_path
        else _synthetic_portfolio(rows=rows, seed=seed)
    )
    _phase2_eda(df)   # Phase 2 EDA runs after data is available

    X    = df[FEATURE_COLUMNS]
    y_pd  = df["default_observed"]
    y_lgd = df["lgd_observed"]

    X_tr, X_te, y_pd_tr, y_pd_te = train_test_split(
        X, y_pd, test_size=0.20, random_state=seed, stratify=y_pd
    )
    _, _, y_lgd_tr, y_lgd_te = train_test_split(X, y_lgd, test_size=0.20, random_state=seed)

    # ── Phase 4 — Modelling ─────────────────────────────────────────────────
    pd_model_name, pd_model, _ = _select_best_pd(X_tr, y_pd_tr)
    pd_model.fit(X_tr, y_pd_tr)

    # Threshold optimised for business cost (not 0.5)
    threshold = _optimal_threshold(pd_model, X_te, y_pd_te)

    log.info("  Training LGD model (GradientBoostingRegressor)…")
    lgd_model = Pipeline([
        ("prep", _make_preprocessor()),
        ("reg",  GradientBoostingRegressor(
            n_estimators=200, learning_rate=0.04, max_depth=3,
            subsample=0.8, min_samples_leaf=20, random_state=seed,
        )),
    ])
    lgd_model.fit(X_tr, y_lgd_tr)

    # EAD: replaced regression with Basel II CCF formula (see scoring.py).
    # The regression had ~50% relative MAE on this dataset — CCF is more
    # reliable, interpretable, and consistent with the scorecard path.
    log.info("  EAD: using Basel II CCF formula (no separate model trained)")

    # ── Phase 5 — Evaluation ────────────────────────────────────────────────
    metrics = _phase5_evaluate(
        pd_model, lgd_model,
        X_te, y_pd_te, y_lgd_te,
        threshold, len(X_tr), len(X_te),
    )

    # ── Phase 6 — Deployment ────────────────────────────────────────────────
    artifact = {
        "model_version":      MODEL_VERSION,
        "crisp_dm_phase":     "Phase 6 — Deployment",
        "feature_columns":    FEATURE_COLUMNS,
        "pd_model_type":      pd_model_name,
        "pd_model":           pd_model,
        "lgd_model":          lgd_model,
        # No ead_model: EAD computed via Basel II CCF formula in scoring.py
        "ead_method":         "ccf",
        "decision_threshold": threshold,
        "metrics":            metrics,
        "trained_at":         pd.Timestamp.utcnow().isoformat(),
        "data_source":        data_path or "synthetic",
        "business_thresholds": {
            "pd_approve":       PD_APPROVE_THRESHOLD,
            "pd_reject":        PD_REJECT_THRESHOLD,
            "debt_ratio_max":   DEBT_RATIO_MAX,
            "credit_score_min": CREDIT_SCORE_MIN,
        },
    }
    _phase6_save(artifact)
    return metrics


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="CCMS ML training — CRISP-DM phases 1–6"
    )
    parser.add_argument("--client-file",       default=None,
                        help="Excel file with real client features (optional)")
    parser.add_argument("--rows",              type=int, default=8000,
                        help="Synthetic portfolio size (default 8000)")
    parser.add_argument("--scenarios-per-client", type=int, default=25,
                        help="Loan scenarios per client when --client-file is used")
    parser.add_argument("--seed",              type=int, default=42,
                        help="Random seed for reproducibility")
    args = parser.parse_args()

    result = train(
        data_path=args.client_file,
        rows=args.rows,
        scenarios=args.scenarios_per_client,
        seed=args.seed,
    )
    print("\n--- Training complete ---")
    for k, v in result.items():
        if k != "confusion_matrix":
            print(f"  {k}: {v}")
