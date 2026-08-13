"""Stage 05 — Financial Calculation, at the indicative rate."""
from __future__ import annotations

from app.core_engine.calculations import calculate_dti, calculate_emi, calculate_foir, calculate_ltv
from app.core_engine.customer_context import CustomerFinancialContext
from app.core_engine.dto import FinancialSnapshot
from app.plugins.vehicle_loan.schema import VehicleLoanApplicationInput

INDICATIVE_RATE_PCT = 11.0


def compute_financials(data: VehicleLoanApplicationInput, ctx: CustomerFinancialContext) -> FinancialSnapshot:
    emi = calculate_emi(data.requested_amount, INDICATIVE_RATE_PCT, data.requested_tenure_months)
    existing_debt = ctx.existing_bank_emi + data.other_monthly_obligations

    return FinancialSnapshot(
        monthly_income=ctx.monthly_income,
        existing_monthly_debt=existing_debt,
        emi=emi,
        foir=calculate_foir(ctx.monthly_income, existing_debt, emi),
        dti=calculate_dti(ctx.monthly_income, existing_debt),
        ltv=calculate_ltv(data.requested_amount, data.vehicle_value),
        indicative_rate_pct=INDICATIVE_RATE_PCT,
    )
