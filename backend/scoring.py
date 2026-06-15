import logging
from pathlib import Path

import joblib
import pandas as pd

log = logging.getLogger("ccms.scoring")

MODEL_VERSION = "CCMS-PD-LGD-EAD-scorecard-v1.0"
MODEL_PATH = Path(__file__).resolve().parent / "ml_models" / "credit_risk_model.joblib"
_MODEL_CACHE = None   # None = not yet attempted; False = loaded but unusable


def _clamp(value, minimum, maximum):
    return min(max(value, minimum), maximum)


def _credit_rating(credit_score):
    if credit_score >= 750:
        return "Excellent"
    if credit_score >= 700:
        return "Good"
    if credit_score >= 600:
        return "Fair"
    if credit_score >= 500:
        return "Poor"
    return "Very Poor"


_INFERENCE_FEATURES = frozenset([
    "income", "amount", "credit_score", "employment_status",
    "account_balance", "debt_ratio", "loan_to_income", "balance_coverage",
])


def _load_ml_artifact():
    global _MODEL_CACHE
    if _MODEL_CACHE is not None:
        # False is the sentinel for "loaded but unusable" — return None to trigger scorecard.
        return _MODEL_CACHE if _MODEL_CACHE is not False else None
    if not MODEL_PATH.exists():
        return None
    artifact = joblib.load(MODEL_PATH)

    # Explicit flag set by train_ml_model_dw.py — refuse to use warehouse models for
    # new-client inference where portfolio aggregates don't exist yet.
    if artifact.get("requires_warehouse_features"):
        log.warning(
            "ML artifact '%s' requires warehouse features unavailable at inference time. "
            "Falling back to scorecard. Retrain with train_ml_model.py for the primary model.",
            artifact.get("model_version"),
        )
        _MODEL_CACHE = False
        return None

    # Secondary guard: detect feature mismatch even without the explicit flag.
    model_features   = set(artifact.get("feature_columns", []))
    unknown_at_infer = model_features - _INFERENCE_FEATURES
    if unknown_at_infer:
        log.warning(
            "ML artifact '%s' expects features not available at inference time: %s. "
            "Falling back to scorecard. Retrain with train_ml_model.py to fix this.",
            artifact.get("model_version"), sorted(unknown_at_infer),
        )
        _MODEL_CACHE = False
        return None

    _MODEL_CACHE = artifact
    return _MODEL_CACHE


def _encode_employment(enc, employment_status: str) -> int:
    """Map employment to encoder index; fall back for labels unseen at training time."""
    status = employment_status or "Employed"
    if enc is None:
        return 0
    classes = list(getattr(enc, "classes_", []))
    if status not in classes:
        for fallback in ("Employed", "Unknown"):
            if fallback in classes:
                status = fallback
                break
        else:
            status = classes[0] if classes else "Employed"
    return int(enc.transform([status])[0])


def _features(income, amount, credit_score, employment_status, account_balance):
    income = float(income or 0)
    amount = float(amount or 0)
    account_balance = float(account_balance or 0)
    credit_score = int(credit_score or 500)
    employment_status = employment_status or "Employed"
    monthly_installment = amount / 12 if amount > 0 else 0

    return {
        "income": income,
        "amount": amount,
        "credit_score": credit_score,
        "employment_status": employment_status,
        "account_balance": account_balance,
        # Zero-income clients use worst-case sentinel ratios (1.0 DTI, 10x LTI).
        # The no_income_flag in dim_client marks these rows for BI filtering.
        "debt_ratio": monthly_installment / income if income > 0 else 1.0,
        "loan_to_income": amount / income if income > 0 else 10.0,
        "balance_coverage": account_balance / amount if amount > 0 else 0,
    }


def calculate_scorecard_risk(income, amount, credit_score, employment_status, account_balance=0):
    """
    Estimate the credit-risk parameters described in the report:
    Probability of Default (PD), Loss Given Default (LGD), Exposure at Default
    (EAD), and Expected Loss (EL).

    This is an interpretable scorecard-style model for the academic prototype.
    It mirrors the report's PD/LGD/EAD framework and can later be replaced by
    trained machine-learning artifacts without changing the API contract.
    """
    feature_values = _features(income, amount, credit_score, employment_status, account_balance)
    income = feature_values["income"]
    amount = feature_values["amount"]
    account_balance = feature_values["account_balance"]
    credit_score = feature_values["credit_score"]
    employment_status = feature_values["employment_status"]
    monthly_installment = amount / 12 if amount > 0 else 0
    debt_ratio = feature_values["debt_ratio"]
    loan_to_income = feature_values["loan_to_income"]
    balance_coverage = feature_values["balance_coverage"]

    risk_score = 25.0

    # PD drivers: repayment capacity, credit history, and employment stability.
    if debt_ratio > 0.6:
        risk_score += 35
    elif debt_ratio > 0.4:
        risk_score += 25
    elif debt_ratio > 0.25:
        risk_score += 10
    else:
        risk_score -= 10

    if credit_score < 500:
        risk_score += 30
    elif credit_score < 600:
        risk_score += 15
    elif credit_score >= 750:
        risk_score -= 20
    elif credit_score >= 700:
        risk_score -= 10

    employment_adjustments = {
        "Unemployed": 25,
        "Student": 18,
        "Self-Employed": 8,
        "Retired": 3,
        "Employed": -5,
    }
    risk_score += employment_adjustments.get(employment_status, 5)

    if loan_to_income > 4:
        risk_score += 12
    elif loan_to_income < 1:
        risk_score -= 5

    if balance_coverage >= 0.5:
        risk_score -= 8
    elif balance_coverage < 0.05:
        risk_score += 5

    probability_of_default = _clamp(risk_score / 100, 0.03, 0.95)

    # LGD is higher when the client has little balance buffer or weak credit.
    loss_given_default = 0.45
    if balance_coverage >= 0.5:
        loss_given_default -= 0.10
    elif balance_coverage < 0.1:
        loss_given_default += 0.08
    if credit_score < 550:
        loss_given_default += 0.05
    elif credit_score >= 750:
        loss_given_default -= 0.05
    loss_given_default = _clamp(loss_given_default, 0.25, 0.75)

    # EAD is the requested amount plus a small utilization buffer for riskier
    # borrowers, reflecting the EAD discussion in the report.
    exposure_multiplier = 1.0
    if probability_of_default >= 0.6:
        exposure_multiplier = 1.10
    elif probability_of_default >= 0.3:
        exposure_multiplier = 1.05
    exposure_at_default = round(amount * exposure_multiplier, 2)

    expected_loss = round(exposure_at_default * loss_given_default * probability_of_default, 2)

    # ── Hard-stop overrides: fix "✅ Accordé + 4 red flags" contradiction ──
    hard_reject = (
        debt_ratio            > 0.40
        or loan_to_income     > 10.0
        or credit_score       < 550
        or probability_of_default > 0.55
    )
    all_green = (
        probability_of_default < 0.15
        and debt_ratio         <= 0.35
        and loan_to_income     <= 7.0
        and credit_score       >= 700
    )
    if hard_reject:
        recommendation = "Rejected"
    elif all_green or probability_of_default < 0.30:
        recommendation = "Approved"
    elif probability_of_default < 0.60:
        recommendation = "Pending"
    else:
        recommendation = "Rejected"

    risk_factors = []
    if debt_ratio > 0.4:
        risk_factors.append(f"High debt ratio ({debt_ratio:.1%}) - monthly payment exceeds 40% of income")
    if credit_score < 600:
        risk_factors.append(f"Weak credit score ({credit_score}) - higher default probability")
    if employment_status in ["Unemployed", "Student"]:
        risk_factors.append(f"Unstable employment status ({employment_status})")
    if loan_to_income > 4:
        risk_factors.append(f"High loan-to-income ratio ({loan_to_income:.1f}x)")
    if balance_coverage < 0.05:
        risk_factors.append("Low account balance coverage")

    positive_factors = []
    if debt_ratio <= 0.4:
        positive_factors.append(f"Healthy debt ratio ({debt_ratio:.1%})")
    if credit_score >= 700:
        positive_factors.append(f"Strong credit score ({credit_score})")
    if employment_status in ["Employed", "Self-Employed", "Retired"]:
        positive_factors.append(f"Stable employment profile ({employment_status})")
    if balance_coverage >= 0.5:
        positive_factors.append("Strong account balance coverage")

    return {
        "model_version": MODEL_VERSION,
        "recommendation": recommendation,
        "probability_of_default": round(probability_of_default, 4),
        "loss_given_default": round(loss_given_default, 4),
        "exposure_at_default": exposure_at_default,
        "expected_loss": expected_loss,
        "debt_ratio": round(debt_ratio, 4),
        "loan_to_income": round(loan_to_income, 4),
        "balance_coverage": round(balance_coverage, 4),
        "monthly_installment": round(monthly_installment, 2),
        "credit_rating": _credit_rating(credit_score),
        "risk_factors": risk_factors,
        "positive_factors": positive_factors,
    }


def calculate_credit_risk(income, amount, credit_score, employment_status, account_balance=0):
    """
    Use the trained ML artifact when available, with the transparent scorecard as
    a fallback. The API response keeps the same PD/LGD/EAD/EL structure either
    way, so the frontend and report remain aligned.
    """
    scorecard = calculate_scorecard_risk(
        income, amount, credit_score, employment_status, account_balance
    )
    artifact = _load_ml_artifact()
    if artifact is None:
        return scorecard

    feature_values = _features(income, amount, credit_score, employment_status, account_balance)

    # Build a feature row that works for BOTH the original 8-feature model
    # (train_ml_model.py) and the 15-feature warehouse model (04_train_ml_model.py)
    feature_cols = artifact.get("feature_columns", list(feature_values.keys()))
    enc = artifact.get("employment_encoder")

    row_dict = {}
    for col_name in feature_cols:
        if col_name == "employment_encoded":
            row_dict[col_name] = _encode_employment(enc, employment_status)
        elif col_name in feature_values:
            row_dict[col_name] = feature_values[col_name]
        else:
            row_dict[col_name] = 0   # safe default for any unknown column

    row = pd.DataFrame([row_dict])

    pd_model = artifact["pd_model"]
    try:
        default_class_index = list(pd_model.classes_).index(1)
        probability_of_default = float(pd_model.predict_proba(row)[0][default_class_index])
    except Exception:
        probability_of_default = float(pd_model.predict_proba(row)[0][-1])
    probability_of_default = _clamp(probability_of_default, 0.03, 0.95)

    # Use the threshold stored at training time — not a hardcoded value.
    # Falls back to 0.30 if artifact was built before this fix was applied.
    _threshold = artifact.get("decision_threshold", 0.30)

    loss_given_default = float(artifact["lgd_model"].predict(row)[0])
    loss_given_default = _clamp(loss_given_default, 0.25, 0.75)

    # EAD: Basel II CCF formula for retail unsecured exposures.
    # Regression-based EAD had ~50% relative error on this dataset;
    # CCF is more reliable and interpretable at this scale.
    ccf = 1.10 if probability_of_default >= 0.60 else (1.05 if probability_of_default >= 0.30 else 1.00)
    exposure_at_default = round(float(amount or 0) * ccf, 2)

    expected_loss = round(exposure_at_default * loss_given_default * probability_of_default, 2)

    # Hard-stop overrides (same as scorecard)
    monthly_installment = amount / 12 if amount > 0 else 0
    dti = monthly_installment / float(income or 1)
    lti = float(amount or 0) / (float(income or 1) * 12)
    hard_reject = (dti > 0.40 or lti > 10.0 or int(credit_score or 0) < 550 or probability_of_default > 0.55)
    all_green   = (not hard_reject and probability_of_default < 0.15 and dti <= 0.35 and lti <= 7.0 and int(credit_score or 0) >= 700)

    if hard_reject:
        recommendation = "Rejected"
    elif all_green or probability_of_default < _threshold:
        recommendation = "Approved"
    elif probability_of_default < 0.60:
        recommendation = "Pending"
    else:
        recommendation = "Rejected"

    scorecard.update({
        "model_version": artifact.get("model_version", "CCMS-ML-v1.0"),
        "recommendation": recommendation,
        "probability_of_default": round(probability_of_default, 4),
        "loss_given_default": round(loss_given_default, 4),
        "exposure_at_default": exposure_at_default,
        "expected_loss": expected_loss,
    })
    return scorecard


def predict_loan_outcome(income, amount, credit_score, employment_status):
    """Backward-compatible helper used by older code paths."""
    result = calculate_credit_risk(income, amount, credit_score, employment_status)
    return result["recommendation"], result["probability_of_default"]
