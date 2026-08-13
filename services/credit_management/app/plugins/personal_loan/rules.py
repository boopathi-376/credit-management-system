"""Stage 04 — Rule Engine: business eligibility for PERSONAL_LOAN.

Every rule returns a RuleCheckResult so a DECLINE is always explainable,
never a bare boolean. A single failed rule here means DECLINE regardless
of how good the FOIR would have been (see decision.py).

MIN_EMPLOYMENT_YEARS is deliberately a single constant applied uniformly
to salaried and self-employed applicants alike — the reference
implementation this is derived from checked it twice (once per employment
type, in two different stages) against two independently-set numbers that
happened to always be equal for this product. Two checks against one
constant is not defense-in-depth, just duplication; one check against one
constant is the same behavior with one place to update.
"""
from __future__ import annotations

from app.core_engine.customer_context import CustomerFinancialContext
from app.core_engine.dto import RuleCheckResult
from app.plugins.personal_loan.schema import PersonalLoanApplicationInput

MIN_AGE = 21
MAX_AGE = 60
MIN_MONTHLY_INCOME = 15_000.0
MIN_CREDIT_SCORE = 650
MIN_EMPLOYMENT_YEARS = 1.0
MAX_AMOUNT_MULTIPLE_OF_MONTHLY_INCOME = 120


def evaluate_rules(
    data: PersonalLoanApplicationInput, ctx: CustomerFinancialContext
) -> list[RuleCheckResult]:
    customer_type_check = _individual_customer_rule(ctx)
    if not customer_type_check.passed:
        # age/employment/income-multiple are derived from a personal DOB and
        # employment record that simply don't exist for an ENTITY customer —
        # surface the one actionable failure, not misleading noise like
        # "age 0.0 not in [21, 60]".
        return [customer_type_check, _kyc_rule(ctx)]

    return [
        customer_type_check,
        _age_rule(ctx),
        _income_rule(ctx),
        _credit_score_rule(data),
        _employment_tenure_rule(ctx),
        _requested_amount_rule(data, ctx),
        _kyc_rule(ctx),
    ]


def _individual_customer_rule(ctx: CustomerFinancialContext) -> RuleCheckResult:
    passed = ctx.customer_type == "INDIVIDUAL"
    return RuleCheckResult(
        rule_name="individual_customer_only",
        passed=passed,
        detail=(
            f"customer type is {ctx.customer_type}, this product requires an INDIVIDUAL customer"
            if not passed
            else "customer is an individual"
        ),
    )


def _age_rule(ctx: CustomerFinancialContext) -> RuleCheckResult:
    passed = MIN_AGE <= ctx.age_years <= MAX_AGE
    return RuleCheckResult(
        rule_name="age_within_bounds",
        passed=passed,
        detail=f"age {ctx.age_years:.1f} not in [{MIN_AGE}, {MAX_AGE}]" if not passed else "age within bounds",
    )


def _income_rule(ctx: CustomerFinancialContext) -> RuleCheckResult:
    passed = ctx.monthly_income >= MIN_MONTHLY_INCOME
    return RuleCheckResult(
        rule_name="minimum_monthly_income",
        passed=passed,
        detail=(
            f"verified monthly income {ctx.monthly_income:.2f} below floor {MIN_MONTHLY_INCOME:.2f}"
            if not passed
            else "income meets floor"
        ),
    )


def _credit_score_rule(data: PersonalLoanApplicationInput) -> RuleCheckResult:
    passed = data.credit_score >= MIN_CREDIT_SCORE
    return RuleCheckResult(
        rule_name="minimum_credit_score",
        passed=passed,
        detail=(
            f"credit score {data.credit_score} below floor {MIN_CREDIT_SCORE}" if not passed else "score meets floor"
        ),
    )


def _employment_tenure_rule(ctx: CustomerFinancialContext) -> RuleCheckResult:
    passed = ctx.employment_years >= MIN_EMPLOYMENT_YEARS
    return RuleCheckResult(
        rule_name="minimum_employment_tenure",
        passed=passed,
        detail=(
            f"employment tenure {ctx.employment_years:.1f}y below floor {MIN_EMPLOYMENT_YEARS}y"
            if not passed
            else "tenure meets floor"
        ),
    )


def _requested_amount_rule(data: PersonalLoanApplicationInput, ctx: CustomerFinancialContext) -> RuleCheckResult:
    ceiling = MAX_AMOUNT_MULTIPLE_OF_MONTHLY_INCOME * ctx.monthly_income
    passed = data.requested_amount <= ceiling
    return RuleCheckResult(
        rule_name="requested_amount_within_income_multiple",
        passed=passed,
        detail=(
            f"requested {data.requested_amount:.2f} exceeds {MAX_AMOUNT_MULTIPLE_OF_MONTHLY_INCOME}x "
            f"monthly income ceiling {ceiling:.2f}"
            if not passed
            else "requested amount within ceiling"
        ),
    )


def _kyc_rule(ctx: CustomerFinancialContext) -> RuleCheckResult:
    passed = ctx.kyc_status == "VERIFIED"
    return RuleCheckResult(
        rule_name="kyc_verified",
        passed=passed,
        detail=f"KYC status is {ctx.kyc_status}, not VERIFIED" if not passed else "KYC verified",
    )
