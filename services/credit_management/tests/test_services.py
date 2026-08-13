"""Service-layer tests: persistence, state transitions, idempotency, and
the full submit -> refer -> review -> offer -> disburse -> pay lifecycle.
"""
import datetime as dt

import pytest

from app.core_engine.dto import PricingResult
from app.core_engine.exceptions import CreditEngineError, InvalidStateTransition, UnknownProductCode
from app.repositories.application_repository import ApplicationRepository
from app.repositories.customer_repository import CustomerRepository
from app.repositories.offer_repository import OfferRepository
from app.repositories.product_repository import ProductRepository
from app.repositories.review_repository import ReviewRepository
from app.services.disbursement_service import DisbursementService
from app.services.human_review_service import HumanReviewService
from app.services.offer_service import OfferService
from app.services.payment_service import PaymentService
from app.services.workflow_service import WorkflowService


@pytest.fixture
def workflow(db_session):
    return WorkflowService(db_session, application_expiry_days=30, offer_validity_days=15)


def test_submit_unknown_product_raises(workflow):
    with pytest.raises(UnknownProductCode):
        workflow.submit_application(customer_id=1, product_code="CREDIT_CARD", actor="TEST", raw_application={})


def test_submit_invalid_input_lands_in_rejected_state(workflow):
    outcome = workflow.submit_application(
        customer_id=1, product_code="PERSONAL_LOAN", actor="TEST", raw_application={"requested_amount": -5}
    )
    assert outcome.application.status == "REJECTED_INVALID_INPUT"
    assert outcome.application.rejection_reason


def test_referred_application_gets_a_prospective_offer_at_submit_time(db_session, workflow):
    outcome = workflow.submit_application(
        customer_id=1, product_code="PERSONAL_LOAN", actor="TEST",
        raw_application={
            "requested_amount": 30_000, "requested_tenure_months": 24, "credit_score": 780,
            "other_monthly_obligations": 0,
        },
    )
    if outcome.application.status == "PENDING_REVIEW":
        offer = OfferRepository(db_session).get_active_for_application(outcome.application.application_id)
        review = ReviewRepository(db_session).get_pending_for_application(outcome.application.application_id)
        assert offer is not None
        assert review is not None


def test_full_lifecycle_submit_review_accept_disburse_pay(db_session, workflow):
    customer = CustomerRepository(db_session).get_by_customer_number("CUS-0000001")
    account = customer.accounts[0]
    balance_before = account.ledger_balance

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
    loan = DisbursementService(db_session).disburse(
        application_number=application.application_number, disbursement_account_id=account.account_id,
        channel_code="BRANCH", actor="TEST",
    )
    assert loan.outstanding_principal == 6_000.0
    assert len(loan.repayment_schedule) == 6
    assert round(sum(i.principal_due for i in loan.repayment_schedule), 2) == 6_000.0

    db_session.refresh(account)
    assert round(account.ledger_balance - balance_before, 2) == 6_000.0

    # idempotent redisbursement returns the same loan, doesn't double-post
    loan_again = DisbursementService(db_session).disburse(
        application_number=application.application_number, disbursement_account_id=account.account_id,
        channel_code="BRANCH", actor="TEST",
    )
    assert loan_again.loan_id == loan.loan_id

    first_installment = loan.repayment_schedule[0]
    payment = PaymentService(db_session).record_payment(
        loan_id=loan.loan_id, amount=first_installment.total_due, payment_mode="TRANSFER",
        channel_code="ONLINE", reference=f"TEST-PAY-{loan.loan_id}", actor="TEST",
    )
    assert payment.amount_paid == first_installment.total_due
    assert loan.outstanding_principal == pytest.approx(6_000.0 - first_installment.principal_due, abs=0.01)

    # idempotent retry with the same reference doesn't post twice
    payment_again = PaymentService(db_session).record_payment(
        loan_id=loan.loan_id, amount=first_installment.total_due, payment_mode="TRANSFER",
        channel_code="ONLINE", reference=f"TEST-PAY-{loan.loan_id}", actor="TEST",
    )
    assert payment_again.payment_id == payment.payment_id


def test_disburse_before_approval_is_blocked(db_session, workflow):
    outcome = workflow.submit_application(
        customer_id=1, product_code="PERSONAL_LOAN", actor="TEST",
        raw_application={"requested_amount": 50_000_000, "requested_tenure_months": 60, "credit_score": 900},
    )
    assert outcome.application.status == "FINAL_DECLINED"
    with pytest.raises((InvalidStateTransition, CreditEngineError)):
        DisbursementService(db_session).disburse(
            application_number=outcome.application.application_number, disbursement_account_id=1,
            channel_code="BRANCH", actor="TEST",
        )


def _disburse_personal_loan(db_session, workflow):
    """Same deterministic terms as test_full_lifecycle_submit_review_accept_disburse_pay
    (known to reach FINAL_APPROVED for CUS-0000001's seeded financials) — a
    6-installment, 6-month loan is enough to exercise multi-installment
    payment allocation without depending on FOIR specifics.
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


def test_partial_payment_reduces_principal_by_proportional_share_only(db_session, workflow):
    """A1 regression test: previously a payment of ANY size reduced
    outstanding_principal by the installment's full principal_due — paying
    Rs.1 against a Rs.50,000 installment used to wipe out the full
    principal_due while the installment stayed PENDING forever.
    """
    loan = _disburse_personal_loan(db_session, workflow)
    first = loan.repayment_schedule[0]
    half = round(first.total_due / 2, 2)
    starting_principal = loan.outstanding_principal

    payment = PaymentService(db_session).record_payment(
        loan_id=loan.loan_id, amount=half, payment_mode="TRANSFER", channel_code="ONLINE",
        reference=f"PARTIAL-{loan.loan_id}", actor="TEST",
    )

    assert payment.amount_paid == half
    expected_reduction = half * (first.principal_due / first.total_due)
    assert loan.outstanding_principal == pytest.approx(starting_principal - expected_reduction, abs=0.01)
    assert loan.outstanding_principal > starting_principal - first.principal_due  # not the old, wrong full reduction
    assert first.status == "PENDING"  # not fully covered by this one partial payment


def test_two_partial_payments_together_close_the_installment(db_session, workflow):
    loan = _disburse_personal_loan(db_session, workflow)
    first = loan.repayment_schedule[0]
    half = round(first.total_due / 2, 2)
    starting_principal = loan.outstanding_principal

    PaymentService(db_session).record_payment(
        loan_id=loan.loan_id, amount=half, payment_mode="TRANSFER", channel_code="ONLINE",
        reference=f"PARTIAL-A-{loan.loan_id}", actor="TEST",
    )
    PaymentService(db_session).record_payment(
        loan_id=loan.loan_id, amount=first.total_due - half, payment_mode="TRANSFER", channel_code="ONLINE",
        reference=f"PARTIAL-B-{loan.loan_id}", actor="TEST",
    )

    assert first.status == "PAID"
    assert loan.outstanding_principal == pytest.approx(starting_principal - first.principal_due, abs=0.01)


def test_overpayment_spans_multiple_installments(db_session, workflow):
    loan = _disburse_personal_loan(db_session, workflow)
    first, second = loan.repayment_schedule[0], loan.repayment_schedule[1]
    starting_principal = loan.outstanding_principal
    combined = round(first.total_due + second.total_due, 2)

    PaymentService(db_session).record_payment(
        loan_id=loan.loan_id, amount=combined, payment_mode="TRANSFER", channel_code="ONLINE",
        reference=f"OVERPAY-{loan.loan_id}", actor="TEST",
    )

    assert first.status == "PAID"
    assert second.status == "PAID"
    assert loan.outstanding_principal == pytest.approx(
        starting_principal - first.principal_due - second.principal_due, abs=0.01
    )


def test_accept_offer_blocked_while_pending_review(db_session):
    """A2 regression test: an offer created for a REFER decision must not
    be acceptable before a human reviewer has decided — accepting early
    used to leave HumanReviewService.resolve() unable to find it (approve)
    or unable to clean it up (decline).
    """
    product = ProductRepository(db_session).get_by_code("PERSONAL_LOAN")
    application = ApplicationRepository(db_session).create(
        customer_id=1, product_id=product.product_id, requested_amount=10_000,
        requested_tenure_months=12, application_payload={}, expires_at=dt.datetime.utcnow() + dt.timedelta(days=30),
    )
    application.status = "PENDING_REVIEW"
    pricing = PricingResult(priced_rate_pct=14.0, emi_at_priced_rate=900.0, processing_fee=100.0)
    OfferRepository(db_session).create(
        application_id=application.application_id, offered_amount=10_000, tenure_months=12,
        pricing=pricing, validity_days=15,
    )
    db_session.flush()

    with pytest.raises(CreditEngineError, match="under manual review"):
        OfferService(db_session).accept(application_number=application.application_number, actor="TEST")
