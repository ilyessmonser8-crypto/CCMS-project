"""
================================================================================
  CCMS — Credit Risk ML Pipeline                              CRISP-DM v1.0
  Credit & Client Management System
  Banque ATJ — Pôle Risque & Analytique
================================================================================

Description
-----------
  Implements a three-component credit risk scoring engine following the
  CRISP-DM methodology (Cross-Industry Standard Process for Data Mining).

  Components trained:
    1.  PD  — Probability of Default      (binary classifier, outputs ∈ [0, 1])
    2.  LGD — Loss Given Default           (regression,        outputs ∈ [0.25, 0.75])
    3.  EAD — Exposure at Default          (Basel II CCF rule, no separate model)

  Core credit risk identity (Basel III / IFRS 9):
        EL  =  PD  ×  LGD  ×  EAD
  where EL is Expected Loss (provisioned amount per credit facility).

  IFRS 9 staging (ECL horizon):
    Stage 1  →  PD < 5%   (12-month ECL)
    Stage 2  →  5% ≤ PD < 30%  (lifetime ECL)
    Stage 3  →  PD ≥ 30%  (lifetime ECL, credit-impaired / NPL)

Decision rules applied at scoring time:
    Approved  →  PD < 30%   AND  DTI ≤ 40%   AND  credit_score ≥ 550
    Pending   →  30% ≤ PD ≤ 55%
    Rejected  →  PD > 55%   OR   DTI > 40%    OR   credit_score < 550

Usage
-----
  # Train on 8 000-row synthetic portfolio (development / baseline)
  python CCMS_ML_Pipeline.py

  # Train using real client data exported from CCMS (augments with loan scenarios)
  python CCMS_ML_Pipeline.py --client-file clients.xlsx

  # Custom portfolio size and random seed
  python CCMS_ML_Pipeline.py --rows 12000 --seed 7

Output
------
  ml_models/credit_risk_model.joblib   — serialised artifact (models + metadata)

Dependencies
------------
  pip install scikit-learn>=1.3 pandas numpy joblib openpyxl
================================================================================
"""

import argparse
import logging
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import GradientBoostingClassifier, GradientBoostingRegressor, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score, classification_report, confusion_matrix,
    f1_score, mean_absolute_error, precision_score, recall_score, roc_auc_score,
)
from sklearn.model_selection import StratifiedKFold, cross_val_score, train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

# ── Logging ───────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("ccms.ml")

# ── Paths ─────────────────────────────────────────────────────────────────────

MODEL_DIR  = Path(__file__).resolve().parent / "backend" / "ml_models"
MODEL_PATH = MODEL_DIR / "credit_risk_model.joblib"

# ─────────────────────────────────────────────────────────────────────────────
#  PHASE 1 — Business Understanding
# ─────────────────────────────────────────────────────────────────────────────

MODEL_VERSION = "CCMS-PD-LGD-EAD-ML-v3.0"

# Decision thresholds — must stay in sync with the scoring engine
PD_APPROVE_THRESHOLD = 0.30   # PD < 30 %  → Approved
PD_REJECT_THRESHOLD  = 0.55   # PD > 55 %  → hard Rejected
DEBT_RATIO_MAX       = 0.40   # DTI > 40 % → hard Rejected (regulatory cap)
CREDIT_SCORE_MIN     = 550    # score < 550 → hard Rejected (minimum creditworthiness)

# Business cost matrix — used to find the optimal decision threshold
#   FN: approve a defaulter   → cost ≈ average LGD on unsecured retail (~45 %)
#   FP: reject a good client  → cost ≈ foregone net interest margin (~12 %)
COST_FALSE_NEGATIVE = 0.45
COST_FALSE_POSITIVE = 0.12

# Features available at loan-application time (inference-safe — no circular refs)
NUMERIC_FEATURES     = [
    "income",          # monthly net income (TND)
    "amount",          # requested loan amount (TND)
    "credit_score",    # FICO-aligned score 300–850
    "account_balance", # current account balance (TND)
    "debt_ratio",      # monthly_installment / monthly_income
    "loan_to_income",  # loan_amount / annual_income
    "balance_coverage",# account_balance / loan_amount  (liquidity buffer)
]
CATEGORICAL_FEATURES = ["employment_status"]
FEATURE_COLUMNS      = NUMERIC_FEATURES + CATEGORICAL_FEATURES

SUCCESS_CRITERIA = {
    "pd_auc_min":  0.75,   # minimum acceptable ROC-AUC for PD model
    "lgd_mae_max": 0.06,   # maximum acceptable MAE for LGD model
}


def _phase1_summary() -> None:
    log.info("=" * 70)
    log.info("  PHASE 1 — Business Understanding")
    log.info("=" * 70)
    log.info("  Objective     : PD / LGD / EAD estimation for retail credit")
    log.info("  Success KPIs  : PD AUC ≥ %.2f  |  LGD MAE ≤ %.2f",
             SUCCESS_CRITERIA["pd_auc_min"], SUCCESS_CRITERIA["lgd_mae_max"])
    log.info("  Approve gate  : PD < %.0f %%  AND  DTI ≤ %.0f %%  AND score ≥ %d",
             PD_APPROVE_THRESHOLD * 100, DEBT_RATIO_MAX * 100, CREDIT_SCORE_MIN)
    log.info("  Reject gate   : PD > %.0f %%  OR   DTI > %.0f %%  OR  score < %d",
             PD_REJECT_THRESHOLD * 100, DEBT_RATIO_MAX * 100, CREDIT_SCORE_MIN)
    log.info("  Cost matrix   : FN=%.2f  |  FP=%.2f  (relative units)",
             COST_FALSE_NEGATIVE, COST_FALSE_POSITIVE)


# ─────────────────────────────────────────────────────────────────────────────
#  PHASE 2 — Data Understanding (Exploratory Data Analysis)
# ─────────────────────────────────────────────────────────────────────────────

def _phase2_eda(df: pd.DataFrame) -> None:
    log.info("=" * 70)
    log.info("  PHASE 2 — Data Understanding (EDA)")
    log.info("=" * 70)
    log.info("  Dataset shape         : %d rows × %d columns", *df.shape)
    log.info("  Default rate          : %.2f %%", df["default_observed"].mean() * 100)
    log.info("  Credit score  μ / σ   : %.0f / %.0f",
             df["credit_score"].mean(), df["credit_score"].std())
    log.info("  Income (TND)  μ / σ   : %.0f / %.0f",
             df["income"].mean(), df["income"].std())
    log.info("  Loan amount   μ / σ   : %.0f / %.0f",
             df["amount"].mean(), df["amount"].std())
    log.info("  Debt ratio    μ / σ   : %.3f / %.3f",
             df["debt_ratio"].mean(), df["debt_ratio"].std())
    log.info("  LGD target    μ / σ   : %.3f / %.3f",
             df["lgd_observed"].mean(), df["lgd_observed"].std())

    log.info("  Default rate by employment status:")
    for emp, rate in (
        df.groupby("employment_status")["default_observed"]
        .mean()
        .sort_values(ascending=False)
        .items()
    ):
        bar = "█" * int(rate * 30)
        log.info("    %-16s  %s  %.1f %%", emp, bar, rate * 100)

    dr = df["default_observed"].mean()
    if not (0.03 <= dr <= 0.40):
        log.warning(
            "  Default rate %.2f %% is outside the typical retail range [3%%–40%%].",
            dr * 100,
        )


# ─────────────────────────────────────────────────────────────────────────────
#  PHASE 3 — Data Preparation
# ─────────────────────────────────────────────────────────────────────────────

# ── Ground-truth PD model (economic coefficients, NOT the scorecard) ──────────

def _sigmoid(x: float) -> float:
    """Numerically stable sigmoid function: σ(x) = 1 / (1 + e⁻ˣ)"""
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30, 30)))


def _true_pd(
    debt_ratio: float,
    credit_score: float,
    employment_status: str,
    loan_to_income: float,
    balance_coverage: float,
) -> float:
    """
    Ground-truth PD via a logistic function with economic coefficients.

    Formula:
        z = β₀ + β₁·max(DTI − 0.25, 0)  ← liquidity stress above 25 % DTI
              + β₂·max(score − 500, 0)    ← credit history (negative effect)
              + β₃·emp_effect              ← income stability categorical
              + β₄·max(LTI − 2.0, 0)      ← over-leverage
              + β₅·min(balance_cov, 1.5)  ← liquidity buffer (risk mitigant)
        PD  = σ(z)

    Coefficient calibration:
        Intercept    β₀ = -2.80  → ~6 % unconditional default rate (retail MENA)
        DTI stress   β₁ = +3.50  → strongest short-term default driver
        Credit score β₂ = -0.012 → 10-point improvement → ~11 % PD reduction
        Employment   β₃ = [-0.50, ..., +1.60]
        LTI          β₄ = +0.20  → moderate over-leverage penalty
        Balance cov. β₅ = -0.80  → liquid buffer significantly lowers PD
    """
    employment_effect = {
        "Unemployed":    1.60,
        "Student":       1.00,
        "Self-Employed": 0.30,
        "Retired":      -0.20,
        "Employed":     -0.50,
    }.get(employment_status, 0.0)

    z = (
        -2.80
        + 3.50 * max(0.0, debt_ratio   - 0.25)
        - 0.012 * max(0.0, credit_score - 500)
        + employment_effect
        + 0.20 * max(0.0, loan_to_income - 2.0)
        - 0.80 * min(balance_coverage, 1.5)
    )
    return _sigmoid(z)


def _true_lgd(
    credit_score: float,
    balance_coverage: float,
    employment_status: str,
) -> float:
    """
    LGD derived from unsecured MENA retail loan recovery literature.

    Base rate: 45 % (industry midpoint for unsecured retail)
    Adjustments:
        +/- based on collateral proxy (balance_coverage) and creditworthiness.
    Basel II constraints: floor 25 %, cap 75 %.
    """
    lgd = 0.45
    if balance_coverage >= 0.5:         lgd -= 0.08   # liquid buffer → easier recovery
    elif balance_coverage < 0.10:       lgd += 0.08   # no buffer → harder to recover
    if credit_score >= 750:             lgd -= 0.05   # prime borrowers cooperate more
    elif credit_score < 550:            lgd += 0.06   # distressed borrowers resist
    if employment_status == "Unemployed": lgd += 0.05 # no income → weaker recovery
    return float(np.clip(lgd, 0.25, 0.75))


def _build_record(
    income: float,
    amount: float,
    credit_score: int,
    employment_status: str,
    account_balance: float,
    rng: np.random.Generator,
) -> dict:
    """Build one labelled training record from raw client/loan features."""
    monthly       = amount / 12 if amount > 0 else 0.0
    debt_ratio    = monthly / income if income > 0 else 1.0
    lti           = amount  / income if income > 0 else 10.0
    bal_cov       = account_balance / amount if amount > 0 else 0.0

    true_pd  = _true_pd(debt_ratio, credit_score, employment_status, lti, bal_cov)
    true_lgd = _true_lgd(credit_score, bal_cov, employment_status)

    # Observed default: Bernoulli draw (realistic sampling noise)
    default_observed = int(rng.random() < true_pd)

    # LGD with measurement noise (recovery estimation uncertainty ±3 %)
    lgd_observed = float(np.clip(true_lgd + rng.normal(0, 0.03), 0.25, 0.75))

    # EAD: Basel II CCF — high-PD credits draw down more of the committed facility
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
    Generate a synthetic credit portfolio calibrated to Tunisian/MENA retail
    banking distributions (used when no real client file is supplied).

    Distributions:
        Income      ~ LogNormal(μ=8.75, σ=0.50)    → median ~6 300 TND/month
        Loan amount ~ LogNormal(μ=10.40, σ=0.60)   → median ~32 900 TND
        Credit score~ Normal(640, 110) clipped [300, 850]
        Employment  ~ [Employed 52%, Self-Empl. 20%, Retired 11%,
                        Student 10%, Unemployed 7%]
    """
    log.info("  Generating synthetic portfolio — %d rows, seed=%d", rows, seed)
    rng = np.random.default_rng(seed)

    emp_statuses = np.array(["Employed", "Self-Employed", "Unemployed", "Retired", "Student"])
    emp_probs    = np.array([0.52, 0.20, 0.07, 0.11, 0.10])

    records = [
        _build_record(
            income            = float(rng.lognormal(mean=8.75, sigma=0.50)),
            amount            = float(rng.lognormal(mean=10.40, sigma=0.60)),
            credit_score      = int(np.clip(rng.normal(640, 110), 300, 850)),
            employment_status = str(rng.choice(emp_statuses, p=emp_probs)),
            account_balance   = float(max(0.0, rng.lognormal(mean=8.2, sigma=0.9) - 500)),
            rng=rng,
        )
        for _ in range(rows)
    ]
    df = pd.DataFrame.from_records(records)
    log.info("  Synthetic portfolio ready — %d rows | default rate: %.2f %%",
             len(df), df["default_observed"].mean() * 100)
    return df


_EXCEL_COL_MAP = {
    "Income (TND)":          "income",
    "Income":                "income",
    "Account Balance (TND)": "account_balance",
    "Account Balance":       "account_balance",
    "Credit Score":          "credit_score",
    "Employment Status":     "employment_status",
}

_EMP_STATUS_NORM = {
    "employed":      "Employed",
    "self-employed": "Self-Employed",
    "unemployed":    "Unemployed",
    "retired":       "Retired",
    "student":       "Student",
}


def _client_portfolio(path: str, scenarios: int = 25, seed: int = 42) -> pd.DataFrame:
    """
    Build a training set from real CCMS client data.
    Each client generates `scenarios` random loan-amount samples, producing
    a rich feature space while preserving real client risk profiles.
    """
    log.info("  Loading real client data from: %s", path)
    rng     = np.random.default_rng(seed)
    clients = pd.read_excel(path)
    clients = clients.rename(
        columns={k: v for k, v in _EXCEL_COL_MAP.items() if k in clients.columns}
    )

    required = ["income", "account_balance", "credit_score", "employment_status"]
    missing  = [c for c in required if c not in clients.columns]
    if missing:
        raise ValueError(f"Missing required columns in Excel file: {', '.join(missing)}")

    clients["employment_status"] = (
        clients["employment_status"]
        .fillna("Employed")
        .astype(str)
        .str.strip()
        .map(lambda v: _EMP_STATUS_NORM.get(v.lower(), v.title()))
    )
    clients["income"]          = pd.to_numeric(clients["income"],          errors="coerce").fillna(0)
    clients["account_balance"] = pd.to_numeric(clients["account_balance"], errors="coerce").fillna(0)
    clients["credit_score"]    = pd.to_numeric(clients["credit_score"],    errors="coerce").fillna(500).astype(int)

    no_income = (clients["income"] == 0).sum()
    if no_income:
        log.info("  Note: %d clients with income=0 (Unemployed/Student) — "
                 "surrogate income used for ratio calculations only", no_income)

    records = []
    for _, row in clients.iterrows():
        eff_income = max(float(row["income"]), 200.0)   # surrogate floor for ratio calc
        for _ in range(scenarios):
            records.append(_build_record(
                income            = float(row["income"]),
                amount            = float(max(1000.0, eff_income * rng.uniform(0.3, 6.0))),
                credit_score      = int(row["credit_score"]),
                employment_status = str(row["employment_status"]),
                account_balance   = float(row["account_balance"]),
                rng=rng,
            ))

    df = pd.DataFrame.from_records(records)
    log.info("  Client portfolio ready — %d rows from %d clients | default rate: %.2f %%",
             len(df), len(clients), df["default_observed"].mean() * 100)
    return df


def _make_preprocessor() -> ColumnTransformer:
    """
    sklearn ColumnTransformer:
        Numeric  → StandardScaler   (z-score normalisation)
        Categoric→ OneHotEncoder    (dummy variables, unknown categories dropped)
    """
    return ColumnTransformer([
        ("numeric",      StandardScaler(),
         NUMERIC_FEATURES),
        ("categorical",  OneHotEncoder(handle_unknown="ignore", sparse_output=False),
         CATEGORICAL_FEATURES),
    ])


# ─────────────────────────────────────────────────────────────────────────────
#  PHASE 4 — Modelling
# ─────────────────────────────────────────────────────────────────────────────

def _pd_candidate_models() -> list[tuple[str, Pipeline]]:
    """
    Three PD classifier candidates:
        1. Logistic Regression  — interpretable baseline, suited for IRB audit trails
        2. Gradient Boosting    — typically best AUC on tabular credit data
        3. Random Forest        — robust alternative, handles feature interactions
    All wrapped in sklearn Pipelines (preprocessing + estimator).
    """
    return [
        ("Logistic Regression", Pipeline([
            ("preprocessor", _make_preprocessor()),
            ("classifier",   LogisticRegression(
                C=0.5, max_iter=1000, class_weight="balanced", random_state=42,
            )),
        ])),
        ("Gradient Boosting", Pipeline([
            ("preprocessor", _make_preprocessor()),
            ("classifier",   GradientBoostingClassifier(
                n_estimators=300, learning_rate=0.04, max_depth=4,
                subsample=0.8, min_samples_leaf=20, random_state=42,
            )),
        ])),
        ("Random Forest", Pipeline([
            ("preprocessor", _make_preprocessor()),
            ("classifier",   RandomForestClassifier(
                n_estimators=300, max_depth=6, min_samples_leaf=20,
                class_weight="balanced", random_state=42,
            )),
        ])),
    ]


def _select_best_pd_model(
    X_train: pd.DataFrame,
    y_train: pd.Series,
    cv: int = 5,
) -> tuple[str, Pipeline, float]:
    """
    Phase 4 — Cross-validate all PD candidates and return the winner.

    Uses Stratified K-Fold to preserve the class imbalance (default rate)
    in every fold, preventing optimistically biased AUC estimates.
    Scoring metric: ROC-AUC (threshold-independent, robust to class imbalance).
    """
    log.info("  Comparing PD candidates with %d-fold stratified cross-validation …", cv)
    skf     = StratifiedKFold(n_splits=cv, shuffle=True, random_state=42)
    results = {}

    for name, pipeline in _pd_candidate_models():
        scores = cross_val_score(
            pipeline, X_train, y_train, cv=skf, scoring="roc_auc", n_jobs=-1
        )
        results[name] = (scores.mean(), scores.std())
        log.info("    %-22s  CV-AUC: %.4f ± %.4f", name, scores.mean(), scores.std())

    best_name  = max(results, key=lambda n: results[n][0])
    best_auc   = results[best_name][0]
    log.info("  → Selected: %s  (CV-AUC = %.4f)", best_name, best_auc)

    best_pipeline = dict(_pd_candidate_models())[best_name]
    return best_name, best_pipeline, best_auc


def _find_optimal_threshold(
    pd_model: Pipeline,
    X_test: pd.DataFrame,
    y_test: pd.Series,
) -> float:
    """
    Phase 4 — Find the decision threshold that minimises the business cost:

        Cost(t) = FN(t) × C_FN  +  FP(t) × C_FP

    where:
        C_FN = cost of approving a defaulter   (≈ LGD of the loan)
        C_FP = cost of rejecting a good client (≈ lost interest margin)

    Search range: t ∈ [0.15, 0.60] in 0.01 steps.
    """
    probs     = pd_model.predict_proba(X_test)[:, 1]
    best_cost = float("inf")
    best_t    = PD_APPROVE_THRESHOLD

    for t in np.arange(0.15, 0.61, 0.01):
        preds     = (probs >= t).astype(int)
        fn_count  = int(((preds == 0) & (y_test == 1)).sum())
        fp_count  = int(((preds == 1) & (y_test == 0)).sum())
        cost      = fn_count * COST_FALSE_NEGATIVE + fp_count * COST_FALSE_POSITIVE
        if cost < best_cost:
            best_cost, best_t = cost, round(float(t), 2)

    log.info(
        "  Optimal decision threshold: %.2f  |  Business cost: %.2f "
        "(FN×%.2f + FP×%.2f)",
        best_t, best_cost, COST_FALSE_NEGATIVE, COST_FALSE_POSITIVE,
    )
    return best_t


# ─────────────────────────────────────────────────────────────────────────────
#  PHASE 5 — Evaluation
# ─────────────────────────────────────────────────────────────────────────────

def _phase5_evaluate(
    pd_model:   Pipeline,
    lgd_model:  Pipeline,
    X_test:     pd.DataFrame,
    y_pd_test:  pd.Series,
    y_lgd_test: pd.Series,
    threshold:  float,
    n_train:    int,
    n_test:     int,
) -> dict:
    """
    Phase 5 — Compute all performance metrics and compare against success KPIs.

    PD metrics  : ROC-AUC, Accuracy, Precision, Recall, F1, Confusion Matrix
    LGD metrics : MAE (Mean Absolute Error)
    EAD         : Basel II CCF — no regression, validated against theory
    Business    : weighted cost-matrix score
    """
    log.info("=" * 70)
    log.info("  PHASE 5 — Evaluation")
    log.info("=" * 70)

    probs = pd_model.predict_proba(X_test)[:, 1]
    preds = (probs >= threshold).astype(int)

    auc       = roc_auc_score(y_pd_test, probs)
    acc       = accuracy_score(y_pd_test, preds)
    precision = precision_score(y_pd_test, preds, zero_division=0)
    recall    = recall_score(y_pd_test, preds, zero_division=0)
    f1        = f1_score(y_pd_test, preds, zero_division=0)
    cm        = confusion_matrix(y_pd_test, preds)
    tn, fp, fn, tp = cm.ravel()
    lgd_mae   = mean_absolute_error(y_lgd_test, lgd_model.predict(X_test))
    biz_cost  = fn * COST_FALSE_NEGATIVE + fp * COST_FALSE_POSITIVE

    log.info("  PD model results:")
    log.info("    ROC-AUC      : %.4f  (target ≥ %.2f)  %s",
             auc, SUCCESS_CRITERIA["pd_auc_min"],
             "✓ PASS" if auc >= SUCCESS_CRITERIA["pd_auc_min"] else "✗ FAIL")
    log.info("    Accuracy     : %.4f", acc)
    log.info("    Precision    : %.4f", precision)
    log.info("    Recall       : %.4f", recall)
    log.info("    F1 Score     : %.4f", f1)
    log.info("    Threshold    : %.2f", threshold)
    log.info("    Confusion Matrix  →  TN:%d  FP:%d  FN:%d  TP:%d", tn, fp, fn, tp)
    log.info("    Business cost     →  %.2f", biz_cost)

    log.info("  LGD model results:")
    log.info("    MAE          : %.4f  (target ≤ %.2f)  %s",
             lgd_mae, SUCCESS_CRITERIA["lgd_mae_max"],
             "✓ PASS" if lgd_mae <= SUCCESS_CRITERIA["lgd_mae_max"] else "✗ FAIL")

    log.info("  EAD method     : Basel II CCF (1.00 normal / 1.05 stressed)")

    log.info("  Training set   : %d rows  |  Test set: %d rows  (80/20 split)", n_train, n_test)

    log.info("\n  Classification report:\n%s",
             classification_report(y_pd_test, preds, target_names=["No Default", "Default"]))

    if auc < SUCCESS_CRITERIA["pd_auc_min"]:
        log.warning("  PD AUC %.4f is below the minimum target of %.2f.",
                    auc, SUCCESS_CRITERIA["pd_auc_min"])
    if lgd_mae > SUCCESS_CRITERIA["lgd_mae_max"]:
        log.warning("  LGD MAE %.4f exceeds the maximum target of %.2f.",
                    lgd_mae, SUCCESS_CRITERIA["lgd_mae_max"])

    return {
        "pd_auc":           round(float(auc), 4),
        "pd_accuracy":      round(float(acc), 4),
        "pd_precision":     round(float(precision), 4),
        "pd_recall":        round(float(recall), 4),
        "pd_f1":            round(float(f1), 4),
        "pd_threshold":     threshold,
        "confusion_matrix": cm.tolist(),
        "lgd_mae":          round(float(lgd_mae), 4),
        "ead_method":       "Basel II CCF (1.00 / 1.05 by PD band)",
        "business_cost":    round(float(biz_cost), 2),
        "cost_fn_weight":   COST_FALSE_NEGATIVE,
        "cost_fp_weight":   COST_FALSE_POSITIVE,
        "training_rows":    n_train,
        "test_rows":        n_test,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  PHASE 6 — Deployment
# ─────────────────────────────────────────────────────────────────────────────

def _phase6_save(artifact: dict) -> None:
    """
    Phase 6 — Serialise the complete model artifact to disk.

    The artifact is a Python dict containing:
        pd_model            → fitted sklearn Pipeline (preprocessing + classifier)
        lgd_model           → fitted sklearn Pipeline (preprocessing + regressor)
        feature_columns     → ordered list of input feature names
        decision_threshold  → business-optimal PD threshold
        metrics             → full evaluation report (AUC, MAE, cost, etc.)
        trained_at          → UTC timestamp of this training run
        model_version       → version string for traceability
        business_thresholds → hard-stop rules applied at inference time
    """
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    joblib.dump(artifact, MODEL_PATH)

    size_kb = MODEL_PATH.stat().st_size / 1024
    log.info("=" * 70)
    log.info("  PHASE 6 — Deployment")
    log.info("=" * 70)
    log.info("  Artifact saved  → %s  (%.1f KB)", MODEL_PATH, size_kb)
    log.info("  Model version   : %s", artifact["model_version"])
    log.info("  Trained at      : %s", artifact["trained_at"])
    log.info("  PD model type   : %s", artifact["pd_model_type"])
    log.info("  Features (%d)   : %s",
             len(artifact["feature_columns"]),
             ", ".join(artifact["feature_columns"]))
    m = artifact["metrics"]
    log.info("  PD  AUC         : %.4f", m["pd_auc"])
    log.info("  LGD MAE         : %.4f", m["lgd_mae"])
    log.info("  Decision thr.   : %.2f", artifact["decision_threshold"])
    log.info("  EAD method      : %s",  m["ead_method"])


# ─────────────────────────────────────────────────────────────────────────────
#  Orchestrator
# ─────────────────────────────────────────────────────────────────────────────

def train(
    data_path: str | None = None,
    rows:      int        = 8000,
    scenarios: int        = 25,
    seed:      int        = 42,
) -> dict:
    """
    Execute all six CRISP-DM phases and return the evaluation metrics.

    Parameters
    ----------
    data_path : str | None
        Path to CCMS client Excel export.  When None, a calibrated synthetic
        portfolio is generated instead.
    rows : int
        Synthetic portfolio size (ignored when data_path is provided).
    scenarios : int
        Loan-amount scenarios generated per real client (data_path mode).
    seed : int
        Global random seed for full reproducibility.

    Returns
    -------
    dict
        Evaluation metrics dictionary (AUC, MAE, confusion matrix, etc.).
    """
    log.info("=" * 70)
    log.info("  CCMS Credit Risk ML Pipeline  (%s)", MODEL_VERSION)
    log.info("  Started at %s", datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC"))
    log.info("=" * 70)

    # Phase 1
    _phase1_summary()

    # Phase 3 — Data Preparation
    log.info("=" * 70)
    log.info("  PHASE 3 — Data Preparation")
    log.info("=" * 70)
    df = (
        _client_portfolio(data_path, scenarios=scenarios, seed=seed)
        if data_path
        else _synthetic_portfolio(rows=rows, seed=seed)
    )

    # Phase 2 — EDA (runs after data is available)
    _phase2_eda(df)

    X     = df[FEATURE_COLUMNS]
    y_pd  = df["default_observed"]
    y_lgd = df["lgd_observed"]

    X_train, X_test, y_pd_tr, y_pd_te = train_test_split(
        X, y_pd, test_size=0.20, random_state=seed, stratify=y_pd
    )
    _, _, y_lgd_tr, y_lgd_te = train_test_split(X, y_lgd, test_size=0.20, random_state=seed)
    log.info("  Train / Test split: %d / %d rows (80/20)", len(X_train), len(X_test))

    # Phase 4 — Modelling
    log.info("=" * 70)
    log.info("  PHASE 4 — Modelling")
    log.info("=" * 70)

    pd_model_name, pd_model, _ = _select_best_pd_model(X_train, y_pd_tr)
    log.info("  Fitting selected PD model on full training set …")
    pd_model.fit(X_train, y_pd_tr)

    threshold = _find_optimal_threshold(pd_model, X_test, y_pd_te)

    log.info("  Training LGD model (Gradient Boosting Regressor) …")
    lgd_model = Pipeline([
        ("preprocessor", _make_preprocessor()),
        ("regressor",    GradientBoostingRegressor(
            n_estimators=200, learning_rate=0.04, max_depth=3,
            subsample=0.8, min_samples_leaf=20, random_state=seed,
        )),
    ])
    lgd_model.fit(X_train, y_lgd_tr)
    log.info("  EAD: using Basel II CCF formula — no separate regression trained")

    # Phase 5 — Evaluation
    metrics = _phase5_evaluate(
        pd_model, lgd_model,
        X_test, y_pd_te, y_lgd_te,
        threshold, len(X_train), len(X_test),
    )

    # Phase 6 — Deployment
    artifact = {
        "model_version":      MODEL_VERSION,
        "pd_model_type":      pd_model_name,
        "pd_model":           pd_model,
        "lgd_model":          lgd_model,
        "ead_method":         "Basel II CCF (1.00 / 1.05 / 1.10 by PD band)",
        "feature_columns":    FEATURE_COLUMNS,
        "decision_threshold": threshold,
        "metrics":            metrics,
        "trained_at":         datetime.utcnow().isoformat(),
        "data_source":        data_path if data_path else "synthetic (8 000-row calibrated portfolio)",
        "n_samples":          len(df),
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
#  CLI entry point
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="CCMS Credit Risk ML Pipeline — CRISP-DM phases 1–6",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--client-file",
        default=None,
        metavar="PATH",
        help="Excel export of CCMS clients (optional; uses synthetic data if omitted)",
    )
    parser.add_argument(
        "--rows",
        type=int,
        default=8000,
        help="Number of rows for the synthetic portfolio",
    )
    parser.add_argument(
        "--scenarios-per-client",
        type=int,
        default=25,
        help="Loan-amount scenarios generated per real client (--client-file mode)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Random seed for reproducibility",
    )
    args = parser.parse_args()

    results = train(
        data_path=args.client_file,
        rows=args.rows,
        scenarios=args.scenarios_per_client,
        seed=args.seed,
    )

    print("\n" + "=" * 70)
    print("  Training complete — Summary")
    print("=" * 70)
    for key, value in results.items():
        if key != "confusion_matrix":
            print(f"  {key:<25}: {value}")
    cm = results.get("confusion_matrix", [])
    if cm:
        print(f"\n  Confusion Matrix:")
        print(f"    {'':10}  Pred: No-Default   Pred: Default")
        print(f"    True: No-Default    TN={cm[0][0]:<10}  FP={cm[0][1]}")
        print(f"    True: Default       FN={cm[1][0]:<10}  TP={cm[1][1]}")
