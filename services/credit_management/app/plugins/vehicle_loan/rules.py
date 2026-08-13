"""Stage 04 — Rule Engine: business eligibility for VEHICLE_LOAN."""
from __future__ import annotations

from app.core_engine.calculations import calculate_ltv
from app.core_engine.customer_context import CustomerFinancialContext
from app.core_engine.dto import RuleCheckResult
from app.plugins.vehicle_loan.schema import VehicleLoanApplicationInput

MIN_AGE = 21
MAX_AGE = 60
MIN_MONTHLY_INCOME = 18_000.0
MIN_CREDIT_SCORE = 650
MIN_EMPLOYMENT_YEARS = 1.0
MAX_VEHICLE_AGE_YEARS = 8.0
MAX_LTV = 0.85


def evaluate_rules(data: VehicleLoanApplicationInput, ctx: CustomerFinancialContext) -> list[RuleCheckResult]:
    customer_type_check = _individual_customer_rule(ctx)
    if not customer_type_check.passed:
        # age/employment are derived from a personal DOB and employment
        # record that simply don't exist for an ENTITY customer — surface
        # the one actionable failure, not misleading noise like "age 0.0
        # not in [21, 60]".
        return [customer_type_check, _kyc_rule(ctx)]

    return [
        customer_type_check,
        _age_rule(ctx),
        _income_rule(ctx),
        _credit_score_rule(data),
        _employment_tenure_rule(ctx),
        _vehicle_age_rule(data),
        _ltv_rule(data),
        _kyc_rule(ctx),
    ]


def _individual_customer_rule(ctx: CustomerFinancialContext) -> RuleCheckResult:
    passed = ctx.customer_type == "INDIVIDUAL"
    return RuleCheckResult(
        rule_name="individual_customer_only", passed=passed,
        detail=(
            f"customer type is {ctx.customer_type}, this product requires an INDIVIDUAL customer"
            if not passed else "customer is an individual"
        ),
    )


def _age_rule(ctx: CustomerFinancialContext) -> RuleCheckResult:
    passed = MIN_AGE <= ctx.age_years <= MAX_AGE
    return RuleCheckResult(
        rule_name="age_within_bounds", passed=passed,
        detail=f"age {ctx.age_years:.1f} not in [{MIN_AGE}, {MAX_AGE}]" if not passed else "age within bounds",
    )


def _income_rule(ctx: CustomerFinancialContext) -> RuleCheckResult:
    passed = ctx.monthly_income >= MIN_MONTHLY_INCOME
    return RuleCheckResult(
        rule_name="minimum_monthly_income", passed=passed,
        detail=(
            f"verified monthly income {ctx.monthly_income:.2f} below floor {MIN_MONTHLY_INCOME:.2f}"
            if not passed else "income meets floor"
        ),
    )


def _credit_score_rule(data: VehicleLoanApplicationInput) -> RuleCheckResult:
    passed = data.credit_score >= MIN_CREDIT_SCORE
    return RuleCheckResult(
        rule_name="minimum_credit_score", passed=passed,
        detail=f"credit score {data.credit_score} below floor {MIN_CREDIT_SCORE}" if not passed else "score meets floor",
    )


def _employment_tenure_rule(ctx: CustomerFinancialContext) -> RuleCheckResult:
    passed = ctx.employment_years >= MIN_EMPLOYMENT_YEARS
    return RuleCheckResult(
        rule_name="minimum_employment_tenure", passed=passed,
        detail=(
            f"employment tenure {ctx.employment_years:.1f}y below floor {MIN_EMPLOYMENT_YEARS}y"
            if not passed else "tenure meets floor"
        ),
    )


def _vehicle_age_rule(data: VehicleLoanApplicationInput) -> RuleCheckResult:
    passed = data.vehicle_age_years <= MAX_VEHICLE_AGE_YEARS
    return RuleCheckResult(
        rule_name="maximum_vehicle_age", passed=passed,
        detail=(
            f"vehicle age {data.vehicle_age_years:.1f}y exceeds ceiling {MAX_VEHICLE_AGE_YEARS}y"
            if not passed else "vehicle age within ceiling"
        ),
    )


def _ltv_rule(data: VehicleLoanApplicationInput) -> RuleCheckResult:
    ltv = calculate_ltv(data.requested_amount, data.vehicle_value)
    passed = ltv <= MAX_LTV
    return RuleCheckResult(
        rule_name="maximum_ltv", passed=passed,
        detail=f"LTV {ltv:.1%} exceeds ceiling {MAX_LTV:.0%}" if not passed else "LTV within ceiling",
    )


def _kyc_rule(ctx: CustomerFinancialContext) -> RuleCheckResult:
    passed = ctx.kyc_status == "VERIFIED"
    return RuleCheckResult(
        rule_name="kyc_verified", passed=passed,
        detail=f"KYC status is {ctx.kyc_status}, not VERIFIED" if not passed else "KYC verified",
    )
