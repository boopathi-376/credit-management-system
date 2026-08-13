"""Stage 04 — Rule Engine: business eligibility for EDUCATION_LOAN.

`ctx` (the applicant/student's core-banking record) is used only for age
and KYC — never income or employment. This product is qualified entirely
on the co-applicant; adding an applicant-side income check would be
inventing a rule the product doesn't have.
"""
from __future__ import annotations

from app.core_engine.customer_context import CustomerFinancialContext
from app.core_engine.dto import RuleCheckResult
from app.plugins.education_loan.schema import EducationLoanApplicationInput

MIN_APPLICANT_AGE = 17
MAX_APPLICANT_AGE = 30
MIN_CO_APPLICANT_MONTHLY_INCOME = 20_000.0
MIN_CO_APPLICANT_CREDIT_SCORE = 650
MAX_AMOUNT_MULTIPLE_OF_CO_APPLICANT_ANNUAL_INCOME = 10

# Matches the top of pricing.py's rate-band table — the product simply
# doesn't have a rate card above this, so it's a hard ceiling, not a
# risk-based judgment.
MAX_REQUESTED_AMOUNT = 4_000_000.0


def evaluate_rules(data: EducationLoanApplicationInput, ctx: CustomerFinancialContext) -> list[RuleCheckResult]:
    customer_type_check = _individual_customer_rule(ctx)
    if not customer_type_check.passed:
        # applicant age is derived from a personal DOB that doesn't exist
        # for an ENTITY customer — surface the one actionable failure, not
        # misleading noise like "applicant age 0.0 not in [17, 30]".
        return [customer_type_check, _kyc_rule(ctx)]

    return [
        customer_type_check,
        _applicant_age_rule(ctx),
        _co_applicant_income_rule(data),
        _co_applicant_credit_score_rule(data),
        _requested_amount_rule(data),
        _product_ceiling_rule(data),
        _institution_recognized_rule(data),
        _admission_confirmed_rule(data),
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


def _product_ceiling_rule(data: EducationLoanApplicationInput) -> RuleCheckResult:
    passed = data.requested_amount <= MAX_REQUESTED_AMOUNT
    return RuleCheckResult(
        rule_name="requested_amount_within_product_ceiling", passed=passed,
        detail=(
            f"requested {data.requested_amount:.2f} exceeds this product's ceiling {MAX_REQUESTED_AMOUNT:.2f}"
            if not passed else "requested amount within product ceiling"
        ),
    )


def _applicant_age_rule(ctx: CustomerFinancialContext) -> RuleCheckResult:
    passed = MIN_APPLICANT_AGE <= ctx.age_years <= MAX_APPLICANT_AGE
    return RuleCheckResult(
        rule_name="applicant_age_within_bounds", passed=passed,
        detail=(
            f"applicant age {ctx.age_years:.1f} not in [{MIN_APPLICANT_AGE}, {MAX_APPLICANT_AGE}]"
            if not passed else "applicant age within bounds"
        ),
    )


def _co_applicant_income_rule(data: EducationLoanApplicationInput) -> RuleCheckResult:
    passed = data.co_applicant_monthly_income >= MIN_CO_APPLICANT_MONTHLY_INCOME
    return RuleCheckResult(
        rule_name="co_applicant_minimum_income", passed=passed,
        detail=(
            f"co-applicant income {data.co_applicant_monthly_income:.2f} below floor "
            f"{MIN_CO_APPLICANT_MONTHLY_INCOME:.2f}" if not passed else "co-applicant income meets floor"
        ),
    )


def _co_applicant_credit_score_rule(data: EducationLoanApplicationInput) -> RuleCheckResult:
    passed = data.co_applicant_credit_score >= MIN_CO_APPLICANT_CREDIT_SCORE
    return RuleCheckResult(
        rule_name="co_applicant_minimum_credit_score", passed=passed,
        detail=(
            f"co-applicant credit score {data.co_applicant_credit_score} below floor "
            f"{MIN_CO_APPLICANT_CREDIT_SCORE}" if not passed else "co-applicant score meets floor"
        ),
    )


def _requested_amount_rule(data: EducationLoanApplicationInput) -> RuleCheckResult:
    ceiling = MAX_AMOUNT_MULTIPLE_OF_CO_APPLICANT_ANNUAL_INCOME * data.co_applicant_monthly_income * 12
    passed = data.requested_amount <= ceiling
    return RuleCheckResult(
        rule_name="requested_amount_within_co_applicant_income_multiple", passed=passed,
        detail=(
            f"requested {data.requested_amount:.2f} exceeds "
            f"{MAX_AMOUNT_MULTIPLE_OF_CO_APPLICANT_ANNUAL_INCOME}x co-applicant annual income ceiling "
            f"{ceiling:.2f}" if not passed else "requested amount within ceiling"
        ),
    )


def _institution_recognized_rule(data: EducationLoanApplicationInput) -> RuleCheckResult:
    return RuleCheckResult(
        rule_name="institution_recognized", passed=data.institution_recognized,
        detail="institution is not recognized" if not data.institution_recognized else "institution recognized",
    )


def _admission_confirmed_rule(data: EducationLoanApplicationInput) -> RuleCheckResult:
    return RuleCheckResult(
        rule_name="admission_confirmed", passed=data.admission_confirmed,
        detail="admission not confirmed" if not data.admission_confirmed else "admission confirmed",
    )


def _kyc_rule(ctx: CustomerFinancialContext) -> RuleCheckResult:
    passed = ctx.kyc_status == "VERIFIED"
    return RuleCheckResult(
        rule_name="kyc_verified", passed=passed,
        detail=f"KYC status is {ctx.kyc_status}, not VERIFIED" if not passed else "KYC verified",
    )
