"""Stage 05 — Financial Calculation, at the indicative rate.

The priced rate (stage 10) can differ from this once the credit-score band
is known — FOIR/DTI here are computed for the decision, not the final
offer.
"""
from __future__ import annotations

from app.core_engine.calculations import calculate_dti, calculate_emi, calculate_foir
from app.core_engine.customer_context import CustomerFinancialContext
from app.core_engine.dto import FinancialSnapshot
from app.plugins.personal_loan.schema import PersonalLoanApplicationInput

INDICATIVE_RATE_PCT = 14.0


def compute_financials(
    data: PersonalLoanApplicationInput, ctx: CustomerFinancialContext
) -> FinancialSnapshot:
    emi = calculate_emi(data.requested_amount, INDICATIVE_RATE_PCT, data.requested_tenure_months)
    existing_debt = ctx.existing_bank_emi + data.other_monthly_obligations

    return FinancialSnapshot(
        monthly_income=ctx.monthly_income,
        existing_monthly_debt=existing_debt,
        emi=emi,
        foir=calculate_foir(ctx.monthly_income, existing_debt, emi),
        dti=calculate_dti(ctx.monthly_income, existing_debt),
        ltv=None,
        indicative_rate_pct=INDICATIVE_RATE_PCT,
    )
