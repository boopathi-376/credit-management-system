"""In-process inference for the offline PD (probability-of-default) model
trained in ml/pd_model/train.py. See ml/README.md for what this model
actually learned and its real limitations (small N, label-generation
circularity, right-censoring bias) before trusting its output for
anything beyond a rough conversational estimate.

Hard boundary, same as everywhere else in app.chat: this module is
read-only and side-effect-free. It never writes to the database, never
touches `WorkflowService`/`route()`, and its output is explicitly an
*estimate* the assistant relays as a rough number — never the credit
decision. The deterministic engine remains the sole authority on
APPROVE/REFER/DECLINE; nothing here can influence that outcome.

The score is computed fresh on every call and returned only in the tool
result — never persisted to the database, session store, or the
conversation log file.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import joblib
import pandas as pd
from sqlalchemy import text
from sqlalchemy.orm import Session

# services/credit_management/app/chat/risk_model.py -> up to core_bank/, then ml/models/
MODEL_PATH = Path(__file__).resolve().parents[4] / "ml" / "models" / "pd_model.joblib"

_bundle: dict[str, Any] | None = None
_load_error: str | None = None

# The trained model's product_code categories come straight from
# master.products.product_code, which predates the credit-management
# spec's naming — vehicle loans are stored as AUTO_LOAN in the database
# (see app/plugins/vehicle_loan/plugin.py's db_product_code override).
# OneHotEncoder(handle_unknown="ignore") would silently zero out an
# unrecognized category instead of erroring, so getting this mapping
# right matters — a wrong code doesn't crash, it just quietly produces a
# meaningless estimate.
_PRODUCT_CODE_TO_TRAINED_CODE = {
    "PERSONAL_LOAN": "PERSONAL_LOAN",
    "HOME_LOAN": "HOME_LOAN",
    "VEHICLE_LOAN": "AUTO_LOAN",
    "EDUCATION_LOAN": "EDUCATION_LOAN",
}

_CUSTOMER_QUERY = text("""
    SELECT
        c.date_of_birth, c.gender, c.marital_status,
        ce.employment_type,
        ci.declared_amount AS monthly_income, ci.verification_status AS income_verification_status,
        crp.risk_category
    FROM core.customers c
    LEFT JOIN core.customer_employment ce ON ce.customer_id = c.customer_id
    LEFT JOIN core.customer_income ci ON ci.customer_id = c.customer_id
    LEFT JOIN core.customer_risk_profile crp ON crp.customer_id = c.customer_id
    WHERE c.customer_id = :customer_id
    ORDER BY crp.assigned_at DESC NULLS LAST
    LIMIT 1
""")
# No verification_status filter on the customer_income join — deliberately
# matches ml/pd_model/extract_features.py's join exactly. An earlier
# version of this query restricted to verification_status = 'VERIFIED',
# which meant a customer with real but unverified income was scored as if
# they had $0 income and no income record at all (income_verification_status
# fell back to "NONE"), while the training data the model actually learned
# from correctly saw their declared amount and an "UNVERIFIED" status.
# That train/serve mismatch was inflating risk estimates for exactly the
# customers where it mattered most — caught when a customer with real
# ₹50,804.90 declared (unverified) income was scored as 62% default risk
# instead of the ~36% the correctly-extracted features produce.


def _load_bundle() -> dict[str, Any] | None:
    global _bundle, _load_error
    if _bundle is not None or _load_error is not None:
        return _bundle
    try:
        _bundle = joblib.load(MODEL_PATH)
    except FileNotFoundError:
        _load_error = f"no trained model at {MODEL_PATH} — run ml/pd_model/train.py first"
    return _bundle


def estimate(
    db: Session, *, customer_id: int, product_code: str, requested_amount: float, requested_tenure_months: int
) -> dict[str, Any]:
    """Rough, informational default-risk estimate for one prospective
    application. Returns {"available": False, "reason": ...} if the model
    hasn't been trained yet or the customer can't be found — the caller
    (a chat tool) is expected to relay that gracefully, not treat it as
    an error.
    """
    bundle = _load_bundle()
    if bundle is None:
        return {"available": False, "reason": _load_error}

    trained_product_code = _PRODUCT_CODE_TO_TRAINED_CODE.get(product_code, product_code)

    # Some products are deliberately excluded from training (see
    # STRUCTURALLY_CENSORED_PRODUCTS in ml/pd_model/train.py — e.g. home
    # loans, whose long tenure means none have had time to reach a real
    # CLOSED outcome yet, so the model never learned real signal for them).
    # Refuse rather than let the one-hot encoder silently zero out an
    # unrecognized category and return a meaningless number.
    trained_codes = bundle.get("trained_product_codes")
    if trained_codes is not None and trained_product_code not in trained_codes:
        return {
            "available": False,
            "reason": (
                f"not enough mature historical outcomes for {product_code} yet to give a reliable "
                "estimate — this product's typical tenure is longer than the bank's data history "
                "covers, so no real default/no-default outcomes exist to learn from"
            ),
        }

    row = db.execute(_CUSTOMER_QUERY, {"customer_id": customer_id}).mappings().first()
    if row is None:
        return {"available": False, "reason": "customer not found"}

    age_at_application = (
        (dt.date.today() - row["date_of_birth"]).days / 365.25 if row["date_of_birth"] else None
    )
    monthly_income = float(row["monthly_income"] or 0.0)
    implied_emi = requested_amount / max(requested_tenure_months, 1)
    burden_ratio = implied_emi / monthly_income if monthly_income > 0 else None

    features = pd.DataFrame([{
        "requested_amount": requested_amount,
        "requested_tenure_months": requested_tenure_months,
        "age_at_application": age_at_application,
        "monthly_income": monthly_income,
        "implied_emi": implied_emi,
        "burden_ratio": burden_ratio,
        "product_code": trained_product_code,
        "gender": row["gender"],
        "marital_status": row["marital_status"],
        "employment_type": row["employment_type"],
        "income_verification_status": row["income_verification_status"] or "NONE",
        "risk_category": row["risk_category"],
    }])

    columns = bundle["numeric_features"] + bundle["categorical_features"]
    proba_bad = float(bundle["pipeline"].predict_proba(features[columns])[0, 1])

    if proba_bad < 0.15:
        band = "LOW"
    elif proba_bad < 0.35:
        band = "MEDIUM"
    else:
        band = "HIGH"

    return {
        "available": True,
        "estimated_default_probability_pct": round(proba_bad * 100, 1),
        "risk_band": band,
        "disclaimer": (
            "Statistical estimate from a baseline model trained on this bank's own historical loan "
            "outcomes — not a guarantee, and not the credit decision. The actual approve/refer/decline "
            "outcome is decided separately by the underwriting engine when the application is submitted."
        ),
    }
