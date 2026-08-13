"""Stage 05 — Financial Calculation, computed against the CO-APPLICANT's
income and existing debt — never the applicant's, and never `ctx` at all.
"""
from __future__ import annotations

from app.core_engine.calculations import calculate_dti, calculate_emi, calculate_foir
from app.core_engine.dto import FinancialSnapshot
from app.plugins.education_loan.schema import EducationLoanApplicationInput

INDICATIVE_RATE_PCT = 10.0


def compute_financials(data: EducationLoanApplicationInput) -> FinancialSnapshot:
    emi = calculate_emi(data.requested_amount, INDICATIVE_RATE_PCT, data.requested_tenure_months)

    return FinancialSnapshot(
        monthly_income=data.co_applicant_monthly_income,
        existing_monthly_debt=data.co_applicant_existing_monthly_debt,
        emi=emi,
        foir=calculate_foir(data.co_applicant_monthly_income, data.co_applicant_existing_monthly_debt, emi),
        dti=calculate_dti(data.co_applicant_monthly_income, data.co_applicant_existing_monthly_debt),
        ltv=None,
        indicative_rate_pct=INDICATIVE_RATE_PCT,
    )
