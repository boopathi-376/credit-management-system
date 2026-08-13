"""Product-aware deterministic hard-rule engine for the synthetic data
generator — mirrors the live credit_management service's rule shape and
thresholds exactly where a live plugin exists
(services/credit_management/app/plugins/{personal_loan,home_loan,
vehicle_loan,education_loan}/{rules,decision}.py), so the seeded portfolio
and the live engine agree on what "eligible" means. SME_LOAN has no live
plugin to mirror — its thresholds are new, chosen to sit between
PERSONAL_LOAN and HOME_LOAN's strictness (see PRODUCT_POLICIES below).

Decision shape (mirrors app/core_engine/decision_logic.py::decide()):
    1. Confirmed sanctions/watchlist match -> DECLINE (compliance hold),
       unconditionally, before anything else is even evaluated.
    2. Unresolved/potential sanctions match, or KYC not verified -> REFER.
       These are the two rules the live engine's decide() collapses into
       a flat DECLINE along with everything else; this generator keeps
       them distinct per the credit-risk generator's own policy (a
       genuine ambiguity, not an eligibility failure, belongs in a human
       review queue, not an automatic decline).
    3. Every other failed hard rule (age, income, credit score,
       employment tenure, LTV, vehicle age, LTI ceiling) -> DECLINE,
       exactly as decision_logic.py::decide() does.
    4. All hard rules pass -> the product's own FOIR bands decide
       APPROVE vs REFER vs DECLINE (see decide_application below).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RuleCheckResult:
    rule_name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class ProductPolicy:
    product_code: str
    min_age: float
    max_age: float
    min_monthly_income: float
    min_credit_score: int
    min_employment_years: float
    auto_approve_max_foir: float
    refer_max_foir: float
    secured: bool = False
    max_ltv: float | None = None
    max_vehicle_age_years: float | None = None
    # Requested-amount ceiling as a multiple of MONTHLY income — the same
    # LTI-style check personal_loan (120x monthly) and education_loan
    # (10x co-applicant *annual* = 120x monthly) already use.
    lti_ceiling_multiple: float | None = None
    entity_eligible: bool = False


PRODUCT_POLICIES: dict[str, ProductPolicy] = {
    "PERSONAL_LOAN": ProductPolicy(
        product_code="PERSONAL_LOAN", min_age=21, max_age=60, min_monthly_income=15_000.0,
        min_credit_score=650, min_employment_years=1.0,
        auto_approve_max_foir=0.50, refer_max_foir=0.65, lti_ceiling_multiple=120.0,
    ),
    "HOME_LOAN": ProductPolicy(
        product_code="HOME_LOAN", min_age=21, max_age=65, min_monthly_income=25_000.0,
        min_credit_score=700, min_employment_years=2.0,
        auto_approve_max_foir=0.45, refer_max_foir=0.60, secured=True, max_ltv=0.80,
    ),
    "AUTO_LOAN": ProductPolicy(
        product_code="AUTO_LOAN", min_age=21, max_age=60, min_monthly_income=18_000.0,
        min_credit_score=650, min_employment_years=1.0,
        auto_approve_max_foir=0.50, refer_max_foir=0.65, secured=True, max_ltv=0.85,
        max_vehicle_age_years=8.0,
    ),
    # Applicant age reflects a student borrower per the live engine's own
    # policy (17-30) — the seeder draws education-loan applicants from the
    # same general working-age customer pool as every other product (no
    # separate co-applicant/student customer relationship exists in this
    # schema, and adding one is out of scope here), so most draws will
    # correctly fail this rule and the product's seeded volume will be
    # naturally low. That's a realistic finding, not a bug to paper over.
    # "Co-applicant income/credit score" checks are applied against the
    # same applicant's own income/employment as a documented simplification.
    "EDUCATION_LOAN": ProductPolicy(
        product_code="EDUCATION_LOAN", min_age=17, max_age=30, min_monthly_income=20_000.0,
        min_credit_score=650, min_employment_years=0.0,
        auto_approve_max_foir=0.55, refer_max_foir=0.70, lti_ceiling_multiple=120.0,
    ),
    # No live plugin to mirror — new thresholds, deliberately between
    # PERSONAL_LOAN and HOME_LOAN's strictness: business-purpose lending
    # carries more risk than a salaried personal loan but is usually
    # backed by steadier (if self-reported) income than an individual's.
    "SME_LOAN": ProductPolicy(
        product_code="SME_LOAN", min_age=25, max_age=65, min_monthly_income=50_000.0,
        min_credit_score=680, min_employment_years=2.0,
        auto_approve_max_foir=0.45, refer_max_foir=0.60, lti_ceiling_multiple=96.0,
        entity_eligible=True,
    ),
}


def evaluate_hard_rules(
    policy: ProductPolicy, *, customer_type: str, age_years: float, kyc_status: str,
    sanctions_disposition: str | None, monthly_income: float, income_verified: bool,
    employment_years: float, credit_score: int, requested_amount: float,
    has_required_documents: bool = True, collateral_provided: bool = True,
    ltv: float | None = None, vehicle_age_years: float | None = None,
) -> tuple[str | None, list[RuleCheckResult]]:
    """Returns (forced_decision, rule_results). forced_decision is
    "DECLINE"/"REFER" when a rule alone determines the outcome, or None if
    every rule passed and the caller should fall through to the product's
    FOIR bands (see decide_application).
    """
    results: list[RuleCheckResult] = []

    if sanctions_disposition == "CONFIRMED_MATCH":
        results.append(RuleCheckResult("sanctions_screening", False, "confirmed sanctions/watchlist match"))
        return "DECLINE", results
    if sanctions_disposition is not None:
        results.append(RuleCheckResult("sanctions_screening", False, "unresolved potential watchlist match"))
        return "REFER", results
    results.append(RuleCheckResult("sanctions_screening", True, "no watchlist concern"))

    if kyc_status != "VERIFIED":
        results.append(RuleCheckResult("kyc_verified", False, f"KYC status is {kyc_status}, not VERIFIED"))
        return "REFER", results
    results.append(RuleCheckResult("kyc_verified", True, "KYC verified"))

    # Income availability is checked before required_documents/
    # verification-status gates on purpose: it's the more fundamental
    # blocker (affordability genuinely cannot be assessed at all without
    # income), so it must never be short-circuited by a REFER-worthy but
    # less severe issue elsewhere. Originally required_documents sat above
    # this and could return REFER for a customer who *also* had zero
    # income, silently masking the real reason and, on the ~55% chance a
    # manual review clears the referral, letting an unemployable applicant
    # get approved — caught by credit/validation.py's "disbursed loans
    # missing a mandatory feature" check finding disbursed loans with a
    # null FOIR. Fixed by ordering, not by adding another special case.
    if monthly_income <= 0:
        results.append(RuleCheckResult("income_available", False, "no verifiable income on file"))
        return "DECLINE", results
    results.append(RuleCheckResult("income_available", True, "income on file"))

    if not income_verified:
        results.append(RuleCheckResult("income_verification_status", False, "income declared but not verified"))
        return "REFER", results
    results.append(RuleCheckResult("income_verification_status", True, "income verified"))

    # Required documents (proof of address on file) — a completeness gap,
    # not an eligibility failure, so it REFERs the same way KYC does rather
    # than an automatic decline: the customer can supply the missing
    # document and be reconsidered. Deliberately after the income gates
    # above, not before — see the comment there.
    if not has_required_documents:
        results.append(RuleCheckResult("required_documents", False, "required document not on file (proof of address)"))
        return "REFER", results
    results.append(RuleCheckResult("required_documents", True, "required documents on file"))

    if customer_type != "INDIVIDUAL" and not policy.entity_eligible:
        results.append(RuleCheckResult(
            "eligible_customer_type", False, f"{policy.product_code} is not available to {customer_type} customers",
        ))
        return "DECLINE", results
    results.append(RuleCheckResult("eligible_customer_type", True, "customer type eligible for this product"))

    if customer_type == "INDIVIDUAL":
        age_ok = policy.min_age <= age_years <= policy.max_age
        results.append(RuleCheckResult(
            "age_within_bounds", age_ok,
            f"age {age_years:.1f} not in [{policy.min_age}, {policy.max_age}]" if not age_ok else "age within bounds",
        ))

    income_ok = monthly_income >= policy.min_monthly_income
    results.append(RuleCheckResult(
        "minimum_monthly_income", income_ok,
        f"income {monthly_income:.2f} below floor {policy.min_monthly_income:.2f}"
        if not income_ok else "income meets floor",
    ))
    if policy.lti_ceiling_multiple is not None:
        ceiling = policy.lti_ceiling_multiple * monthly_income
        lti_ok = requested_amount <= ceiling
        results.append(RuleCheckResult(
            "requested_amount_within_income_multiple", lti_ok,
            f"requested {requested_amount:.2f} exceeds {policy.lti_ceiling_multiple:.0f}x monthly "
            f"income ceiling {ceiling:.2f}" if not lti_ok else "requested amount within ceiling",
        ))

    score_ok = credit_score >= policy.min_credit_score
    results.append(RuleCheckResult(
        "minimum_credit_score", score_ok,
        f"credit score {credit_score} below floor {policy.min_credit_score}" if not score_ok else "score meets floor",
    ))

    tenure_ok = employment_years >= policy.min_employment_years
    results.append(RuleCheckResult(
        "minimum_employment_tenure", tenure_ok,
        f"employment tenure {employment_years:.1f}y below floor {policy.min_employment_years}y"
        if not tenure_ok else "tenure meets floor",
    ))

    if policy.secured:
        results.append(RuleCheckResult(
            "collateral_provided", collateral_provided,
            "no collateral valuation on file for a secured product" if not collateral_provided else "collateral provided",
        ))

    if policy.max_ltv is not None and ltv is not None:
        ltv_ok = ltv <= policy.max_ltv
        results.append(RuleCheckResult(
            "maximum_ltv", ltv_ok,
            f"LTV {ltv:.1%} exceeds ceiling {policy.max_ltv:.0%}" if not ltv_ok else "LTV within ceiling",
        ))

    if policy.max_vehicle_age_years is not None and vehicle_age_years is not None:
        veh_ok = vehicle_age_years <= policy.max_vehicle_age_years
        results.append(RuleCheckResult(
            "maximum_vehicle_age", veh_ok,
            f"vehicle age {vehicle_age_years:.1f}y exceeds ceiling {policy.max_vehicle_age_years}y"
            if not veh_ok else "vehicle age within ceiling",
        ))

    if any(not r.passed for r in results):
        return "DECLINE", results
    return None, results


def decide_application(policy: ProductPolicy, foir: float | None, forced_decision: str | None) -> str:
    """The FOIR-banding fallthrough — identical shape to
    app/core_engine/decision_logic.py::decide(), just fed a
    pre-computed forced_decision from evaluate_hard_rules instead of a
    flat rule-pass/fail list.
    """
    if forced_decision is not None:
        return forced_decision
    if foir is None:
        # Hard rules already require verified positive income to reach
        # here, so this is a defensive fallback, not an expected path.
        return "DECLINE"
    if foir <= policy.auto_approve_max_foir:
        return "APPROVE"
    if foir <= policy.refer_max_foir:
        return "REFER"
    return "DECLINE"
