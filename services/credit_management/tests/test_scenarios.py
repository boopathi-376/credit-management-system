"""30 scenario-driven checks against the credit management core system,
organized around the categories used in the full code review (see the
review's Section 8 "Exhaustive Edge-Case Review" and Section 18
"Confirmed vs Potential Issues"):

    A. Normal / happy-path cases            (1-5)
    B. Empty-input cases                     (6-9)
    C. Invalid-input cases                   (10-14)
    D. Boundary cases                        (15-18)
    E. Duplicate / idempotency cases         (19-21)
    F. Illegal state-transition cases        (22-24)
    G. Confirmed-defect regression probes    (25-28)
    H. Cross-cutting failure/authorization   (29-30)

Section G reproduces defects the code review found (F1/F2/F5 in the
review's numbering) as `xfail(strict=False)` tests: they currently fail
against the real bug, document exactly what "fixed" looks like, and will
show up as an unexpected XPASS (a signal to remove the marker) the day
someone fixes the underlying code. Every other test is expected to pass
today — a failure there is a new regression, not a known issue.

Most scenarios build their own customer via `_make_individual_customer`/
`_make_entity_customer` rather than depending on the seeded dataset's
exact financial figures — this makes FOIR/LTV band placement and the
zero-income trigger deterministic instead of guessed. A few (state-
machine and duplicate-payment scenarios) intentionally reuse the same
CUS-0000001 + 6000/6-months/850-score combination the rest of the suite
already proved reaches FINAL_APPROVED, to stay consistent with existing
coverage rather than inventing a second "known good" fixture.
"""
from __future__ import annotations

import datetime as dt
import uuid

import pytest

from app.chat import session_store
from app.chat.tools import execute_tool
from app.config import get_settings
from app.core_engine.calculations import calculate_emi
from app.core_engine.dto import PricingResult
from app.core_engine.enums import DecisionOutcome
from app.core_engine.exceptions import CreditEngineError, InsufficientFundsOrFrozenAccount, InvalidStateTransition
from app.core_engine.workflow_engine import route
from app.models.core import Account, Customer, CustomerEmployment, CustomerIncome, CustomerKyc
from app.models.lending import Loan
from app.models.master import Product
from app.repositories.application_repository import ApplicationRepository
from app.repositories.customer_repository import CustomerRepository
from app.repositories.offer_repository import OfferRepository
from app.repositories.payment_repository import PaymentRepository
from app.repositories.product_repository import ProductRepository
from app.services.disbursement_service import DisbursementService
from app.services.human_review_service import HumanReviewService
from app.services.offer_service import OfferService
from app.services.payment_service import PaymentService
from app.services.workflow_service import WorkflowService

# --------------------------------------------------------------------- #
# Fixtures / factories
# --------------------------------------------------------------------- #


@pytest.fixture
def workflow(db_session):
    return WorkflowService(db_session, application_expiry_days=30, offer_validity_days=15)


def _unique_number(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:10].upper()}"[:20]


def _make_individual_customer(db_session, *, age_years=35, monthly_income=None, employment_years=3.0, kyc_status="VERIFIED"):
    """A fresh INDIVIDUAL customer with controllable income/employment/KYC —
    used instead of the seeded dataset wherever a scenario needs a precise,
    known FOIR/LTV band or a precise "no verified income" state.
    `monthly_income=None` means no CustomerIncome row is created at all
    (the true empty case), not an income row of 0.
    """
    customer = Customer(
        customer_number=_unique_number("CUT"),
        customer_type="INDIVIDUAL",
        full_legal_name="Scenario Test Individual",
        date_of_birth=dt.date.today() - dt.timedelta(days=int(age_years * 365.25)),
        customer_status="ACTIVE",
        onboarded_at=dt.datetime.utcnow(),
    )
    db_session.add(customer)
    db_session.flush()

    if monthly_income is not None:
        db_session.add(CustomerIncome(
            customer_id=customer.customer_id, income_type="SALARY", declared_amount=monthly_income,
            currency_code="INR", frequency="MONTHLY", declared_at=dt.date.today(),
            verification_status="VERIFIED",
        ))
    db_session.add(CustomerEmployment(
        customer_id=customer.customer_id, employer_name="Scenario Employer", employment_type="SALARIED",
        employment_start_date=dt.date.today() - dt.timedelta(days=int(employment_years * 365.25)),
        employment_end_date=None,
    ))
    db_session.add(CustomerKyc(
        customer_id=customer.customer_id, kyc_level="FULL", kyc_status=kyc_status, is_pep=False,
        kyc_completed_at=dt.datetime.utcnow(), next_review_due=dt.date.today() + dt.timedelta(days=365),
    ))
    db_session.flush()
    return customer


def _make_entity_customer(db_session, *, kyc_status="VERIFIED"):
    customer = Customer(
        customer_number=_unique_number("CUT"),
        customer_type="ENTITY",
        full_legal_name="Scenario Test Entity Pvt Ltd",
        incorporation_date=dt.date.today() - dt.timedelta(days=365 * 5),
        customer_status="ACTIVE",
        onboarded_at=dt.datetime.utcnow(),
    )
    db_session.add(customer)
    db_session.flush()
    db_session.add(CustomerKyc(
        customer_id=customer.customer_id, kyc_level="FULL", kyc_status=kyc_status, is_pep=False,
        kyc_completed_at=dt.datetime.utcnow(), next_review_due=dt.date.today() + dt.timedelta(days=365),
    ))
    db_session.flush()
    return customer


def _make_deposit_account(db_session, customer_id):
    product = db_session.query(Product).filter(Product.is_active.is_(True)).first()
    account = Account(
        account_number=_unique_number("ACT"), customer_id=customer_id, product_id=product.product_id,
        currency_code="INR", account_status="ACTIVE", ledger_balance=0.0, available_balance=0.0,
    )
    db_session.add(account)
    db_session.flush()
    return account


def _disburse_known_good_personal_loan(db_session, workflow):
    """CUS-0000001, 6000 principal / 6 months / score 850 — the same
    deterministic terms test_services.py already proved reach
    FINAL_APPROVED for this seeded customer.
    """
    customer = CustomerRepository(db_session).get_by_customer_number("CUS-0000001")
    account = customer.accounts[0]
    outcome = workflow.submit_application(
        customer_id=customer.customer_id, product_code="PERSONAL_LOAN", actor="TEST",
        raw_application={
            "requested_amount": 6_000, "requested_tenure_months": 6, "credit_score": 850,
            "other_monthly_obligations": 0,
        },
    )
    application = outcome.application
    if application.status == "PENDING_REVIEW":
        application = HumanReviewService(db_session).resolve(
            application_number=application.application_number, approved=True, reviewer_id=1,
            comments="ok", actor="TEST",
        )
    assert application.status == "FINAL_APPROVED"
    OfferService(db_session).accept(application_number=application.application_number, actor="TEST")
    return DisbursementService(db_session).disburse(
        application_number=application.application_number, disbursement_account_id=account.account_id,
        channel_code="BRANCH", actor="TEST",
    )


# --------------------------------------------------------------------- #
# A. Normal / happy-path cases (1-5)
# --------------------------------------------------------------------- #


def test_personal_loan_auto_approves_within_thresholds(db_session):
    customer = _make_individual_customer(db_session, monthly_income=200_000, employment_years=5)
    result = route(
        "PERSONAL_LOAN",
        {"requested_amount": 100_000, "requested_tenure_months": 24, "credit_score": 800, "other_monthly_obligations": 0},
        customer_id=customer.customer_id, db=db_session,
    )
    assert result.is_valid
    assert result.decision == DecisionOutcome.APPROVE
    assert result.pricing is not None


def test_home_loan_refers_when_foir_in_refer_band(db_session):
    principal, tenure, rate = 2_000_000, 180, 9.0  # HOME_LOAN's INDICATIVE_RATE_PCT
    emi = calculate_emi(principal, rate, tenure)
    income = emi / 0.55  # between AUTO_APPROVE_MAX_FOIR=0.45 and REFER_MAX_FOIR=0.60
    customer = _make_individual_customer(db_session, monthly_income=income, employment_years=5)
    result = route(
        "HOME_LOAN",
        {
            "requested_amount": principal, "requested_tenure_months": tenure, "credit_score": 780,
            "other_monthly_obligations": 0, "property_value": principal / 0.5,  # LTV 50%, well under the 80% ceiling
            "property_address": "123 Scenario Lane", "title_verified": True,
        },
        customer_id=customer.customer_id, db=db_session,
    )
    assert result.decision == DecisionOutcome.REFER
    assert result.pricing is not None  # REFER still prices the offer, pending a human reviewer's sign-off


def test_vehicle_loan_approves_with_full_pricing_and_offer_terms(db_session):
    customer = _make_individual_customer(db_session, monthly_income=100_000, employment_years=3)
    result = route(
        "VEHICLE_LOAN",
        {
            "requested_amount": 300_000, "requested_tenure_months": 36, "credit_score": 750,
            "other_monthly_obligations": 0, "vehicle_make": "TestMake", "vehicle_model": "TestModel",
            "vehicle_value": 400_000, "vehicle_age_years": 2.0, "dealer_reference": "DLR-SCEN-1",
        },
        customer_id=customer.customer_id, db=db_session,
    )
    assert result.decision == DecisionOutcome.APPROVE
    assert result.pricing.other_terms["disbursement_mode"] == "DEALER_PAYOUT"


def test_education_loan_approves_on_strong_co_applicant_regardless_of_student_profile(db_session):
    student = _make_individual_customer(db_session, age_years=22, monthly_income=None, employment_years=0)
    result = route(
        "EDUCATION_LOAN",
        {
            "requested_amount": 500_000, "requested_tenure_months": 60,
            "institution_name": "Scenario Institute", "institution_recognized": True,
            "course_name": "B.Tech", "course_duration_months": 24, "admission_confirmed": True,
            "moratorium_months": 24, "co_applicant_name": "Scenario Parent",
            "co_applicant_monthly_income": 200_000, "co_applicant_credit_score": 800,
            "co_applicant_existing_monthly_debt": 0,
        },
        customer_id=student.customer_id, db=db_session,
    )
    assert result.decision == DecisionOutcome.APPROVE


def test_full_lifecycle_disbursement_produces_schedule_summing_to_principal(db_session, workflow):
    loan = _disburse_known_good_personal_loan(db_session, workflow)
    assert loan.outstanding_principal == 6_000.0
    assert len(loan.repayment_schedule) == 6
    assert round(sum(i.principal_due for i in loan.repayment_schedule), 2) == 6_000.0


# --------------------------------------------------------------------- #
# B. Empty-input cases (6-9)
# --------------------------------------------------------------------- #


def test_submit_with_completely_empty_payload_is_rejected_not_crashed(workflow):
    outcome = workflow.submit_application(customer_id=1, product_code="PERSONAL_LOAN", actor="TEST", raw_application={})
    assert outcome.application.status == "REJECTED_INVALID_INPUT"
    assert len(outcome.result.validation_errors) >= 3  # requested_amount, requested_tenure_months, credit_score


def test_chat_tool_get_status_for_nonexistent_application_returns_clean_error(db_session):
    settings = get_settings()
    result = execute_tool(
        "get_application_status", {"application_number": "APP-9999999"},
        db=db_session, settings=settings, session_id=str(uuid.uuid4()),
    )
    assert "error" in result


def test_chat_history_for_never_created_session_is_empty_list(db_session):
    assert session_store.history(db_session, "session-that-was-never-created") == []


def test_customer_with_no_income_records_at_all_has_zero_verified_income(db_session):
    customer = _make_individual_customer(db_session, monthly_income=None, employment_years=2)
    assert customer.verified_monthly_income() == 0.0


# --------------------------------------------------------------------- #
# C. Invalid-input cases (10-14)
# --------------------------------------------------------------------- #


def test_negative_requested_amount_rejected_at_schema_stage(workflow):
    outcome = workflow.submit_application(
        customer_id=1, product_code="PERSONAL_LOAN", actor="TEST",
        raw_application={"requested_amount": -500, "requested_tenure_months": 24, "credit_score": 700},
    )
    assert not outcome.result.is_valid
    assert outcome.application.status == "REJECTED_INVALID_INPUT"


def test_credit_score_below_minimum_bound_rejected_at_schema_stage(workflow):
    outcome = workflow.submit_application(
        customer_id=1, product_code="PERSONAL_LOAN", actor="TEST",
        raw_application={"requested_amount": 50_000, "requested_tenure_months": 24, "credit_score": 250},
    )
    assert not outcome.result.is_valid
    assert any(e.field == "credit_score" for e in outcome.result.validation_errors)


@pytest.mark.xfail(
    reason="NEW finding F10 (surfaced by running this scenario, not by the static review): "
    "WorkflowService.submit_application() persists raw_application['requested_amount'] into "
    "LoanApplication.requested_amount (a NUMERIC column) via ApplicationRepository.create() "
    "BEFORE the plugin's Pydantic schema (stage 01) ever runs. A non-numeric string fails the "
    "INSERT itself with an unhandled sqlalchemy.exc.DataError, which main.py's exception "
    "handlers don't catch (they only handle CreditEngineError/UnknownProductCode) -> a raw 500 "
    "on ordinary malformed input to the public /applications endpoint, not a clean 4xx.",
    strict=False,
)
def test_wrong_datatype_for_amount_rejected_not_500(workflow):
    outcome = workflow.submit_application(
        customer_id=1, product_code="PERSONAL_LOAN", actor="TEST",
        raw_application={"requested_amount": "not-a-number", "requested_tenure_months": 24, "credit_score": 700},
    )
    assert not outcome.result.is_valid
    assert outcome.application.status == "REJECTED_INVALID_INPUT"


def test_tenure_below_product_minimum_rejected(workflow):
    outcome = workflow.submit_application(
        customer_id=1, product_code="PERSONAL_LOAN", actor="TEST",
        raw_application={"requested_amount": 50_000, "requested_tenure_months": 3, "credit_score": 700},  # min is 6
    )
    assert not outcome.result.is_valid
    assert any(e.field == "requested_tenure_months" for e in outcome.result.validation_errors)


def test_home_loan_missing_property_fields_rejected_with_field_errors(workflow):
    outcome = workflow.submit_application(
        customer_id=1, product_code="HOME_LOAN", actor="TEST",
        raw_application={"requested_amount": 2_000_000, "requested_tenure_months": 180, "credit_score": 750},
    )
    assert outcome.application.status == "REJECTED_INVALID_INPUT"
    fields = {e.field for e in outcome.result.validation_errors}
    assert {"property_value", "property_address", "title_verified"} <= fields


# --------------------------------------------------------------------- #
# D. Boundary cases (15-18)
# --------------------------------------------------------------------- #


def test_tenure_at_exact_product_minimum_is_accepted(workflow):
    outcome = workflow.submit_application(
        customer_id=1, product_code="PERSONAL_LOAN", actor="TEST",
        raw_application={"requested_amount": 20_000, "requested_tenure_months": 6, "credit_score": 700},
    )
    assert outcome.result.is_valid


def test_tenure_at_exact_product_maximum_is_accepted(workflow):
    outcome = workflow.submit_application(
        customer_id=1, product_code="PERSONAL_LOAN", actor="TEST",
        raw_application={"requested_amount": 20_000, "requested_tenure_months": 84, "credit_score": 700},
    )
    assert outcome.result.is_valid


def test_foir_near_auto_approve_ceiling_flips_from_approve_to_refer(db_session):
    """AUTO_APPROVE_MAX_FOIR=0.50 for personal loan. Uses a small margin
    either side of the ceiling rather than exact equality, to stay robust
    against floating-point rounding while still exercising the boundary.
    """
    principal, tenure, rate = 300_000, 36, 14.0
    emi = calculate_emi(principal, rate, tenure)

    just_under = _make_individual_customer(db_session, monthly_income=emi / 0.49, employment_years=4)
    under = route(
        "PERSONAL_LOAN",
        {"requested_amount": principal, "requested_tenure_months": tenure, "credit_score": 800, "other_monthly_obligations": 0},
        customer_id=just_under.customer_id, db=db_session,
    )
    assert under.decision == DecisionOutcome.APPROVE

    just_over = _make_individual_customer(db_session, monthly_income=emi / 0.51, employment_years=4)
    over = route(
        "PERSONAL_LOAN",
        {"requested_amount": principal, "requested_tenure_months": tenure, "credit_score": 800, "other_monthly_obligations": 0},
        customer_id=just_over.customer_id, db=db_session,
    )
    assert over.decision == DecisionOutcome.REFER  # still under REFER_MAX_FOIR=0.65


def test_ltv_exactly_at_maximum_ceiling_still_passes_home_loan(db_session):
    """MAX_LTV=0.80 for home loan; `passed = ltv <= MAX_LTV` must include
    equality. Ample income isolates the LTV rule from the income/credit
    rules so this only tests the boundary it claims to.
    """
    customer = _make_individual_customer(db_session, monthly_income=500_000, employment_years=5)

    at_ceiling = route(
        "HOME_LOAN",
        {
            "requested_amount": 80_000, "requested_tenure_months": 180, "credit_score": 780,
            "other_monthly_obligations": 0, "property_value": 100_000,  # LTV = 0.80 exactly
            "property_address": "Boundary Lane", "title_verified": True,
        },
        customer_id=customer.customer_id, db=db_session,
    )
    ltv_at_ceiling = next(r for r in at_ceiling.rule_results if r.rule_name == "maximum_ltv")
    assert ltv_at_ceiling.passed

    over_ceiling = route(
        "HOME_LOAN",
        {
            "requested_amount": 80_500, "requested_tenure_months": 180, "credit_score": 780,
            "other_monthly_obligations": 0, "property_value": 100_000,  # LTV = 0.805
            "property_address": "Boundary Lane", "title_verified": True,
        },
        customer_id=customer.customer_id, db=db_session,
    )
    ltv_over_ceiling = next(r for r in over_ceiling.rule_results if r.rule_name == "maximum_ltv")
    assert not ltv_over_ceiling.passed


# --------------------------------------------------------------------- #
# E. Duplicate / idempotency cases (19-21)
# --------------------------------------------------------------------- #


def test_duplicate_payment_reference_does_not_double_post(db_session, workflow):
    loan = _disburse_known_good_personal_loan(db_session, workflow)
    first_due = loan.repayment_schedule[0].total_due
    reference = f"DUP-PAY-{loan.loan_id}"

    p1 = PaymentService(db_session).record_payment(
        loan_id=loan.loan_id, amount=first_due, payment_mode="TRANSFER", channel_code="ONLINE",
        reference=reference, actor="TEST",
    )
    p2 = PaymentService(db_session).record_payment(
        loan_id=loan.loan_id, amount=first_due, payment_mode="TRANSFER", channel_code="ONLINE",
        reference=reference, actor="TEST",
    )
    assert p2.payment_id == p1.payment_id
    assert len(PaymentRepository(db_session).list_by_loan(loan.loan_id)) == 1


def test_duplicate_disbursement_call_is_idempotent_not_double_disbursed(db_session, workflow):
    loan1 = _disburse_known_good_personal_loan(db_session, workflow)
    loan2 = DisbursementService(db_session).disburse(
        application_number=loan1.application.application_number,
        disbursement_account_id=loan1.disbursement_account_id, channel_code="BRANCH", actor="TEST",
    )
    assert loan2.loan_id == loan1.loan_id
    assert db_session.query(Loan).filter(Loan.application_id == loan1.application_id).count() == 1


def test_chat_layer_catches_rapid_duplicate_submission_within_window(db_session):
    settings = get_settings()
    session_id = str(uuid.uuid4())
    session_store.get_or_create(db_session, session_id, "test system prompt")
    execute_tool(
        "lookup_customer", {"customer_number": "CUS-0000001"},
        db=db_session, settings=settings, session_id=session_id,
    )

    args = {
        "customer_number": "CUS-0000001", "requested_amount": 15_000, "requested_tenure_months": 18,
        "credit_score": 710, "other_monthly_obligations": 0,
    }
    first = execute_tool("submit_personal_loan_application", dict(args), db=db_session, settings=settings, session_id=session_id)
    second = execute_tool("submit_personal_loan_application", dict(args), db=db_session, settings=settings, session_id=session_id)

    assert "error" not in first and "error" not in second
    assert second.get("idempotent_replay") is True or second.get("existing_offer_found") is True
    assert second["application_number"] == first["application_number"]


# --------------------------------------------------------------------- #
# F. Illegal state-transition cases (22-24)
# --------------------------------------------------------------------- #


def test_cannot_withdraw_an_already_disbursed_application(db_session, workflow):
    loan = _disburse_known_good_personal_loan(db_session, workflow)
    with pytest.raises(InvalidStateTransition):
        workflow.withdraw_application(application_number=loan.application.application_number, actor="TEST")


def test_cannot_accept_offer_while_still_pending_review(db_session, workflow):
    # principal large enough that the back-solved income for a 0.60 FOIR
    # still clears MIN_MONTHLY_INCOME=15,000 — a smaller principal here
    # back-solves to an income that fails the income-floor rule instead,
    # which DECLINEs regardless of FOIR band (any failed rule -> DECLINE).
    principal, tenure, rate = 500_000, 36, 14.0
    emi = calculate_emi(principal, rate, tenure)
    income = emi / 0.60  # between AUTO_APPROVE_MAX_FOIR=0.50 and REFER_MAX_FOIR=0.65 -> PENDING_REVIEW
    customer = _make_individual_customer(db_session, monthly_income=income, employment_years=4)

    outcome = workflow.submit_application(
        customer_id=customer.customer_id, product_code="PERSONAL_LOAN", actor="TEST",
        raw_application={"requested_amount": principal, "requested_tenure_months": tenure, "credit_score": 800, "other_monthly_obligations": 0},
    )
    assert outcome.application.status == "PENDING_REVIEW"
    with pytest.raises(CreditEngineError, match="under manual review"):
        OfferService(db_session).accept(application_number=outcome.application.application_number, actor="TEST")


def test_cannot_record_payment_against_a_closed_loan(db_session, workflow):
    loan = _disburse_known_good_personal_loan(db_session, workflow)
    PaymentService(db_session).request_foreclosure(
        loan_id=loan.loan_id, channel_code="BRANCH", reference=f"FORECLOSE-{loan.loan_id}", actor="TEST",
    )
    assert loan.loan_status == "CLOSED"
    with pytest.raises(CreditEngineError):
        PaymentService(db_session).record_payment(
            loan_id=loan.loan_id, amount=100, payment_mode="TRANSFER", channel_code="ONLINE",
            reference=f"AFTER-CLOSE-{loan.loan_id}", actor="TEST",
        )


# --------------------------------------------------------------------- #
# G. Confirmed-defect regression probes (25-28)
#
# Each of these documents a finding from the code review and encodes the
# CORRECT behavior as the assertion — so it fails today (xfail, strict=
# False) against the actual bug, and turns into an unmissable XPASS the
# day the underlying code is fixed, at which point the marker should be
# deleted and the test promoted to a normal regression test.
# --------------------------------------------------------------------- #


@pytest.mark.xfail(
    reason="Review finding F1: zero verified income makes calculate_foir() raise inside "
    "compute_financials(), caught by plugin.process()'s broad except and reported as a generic "
    "'Unexpected error', instead of the income-floor rule declining the application normally.",
    strict=False,
)
def test_zero_verified_income_should_decline_cleanly_not_crash(db_session):
    customer = _make_individual_customer(db_session, monthly_income=None, employment_years=3)
    result = route(
        "PERSONAL_LOAN",
        {"requested_amount": 50_000, "requested_tenure_months": 24, "credit_score": 700, "other_monthly_obligations": 0},
        customer_id=customer.customer_id, db=db_session,
    )
    assert result.is_valid, "a business decline must not be reported as an invalid application"
    assert result.decision == DecisionOutcome.DECLINE
    assert result.financial is not None
    assert "income" in (result.rationale or "").lower()


@pytest.mark.xfail(
    reason="Review finding F1: an ENTITY customer (no personal income record) hits the same "
    "zero-income crash via the customer-type short-circuit path in evaluate_rules().",
    strict=False,
)
def test_entity_customer_on_personal_loan_should_decline_cleanly_not_crash(db_session):
    customer = _make_entity_customer(db_session)
    result = route(
        "PERSONAL_LOAN",
        {"requested_amount": 50_000, "requested_tenure_months": 24, "credit_score": 700, "other_monthly_obligations": 0},
        customer_id=customer.customer_id, db=db_session,
    )
    assert result.is_valid
    assert result.decision == DecisionOutcome.DECLINE
    assert any(not r.passed and r.rule_name == "individual_customer_only" for r in result.rule_results)


@pytest.mark.xfail(
    reason="Review finding F5: GET /products doesn't filter out a None row when a configured "
    "product code has no matching active master.products row, so FastAPI response validation "
    "500s instead of returning a clean list.",
    strict=False,
)
def test_products_endpoint_survives_a_missing_product_row(client, db_session):
    db_session.query(Product).filter(Product.product_code == "AUTO_LOAN").update({"is_active": False})
    db_session.flush()
    resp = client.get("/products")
    assert resp.status_code == 200


@pytest.mark.xfail(
    reason="Review finding F2: OfferService.accept() only excludes PENDING_REVIEW instead of "
    "positively requiring FINAL_APPROVED, so an offer can be accepted against a non-approved "
    "(e.g. EXPIRED) application.",
    strict=False,
)
def test_accepted_offer_requires_application_still_final_approved(db_session):
    product = ProductRepository(db_session).get_by_code("PERSONAL_LOAN")
    application = ApplicationRepository(db_session).create(
        customer_id=1, product_id=product.product_id, requested_amount=10_000,
        requested_tenure_months=12, application_payload={},
        expires_at=dt.datetime.utcnow() + dt.timedelta(days=30),
    )
    application.status = "EXPIRED"  # directly simulates F2's trigger condition
    pricing = PricingResult(priced_rate_pct=14.0, emi_at_priced_rate=900.0, processing_fee=100.0)
    OfferRepository(db_session).create(
        application_id=application.application_id, offered_amount=10_000, tenure_months=12,
        pricing=pricing, validity_days=15,
    )
    db_session.flush()

    with pytest.raises(CreditEngineError):
        OfferService(db_session).accept(application_number=application.application_number, actor="TEST")


# --------------------------------------------------------------------- #
# H. Cross-cutting failure / authorization cases (29-30)
# --------------------------------------------------------------------- #


def test_disbursement_blocked_when_kyc_verified_status_changes_after_approval(db_session, workflow):
    """KYC was VERIFIED at submission (so the application legitimately
    reached FINAL_APPROVED) but is revoked before disbursement — the
    independent, decision-overriding KYC check in DisbursementService
    must still block it.
    """
    customer = _make_individual_customer(db_session, monthly_income=150_000, employment_years=5)
    account = _make_deposit_account(db_session, customer.customer_id)

    outcome = workflow.submit_application(
        customer_id=customer.customer_id, product_code="PERSONAL_LOAN", actor="TEST",
        raw_application={"requested_amount": 50_000, "requested_tenure_months": 24, "credit_score": 820, "other_monthly_obligations": 0},
    )
    assert outcome.application.status == "FINAL_APPROVED"
    OfferService(db_session).accept(application_number=outcome.application.application_number, actor="TEST")

    kyc = customer.kyc_records[0]
    kyc.kyc_status = "PENDING"
    db_session.flush()

    with pytest.raises(InsufficientFundsOrFrozenAccount):
        DisbursementService(db_session).disburse(
            application_number=outcome.application.application_number,
            disbursement_account_id=account.account_id, channel_code="BRANCH", actor="TEST",
        )


def test_chat_tool_denies_accept_offer_for_a_different_customers_application(db_session):
    settings = get_settings()
    owner = _make_individual_customer(db_session, monthly_income=150_000, employment_years=5)
    stranger = _make_individual_customer(db_session, monthly_income=50_000, employment_years=2)
    workflow = WorkflowService(db_session, application_expiry_days=30, offer_validity_days=15)

    outcome = workflow.submit_application(
        customer_id=owner.customer_id, product_code="PERSONAL_LOAN", actor="TEST",
        raw_application={"requested_amount": 40_000, "requested_tenure_months": 24, "credit_score": 800, "other_monthly_obligations": 0},
    )
    assert outcome.application.status == "FINAL_APPROVED"

    session_id = str(uuid.uuid4())
    session_store.get_or_create(db_session, session_id, "test system prompt")
    lookup = execute_tool(
        "lookup_customer", {"customer_number": stranger.customer_number},
        db=db_session, settings=settings, session_id=session_id,
    )
    assert "error" not in lookup

    result = execute_tool(
        "accept_offer", {"application_number": outcome.application.application_number},
        db=db_session, settings=settings, session_id=session_id,
    )
    assert "error" in result
