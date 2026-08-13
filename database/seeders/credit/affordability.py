"""Affordability math for the synthetic credit-risk generator.

Reuses the exact EMI/FOIR/DTI/LTV formulas the live credit_management
service uses (services/credit_management/app/core_engine/calculations.py)
rather than reimplementing them a second time. Those functions are pure
stdlib (no DB/pydantic/SQLAlchemy dependency — both app/__init__.py and
app/core_engine/__init__.py are empty), so importing them here doesn't
pull in the live service's web stack, just the four math functions.
"""
from __future__ import annotations

import os
import random
import sys
from dataclasses import dataclass

_CREDIT_MGMT_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "services", "credit_management")
)
if _CREDIT_MGMT_ROOT not in sys.path:
    sys.path.insert(0, _CREDIT_MGMT_ROOT)

from app.core_engine.calculations import calculate_dti, calculate_emi, calculate_foir, calculate_ltv  # noqa: E402

__all__ = [
    "CreditMetrics", "calculate_credit_metrics", "synthetic_credit_score",
    "estimate_other_monthly_obligations", "estimate_collateral_value",
]


def synthetic_credit_score(
    *, previous_default_count: int, max_previous_dpd: int, repayment_rate: float | None,
    employment_type: str | None, age_years: float,
) -> int:
    """A bureau-style score — this bank has no credit-bureau integration,
    so the score is generated rather than looked up, but tied to the same
    credit-history signals a real bureau score responds to (prior
    defaults, DPD severity, repayment consistency), not an independent
    random draw disconnected from the rest of the applicant's history.
    """
    score = 680.0
    if previous_default_count > 0:
        score -= 90 * min(previous_default_count, 3)
    if max_previous_dpd >= 90:
        score -= 60
    elif max_previous_dpd >= 30:
        score -= 25
    if repayment_rate is not None:
        score += (repayment_rate - 0.9) * 200  # ~90% on-time repayment is neutral
    if employment_type == "UNEMPLOYED":
        score -= 40
    elif employment_type == "SALARIED":
        score += 15
    if age_years < 23:
        score -= 15
    score += random.uniform(-40, 40)
    return int(min(max(score, 300), 900))


def estimate_other_monthly_obligations(monthly_income: float) -> float:
    """Self-reported, bank-unverified debt at other lenders — distinct
    from existing_bank_emi (this bank's own loans, computed from real
    records). Most applicants disclose none; a minority carry a
    meaningful other-lender EMI.
    """
    if monthly_income <= 0:
        return 0.0
    if random.random() < 0.55:
        return 0.0
    return round(monthly_income * random.uniform(0.05, 0.25), 2)


def estimate_collateral_value(requested_amount: float) -> float:
    """Independent market valuation for a secured loan's asset — the loan
    is 50-95% of the asset's value *before* the LTV rule checks it, so LTV
    can legitimately fail sometimes, rather than being backed out from the
    loan amount to guarantee a passing ratio.
    """
    return round(requested_amount / random.uniform(0.5, 0.95), 2)


@dataclass(frozen=True)
class CreditMetrics:
    monthly_income: float
    existing_bank_emi: float
    other_monthly_obligations: float
    existing_monthly_obligations: float
    proposed_emi: float
    foir: float | None
    dti: float | None
    lti: float | None
    credit_score: int
    ltv: float | None = None
    collateral_value: float | None = None


def calculate_credit_metrics(
    *, monthly_income: float, existing_bank_emi: float, other_monthly_obligations: float,
    requested_amount: float, annual_rate_pct: float, tenure_months: int, credit_score: int,
    collateral_value: float | None = None,
) -> CreditMetrics:
    existing_monthly_obligations = round(existing_bank_emi + other_monthly_obligations, 2)
    proposed_emi = calculate_emi(requested_amount, annual_rate_pct, tenure_months)
    # None (not a sentinel like inf) when income can't support a ratio at
    # all — the income-missing hard rule already forces a decision before
    # foir/dti/lti are ever consulted, and None survives JSON/CSV export
    # cleanly where inf would not.
    foir = calculate_foir(monthly_income, existing_monthly_obligations, proposed_emi) if monthly_income > 0 else None
    dti = calculate_dti(monthly_income, existing_monthly_obligations) if monthly_income > 0 else None
    # LTI = requested amount / annual income. No shared helper exists for
    # this in app/core_engine/calculations.py (the live plugins only ever
    # enforce it as an amount-vs-monthly-income *ceiling* inline, never
    # store the ratio itself) — computed directly here, the same rounding
    # convention (_round_ratio, 4dp) as calculate_foir/calculate_dti use.
    lti = round(requested_amount / (monthly_income * 12), 4) if monthly_income > 0 else None
    ltv = calculate_ltv(requested_amount, collateral_value) if collateral_value else None
    return CreditMetrics(
        monthly_income=monthly_income, existing_bank_emi=existing_bank_emi,
        other_monthly_obligations=other_monthly_obligations,
        existing_monthly_obligations=existing_monthly_obligations, proposed_emi=proposed_emi,
        foir=foir, dti=dti, lti=lti, credit_score=credit_score, ltv=ltv, collateral_value=collateral_value,
    )
