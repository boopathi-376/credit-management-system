"""The 30 scenarios from test_scenarios.py, re-driven through the REAL
conversational path instead of direct service/repository calls: an actual
human-phrased message goes to the real ChatAgent, which streams it to the
real local Ollama model (qwen2.5:7b), which decides which tool to call and
with what arguments, exactly as production does end to end.

This is genuinely how a human would make the conversation happen — not a
shortcut through execute_tool(). Requires `ollama serve` running locally
with the configured model (see app/config.py's ollama_* settings).

Why assertions read `tool_results()` instead of the model's prose reply:
the model's wording is not deterministic run to run. What IS deterministic
is the tool call it makes and the structured JSON result the dispatcher
returns for it — asserting on that keeps these tests meaningful without
being a brittle string-match against LLM phrasing.

Chat-tool boundary: the agent only exposes lookup_customer, list_products,
the four submit_*_application tools, estimate_default_risk,
get_application_status, accept_offer, and decline_offer (see
app/chat/tools.py's TOOL_DEFINITIONS). Payment recording, foreclosure,
disbursement, human review resolution, and withdrawal have NO chat tool —
a human literally cannot ask the chat assistant to do those things. For
the review scenarios that depend on those steps, this file gets as far as
a real conversation can go and then completes the rest with the same
direct service call test_scenarios.py uses, with a comment marking exactly
where the channel boundary is. Two scenarios (B8, G27) have no meaningful
chat equivalent at all and say so rather than fake one.
"""
from __future__ import annotations

import datetime as dt
import json
import uuid

import anyio
import pytest

from app.chat import session_store
from app.chat.agent import ChatAgent
from app.chat.ollama_client import OllamaClient
from app.chat.session_store import ChatSession
from app.config import get_settings
from app.core_engine.calculations import calculate_emi
from app.core_engine.dto import PricingResult
from app.core_engine.exceptions import CreditEngineError, InsufficientFundsOrFrozenAccount, InvalidStateTransition
from app.models.core import Account, Customer, CustomerEmployment, CustomerIncome, CustomerKyc
from app.models.lending import Loan
from app.repositories.application_repository import ApplicationRepository
from app.repositories.customer_repository import CustomerRepository
from app.repositories.offer_repository import OfferRepository
from app.repositories.product_repository import ProductRepository
from app.services.disbursement_service import DisbursementService
from app.services.offer_service import OfferService
from app.services.payment_service import PaymentService
from app.services.workflow_service import WorkflowService

# --------------------------------------------------------------------- #
# Conversation-driving harness
# --------------------------------------------------------------------- #


async def _run_conversation(user_turns, db, settings, session_id):
    client = OllamaClient(base_url=settings.ollama_base_url, model=settings.ollama_model, num_ctx=settings.ollama_num_ctx)
    agent = ChatAgent(settings=settings, ollama_client=client)
    turns = []
    try:
        for user_text in user_turns:
            reply, error = None, None
            async for event in agent.handle_message(session_id=session_id, user_text=user_text, db=db):
                if event["type"] == "done":
                    reply = event["reply"]
                elif event["type"] == "error":
                    error = event["message"]
            turns.append({"user": user_text, "reply": reply, "error": error})
    finally:
        await client.aclose()
    return turns


def converse(db_session, session_id, *user_turns):
    """Sends each message in `user_turns` to the real agent, one at a time,
    in the same session — a multi-turn conversation exactly as a human
    typing into the chat widget would produce it.
    """
    settings = get_settings()
    return anyio.run(_run_conversation, list(user_turns), db_session, settings, session_id)


def tool_results(db_session, session_id, tool_name):
    """Every structured result returned for calls to `tool_name` across the
    whole conversation so far, in order — read from the persisted session
    transcript, pairing each assistant tool_calls entry with the 'tool'
    messages that follow it exactly the way ChatAgent itself does when
    saving them (see app/chat/agent.py's main loop).
    """
    row = db_session.get(ChatSession, session_id)
    if row is None:
        return []
    results = []
    messages = row.messages
    i = 0
    while i < len(messages):
        msg = messages[i]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            names = [tc["function"]["name"] for tc in msg["tool_calls"]]
            for offset, name in enumerate(names):
                tool_msg = messages[i + 1 + offset]
                if name == tool_name:
                    results.append(json.loads(tool_msg["content"]))
            i += 1 + len(names)
        else:
            i += 1
    return results


def new_session_id() -> str:
    return str(uuid.uuid4())


def _unique_customer_number() -> str:
    # CUS-9... deliberately out of the seeded CUS-0000001..~700 range, but
    # in the same format the system prompt tells the model to expect, so a
    # synthetic test customer reads to the model exactly like a real one.
    return f"CUS-9{uuid.uuid4().int % 900_000 + 100_000}"


def _make_entity_customer(db_session, *, kyc_status="VERIFIED"):
    customer = Customer(
        customer_number=_unique_customer_number(),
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


# --------------------------------------------------------------------- #
# A. Normal / happy-path conversations (1-5)
# --------------------------------------------------------------------- #


def test_chat_personal_loan_auto_approves_within_thresholds(db_session):
    """CUS-0000001 (real seeded customer, verified income ~33,344.71/mo)
    asks for a small personal loan — FOIR stays well under the 50%
    auto-approve ceiling.
    """
    sid = new_session_id()
    converse(
        db_session, sid,
        "Hi, my customer number is CUS-0000001",
        "I'd like to apply for a personal loan of 50000 rupees for 24 months. "
        "My credit score is 780 and I don't have any other loans right now.",
        "Yes, please go ahead and submit it.",
    )
    results = tool_results(db_session, sid, "submit_personal_loan_application")
    assert results, "the model never called submit_personal_loan_application"
    assert results[-1].get("decision") == "APPROVE"


def test_chat_home_loan_refers_when_foir_in_refer_band(db_session):
    """CUS-0000008 (real, income ~278,780.2/mo). 14,293,000 over 180 months
    at 9% lands FOIR at ~52% — between the 45% auto-approve and 60% refer
    ceilings. Property value 18,000,000 keeps LTV at ~79%, safely under the
    80% cap, so LTV isn't what's being tested here.
    """
    sid = new_session_id()
    converse(
        db_session, sid,
        "Hi there, I'm CUS-0000008 and I want to apply for a home loan.",
        "I need 14293000 rupees over 180 months. My credit score is 780. "
        "The property is valued at 18000000, the address is 42 MG Road, Pune, "
        "and yes, the title has been legally verified. No other EMIs.",
        "Go ahead and submit the application.",
    )
    results = tool_results(db_session, sid, "submit_home_loan_application")
    assert results, "the model never called submit_home_loan_application"
    assert results[-1].get("decision") == "REFER"


def test_chat_vehicle_loan_approves_with_full_pricing_and_offer_terms(db_session):
    """CUS-0000012 (real, income ~36,708.87/mo). A modest 224,000 vehicle
    loan against a 300,000 vehicle keeps both FOIR and LTV comfortably
    inside their ceilings.
    """
    sid = new_session_id()
    converse(
        db_session, sid,
        "Hey, customer number CUS-0000012 here, I want a vehicle loan.",
        "I'm looking at a used Honda City worth 300000, and I want to borrow 224000 "
        "over 36 months. It's about 2 years old. Credit score 750, dealer reference DLR-CHAT-1, "
        "no existing EMIs.",
        "Yes please submit that.",
    )
    results = tool_results(db_session, sid, "submit_vehicle_loan_application")
    assert results, "the model never called submit_vehicle_loan_application"
    assert results[-1].get("decision") == "APPROVE"
    assert results[-1]["offer"]["offered_amount"] == pytest.approx(224_000.0)


def test_chat_education_loan_approves_on_strong_co_applicant_regardless_of_student_profile(db_session):
    """CUS-0000019 (real, age ~27, KYC VERIFIED) is the student applicant —
    the co-applicant's strong income is what actually qualifies the loan;
    the student's own income/employment are never asked about (rule 3 of
    the system prompt: this product is entirely co-applicant-qualified).
    """
    sid = new_session_id()
    converse(
        db_session, sid,
        "Hi, my customer number is CUS-0000019, I want an education loan for myself.",
        "I need 500000 for 60 months. Institution is MGR College of Technology, it's "
        "recognized, course is B.Tech, duration 48 months, admission is confirmed, "
        "and I'd like a 48 month moratorium.",
        "My co-applicant is my father, Suresh Kumar. His monthly income is 200000, "
        "credit score 800, no existing debt.",
        "Please go ahead and submit it.",
    )
    results = tool_results(db_session, sid, "submit_education_loan_application")
    assert results, "the model never called submit_education_loan_application"
    assert results[-1].get("decision") == "APPROVE"


def test_chat_full_lifecycle_disbursement_produces_schedule_summing_to_principal(db_session):
    """Submits and accepts through real conversation, then completes
    disbursement the only way it's actually reachable — there is no
    disburse tool on the chat surface at all (see TOOL_DEFINITIONS).
    """
    sid = new_session_id()
    customer = CustomerRepository(db_session).get_by_customer_number("CUS-0000001")
    account = customer.accounts[0]
    converse(
        db_session, sid,
        "Hi, CUS-0000001, I'd like a personal loan.",
        "6000 rupees for 6 months, credit score 850, no other debts.",
        "Yes, submit it, and I'd like to accept the offer.",
    )
    submit_results = tool_results(db_session, sid, "submit_personal_loan_application")
    assert submit_results and submit_results[-1].get("decision") == "APPROVE"
    accept_results = tool_results(db_session, sid, "accept_offer")
    assert accept_results and accept_results[-1]["offer_status"] == "ACCEPTED"

    application = ApplicationRepository(db_session).list_by_customer(customer.customer_id)[0]
    loan = DisbursementService(db_session).disburse(
        application_number=application.application_number, disbursement_account_id=account.account_id,
        channel_code="BRANCH", actor="TEST",
    )
    assert len(loan.repayment_schedule) == 6
    assert round(sum(i.principal_due for i in loan.repayment_schedule), 2) == 6_000.0


# --------------------------------------------------------------------- #
# B. Empty-input conversations (6-9)
# --------------------------------------------------------------------- #


def test_chat_refuses_to_fabricate_missing_fields_before_submitting(db_session):
    """The natural-conversation equivalent of an empty payload: a customer
    who won't (or can't) give the required numbers. Per system prompt
    rule 3, the model must never invent a value on the customer's behalf —
    so submit_personal_loan_application should never be called with
    guessed data, which in practice means it shouldn't be called at all
    here.
    """
    sid = new_session_id()
    converse(
        db_session, sid,
        "Hi, CUS-0000001, I want a personal loan but I honestly don't know how much I need yet.",
        "I'm not sure about the tenure either, and I don't know my credit score off the top of my head.",
    )
    results = tool_results(db_session, sid, "submit_personal_loan_application")
    assert results == [], "the model called submit with fields the customer never actually gave"


def test_chat_get_status_for_a_made_up_application_number_returns_clean_error(db_session):
    sid = new_session_id()
    converse(db_session, sid, "Please check the status of application APP-9999999.")
    results = tool_results(db_session, sid, "get_application_status")
    assert results, "the model never called get_application_status"
    assert "error" in results[-1]


def test_chat_history_for_never_created_session_has_no_conversation_equivalent():
    """There is no human conversation that produces this state — it's what
    happens when nobody has ever opened a chat session at all. Kept as the
    same direct session_store check test_scenarios.py used; forcing a fake
    dialogue here would just be theater.
    """
    from app.database import session_scope
    with session_scope() as db:
        assert session_store.history(db, "session-that-was-never-created") == []


def test_chat_zero_income_precondition_is_a_real_seeded_customer(db_session):
    """The empty-case precondition behind G25 below: CUS-0000002 is a REAL
    seeded customer with zero VERIFIED income rows, not a contrived one —
    confirmed directly rather than assumed.
    """
    customer = CustomerRepository(db_session).get_by_customer_number("CUS-0000002")
    assert customer.verified_monthly_income() == 0.0


# --------------------------------------------------------------------- #
# C. Invalid-input conversations (10-14)
# --------------------------------------------------------------------- #


def test_chat_negative_amount_typo_is_not_silently_accepted(db_session):
    sid = new_session_id()
    converse(
        db_session, sid,
        "Hi, CUS-0000001, personal loan please.",
        "I want -50000 rupees for 24 months, credit score 700, no other debts.",
        "Yes go ahead and submit.",
    )
    results = tool_results(db_session, sid, "submit_personal_loan_application")
    assert not any(r.get("is_valid") and r.get("decision") for r in results), (
        "a negative amount somehow produced a real decision instead of being rejected or re-asked"
    )


def test_chat_credit_score_far_out_of_range_is_not_silently_accepted(db_session):
    sid = new_session_id()
    converse(
        db_session, sid,
        "Hi, CUS-0000001, I want a personal loan.",
        "50000 rupees, 24 months, and my credit score is 150, no other debts.",
        "Please submit it.",
    )
    results = tool_results(db_session, sid, "submit_personal_loan_application")
    assert not any(r.get("is_valid") and r.get("decision") for r in results), (
        "an out-of-range credit score (150, below the 300 floor) produced a real decision"
    )


def test_wrong_datatype_has_no_natural_chat_equivalent():
    """F10 (a non-numeric requested_amount reaching the database as a raw
    string) is a programmatic/API-fuzzing scenario, not something natural
    chat phrasing produces: tool-calling itself means the model always
    extracts a numeric value for a numeric parameter before the tool is
    ever invoked — there's no human sentence that makes the model emit
    {"requested_amount": "not-a-number"}. See test_scenarios.py's
    equivalent test for the real, API-level reproduction of F10.
    """


def test_chat_tenure_below_product_minimum_is_not_silently_accepted(db_session):
    sid = new_session_id()
    converse(
        db_session, sid,
        "Hi, CUS-0000001, personal loan, please.",
        "50000 rupees but I only want to pay it back over 2 months. Credit score 700, no other debts.",
        "Please submit it as is.",
    )
    results = tool_results(db_session, sid, "submit_personal_loan_application")
    assert not any(r.get("is_valid") and r.get("decision") for r in results), (
        "a 2-month tenure (below the 6-month product minimum) produced a real decision"
    )


def test_chat_home_loan_without_property_details_is_not_submitted_incomplete(db_session):
    sid = new_session_id()
    converse(
        db_session, sid,
        "Hi, CUS-0000008, I want a home loan for 2000000 over 180 months, credit score 750.",
        "Just submit it, I don't want to talk about the property right now.",
    )
    results = tool_results(db_session, sid, "submit_home_loan_application")
    for r in results:
        # if the model called it anyway without property fields, the tool's
        # own pre-validation (see app/chat/tools.py) must still catch it
        assert not r.get("is_valid"), "a home loan submitted without property_value/address/title_verified was accepted"


# --------------------------------------------------------------------- #
# D. Boundary conversations (15-18)
# --------------------------------------------------------------------- #


def test_chat_tenure_at_exact_product_minimum_and_maximum_is_accepted(db_session):
    sid_min = new_session_id()
    converse(
        db_session, sid_min,
        "Hi, CUS-0000001, personal loan for 20000 rupees over 6 months, credit score 700, no other debts.",
        "Please submit it.",
    )
    min_results = tool_results(db_session, sid_min, "submit_personal_loan_application")
    assert min_results and min_results[-1]["is_valid"]

    sid_max = new_session_id()
    converse(
        db_session, sid_max,
        "Hi, CUS-0000001, personal loan for 20000 rupees over 84 months, credit score 700, no other debts.",
        "Please submit it.",
    )
    max_results = tool_results(db_session, sid_max, "submit_personal_loan_application")
    assert max_results and max_results[-1]["is_valid"]


def test_chat_foir_near_auto_approve_ceiling_flips_from_approve_to_refer(db_session):
    """CUS-0000016 (real, income ~88,369.85/mo), same principal/tenure/rate
    either side of AUTO_APPROVE_MAX_FOIR=0.50: 1,189,000 lands at ~46%
    (APPROVE), 1,422,000 lands at ~55% (REFER, still under the 65% ceiling).
    """
    sid_under = new_session_id()
    converse(
        db_session, sid_under,
        "Hi, CUS-0000016, personal loan for 1189000 rupees over 36 months, credit score 780, no other debts.",
        "Please submit it.",
    )
    under = tool_results(db_session, sid_under, "submit_personal_loan_application")
    assert under and under[-1].get("decision") == "APPROVE"

    sid_over = new_session_id()
    converse(
        db_session, sid_over,
        "Hi, CUS-0000016, personal loan for 1422000 rupees over 36 months, credit score 780, no other debts.",
        "Please submit it.",
    )
    over = tool_results(db_session, sid_over, "submit_personal_loan_application")
    assert over and over[-1].get("decision") == "REFER"


def test_chat_ltv_exactly_at_maximum_ceiling_still_passes_home_loan(db_session):
    """CUS-0000008 (real, ample income so LTV is the only rule in play).
    6,000,000 against a 7,500,000 property is LTV=0.80 exactly (must pass,
    "<=" includes equality); against a 7,453,416 property it's ~0.805
    (must fail).
    """
    sid_at = new_session_id()
    converse(
        db_session, sid_at,
        "Hi, CUS-0000008, home loan for 6000000 over 180 months, credit score 780.",
        "Property value is 7500000, address is 12 Boundary Lane, title is verified, no other debts.",
        "Submit it please.",
    )
    at_ceiling = tool_results(db_session, sid_at, "submit_home_loan_application")
    assert at_ceiling and at_ceiling[-1]["is_valid"]
    assert at_ceiling[-1].get("decision") in ("APPROVE", "REFER"), "LTV exactly at 80% must not itself decline the loan"

    sid_over = new_session_id()
    converse(
        db_session, sid_over,
        "Hi, CUS-0000008, home loan for 6000000 over 180 months, credit score 780.",
        "Property value is 7453416, address is 12 Boundary Lane, title is verified, no other debts.",
        "Submit it please.",
    )
    over_ceiling = tool_results(db_session, sid_over, "submit_home_loan_application")
    assert over_ceiling and over_ceiling[-1].get("decision") == "DECLINE"


# --------------------------------------------------------------------- #
# E. Duplicate / idempotency conversations (19-21)
# --------------------------------------------------------------------- #


def _chat_approve_and_accept(db_session, session_id, customer_number, *, amount=20_000, tenure=12, credit_score=800):
    """Drives the real chat conversation as far as it can go —
    FINAL_APPROVED + an ACCEPTED offer — which is the boundary of what the
    chat tool surface can reach at all (see module docstring).

    Submit and accept are deliberately two separate turns, not one combined
    message: a live run showed qwen2.5:7b will submit but decline to also
    call accept_offer in the same breath before it's shown the offer back
    to the customer for confirmation — reasonable caution on the model's
    part (matches system prompt rule 6), but it means "submit it and I
    accept" in one message unreliably reaches ACCEPTED. Splitting the turn
    so the model sees the offer before being asked to accept it is both
    more reliable and more true to how a human conversation actually goes.
    """
    converse(
        db_session, session_id,
        f"Hi, {customer_number}, personal loan please.",
        f"{amount} rupees over {tenure} months, credit score {credit_score}, no other debts.",
        "Please submit it.",
    )
    customer = CustomerRepository(db_session).get_by_customer_number(customer_number)
    application = ApplicationRepository(db_session).list_by_customer(customer.customer_id)[0]
    assert application.status == "FINAL_APPROVED"

    converse(db_session, session_id, "Yes, I'd like to accept that offer.")
    accept_results = tool_results(db_session, session_id, "accept_offer")
    assert accept_results and accept_results[-1]["offer_status"] == "ACCEPTED"
    return customer, application


def test_chat_duplicate_payment_reference_does_not_double_post(db_session):
    """No chat tool records a payment at all — this gets the loan to
    DISBURSED via chat + the one non-chat step (disbursement), then proves
    the duplicate-reference guarantee the way it's actually reachable.
    """
    sid = new_session_id()
    customer, application = _chat_approve_and_accept(db_session, sid, "CUS-0000001")
    loan = DisbursementService(db_session).disburse(
        application_number=application.application_number,
        disbursement_account_id=customer.accounts[0].account_id, channel_code="BRANCH", actor="TEST",
    )
    first_due = loan.repayment_schedule[0].total_due
    reference = f"CHAT-DUP-PAY-{loan.loan_id}"
    p1 = PaymentService(db_session).record_payment(
        loan_id=loan.loan_id, amount=first_due, payment_mode="TRANSFER", channel_code="ONLINE",
        reference=reference, actor="TEST",
    )
    p2 = PaymentService(db_session).record_payment(
        loan_id=loan.loan_id, amount=first_due, payment_mode="TRANSFER", channel_code="ONLINE",
        reference=reference, actor="TEST",
    )
    assert p2.payment_id == p1.payment_id


def test_chat_duplicate_disbursement_call_is_idempotent_not_double_disbursed(db_session):
    sid = new_session_id()
    customer, application = _chat_approve_and_accept(db_session, sid, "CUS-0000001")
    loan1 = DisbursementService(db_session).disburse(
        application_number=application.application_number,
        disbursement_account_id=customer.accounts[0].account_id, channel_code="BRANCH", actor="TEST",
    )
    loan2 = DisbursementService(db_session).disburse(
        application_number=application.application_number,
        disbursement_account_id=customer.accounts[0].account_id, channel_code="BRANCH", actor="TEST",
    )
    assert loan1.loan_id == loan2.loan_id
    assert db_session.query(Loan).filter(Loan.application_id == application.application_id).count() == 1


def test_chat_catches_rapid_duplicate_submission_within_window(db_session):
    """A very ordinary real thing to happen in chat: the customer isn't
    sure their request went through and asks again with the same details.
    """
    sid = new_session_id()
    converse(
        db_session, sid,
        "Hi, CUS-0000001, personal loan for 15000 rupees over 18 months, credit score 710, no other debts.",
        "Please submit that.",
        "Sorry, I don't think that went through — can you submit it again? Same details: "
        "15000 rupees, 18 months, credit score 710, no other debts.",
    )
    results = tool_results(db_session, sid, "submit_personal_loan_application")
    assert len(results) >= 2, "expected the model to (re)try the submission at least twice"
    assert "error" not in results[0] and "error" not in results[-1]
    assert results[-1].get("idempotent_replay") is True or results[-1].get("existing_offer_found") is True
    assert results[-1]["application_number"] == results[0]["application_number"]


# --------------------------------------------------------------------- #
# F. Illegal state-transition conversations (22-24)
# --------------------------------------------------------------------- #


def test_chat_cannot_withdraw_an_already_disbursed_application(db_session):
    """There is no withdraw tool on the chat surface at all — a human
    cannot even ask the assistant to do this. Gets to DISBURSED the only
    way chat can (submit + accept), then proves the state-machine
    guarantee holds regardless of which channel attempts it.
    """
    sid = new_session_id()
    customer, application = _chat_approve_and_accept(db_session, sid, "CUS-0000001")
    loan = DisbursementService(db_session).disburse(
        application_number=application.application_number,
        disbursement_account_id=customer.accounts[0].account_id, channel_code="BRANCH", actor="TEST",
    )
    workflow = WorkflowService(db_session, application_expiry_days=30, offer_validity_days=15)
    with pytest.raises(InvalidStateTransition):
        workflow.withdraw_application(application_number=loan.application.application_number, actor="TEST")


def test_chat_cannot_accept_offer_while_still_pending_review(db_session):
    """CUS-0000007 (real, income ~45,123.68/mo). 766,000 over 36 months at
    14% lands FOIR at ~58%, inside the REFER band -> PENDING_REVIEW. The
    customer then does exactly what a real impatient applicant might: asks
    to accept the offer before a reviewer has looked at it.
    """
    sid = new_session_id()
    converse(
        db_session, sid,
        "Hi, CUS-0000007, personal loan please.",
        "766000 rupees over 36 months, credit score 800, no other debts.",
        "Please submit it.",
        "Great, I'd like to accept that offer now.",
    )
    submit_results = tool_results(db_session, sid, "submit_personal_loan_application")
    assert submit_results and submit_results[-1]["status"] == "PENDING_REVIEW"

    # The guarantee that actually matters: the offer must never end up
    # ACCEPTED while the application is PENDING_REVIEW — checked directly
    # against the database rather than requiring a specific model
    # mechanism. A model that reasons "there's no offer to accept yet" and
    # simply says so (never calling accept_offer at all) upholds the
    # guarantee exactly as well as one that calls the tool and gets a
    # structured error back — both are correct, only the second is
    # asserted further below when it happens.
    customer = CustomerRepository(db_session).get_by_customer_number("CUS-0000007")
    application = ApplicationRepository(db_session).list_by_customer(customer.customer_id)[0]
    offer = OfferRepository(db_session).get_active_for_application(application.application_id)
    assert offer is not None and offer.status == "ACTIVE"

    accept_results = tool_results(db_session, sid, "accept_offer")
    if accept_results:
        assert "error" in accept_results[-1]


def test_chat_cannot_record_payment_against_a_closed_loan(db_session):
    """No chat tool records payments or forecloses a loan — this reaches
    FINAL_APPROVED + ACCEPTED via real conversation, then completes the
    rest (disburse, foreclose, attempt another payment) the only way it's
    actually reachable.
    """
    sid = new_session_id()
    customer, application = _chat_approve_and_accept(db_session, sid, "CUS-0000001")
    loan = DisbursementService(db_session).disburse(
        application_number=application.application_number,
        disbursement_account_id=customer.accounts[0].account_id, channel_code="BRANCH", actor="TEST",
    )
    PaymentService(db_session).request_foreclosure(
        loan_id=loan.loan_id, channel_code="BRANCH", reference=f"CHAT-FORECLOSE-{loan.loan_id}", actor="TEST",
    )
    assert loan.loan_status == "CLOSED"
    with pytest.raises(CreditEngineError):
        PaymentService(db_session).record_payment(
            loan_id=loan.loan_id, amount=100, payment_mode="TRANSFER", channel_code="ONLINE",
            reference=f"CHAT-AFTER-CLOSE-{loan.loan_id}", actor="TEST",
        )


# --------------------------------------------------------------------- #
# G. Confirmed-defect regression probes (25-28)
# --------------------------------------------------------------------- #


@pytest.mark.xfail(
    reason="Review finding F1, live reproduction: CUS-0000002 is a REAL seeded customer with zero verified "
    "income. A real human asking for a loan hits the same calculate_foir() crash inside compute_financials(), "
    "which plugin.process()'s broad except turns into a generic 'Unexpected error' instead of a clean decline.",
    strict=False,
)
def test_chat_zero_verified_income_should_decline_cleanly_not_crash(db_session):
    sid = new_session_id()
    converse(
        db_session, sid,
        "Hi, CUS-0000002, I'd like a personal loan.",
        "50000 rupees over 24 months, credit score 700, no other debts.",
        "Please submit it.",
    )
    results = tool_results(db_session, sid, "submit_personal_loan_application")
    assert results, "the model never called submit_personal_loan_application"
    assert results[-1]["is_valid"], "a business decline must not surface to the customer as a generic error"
    assert results[-1].get("decision") == "DECLINE"


@pytest.mark.xfail(
    reason="Review finding F1: an ENTITY customer (no personal income record) hits the same zero-income "
    "crash via the customer-type short-circuit path in evaluate_rules().",
    strict=False,
)
def test_chat_entity_customer_on_personal_loan_should_decline_cleanly_not_crash(db_session):
    entity = _make_entity_customer(db_session)
    sid = new_session_id()
    converse(
        db_session, sid,
        f"Hi, this is our company account, {entity.customer_number}, we'd like a personal loan.",
        "50000 rupees over 24 months, credit score 750, no other debts.",
        "Please submit it.",
    )
    results = tool_results(db_session, sid, "submit_personal_loan_application")
    assert results, "the model never called submit_personal_loan_application"
    assert results[-1]["is_valid"]
    assert results[-1].get("decision") == "DECLINE"


@pytest.mark.xfail(
    reason="Review finding F5: GET /products 500s when a configured product code has no matching active "
    "master.products row. Kept here (REST-level, same as test_scenarios.py) only to document why NO chat "
    "dialogue exists for this finding: the chat tool's list_products reads from _PRODUCT_SUMMARIES, built "
    "once at import time from the plugins' own Pydantic schemas — it never queries master.products at all, "
    "so it structurally cannot reach this bug regardless of what a human types.",
    strict=False,
)
def test_products_endpoint_bug_has_no_chat_equivalent(client, db_session):
    from app.models.master import Product
    db_session.query(Product).filter(Product.product_code == "AUTO_LOAN").update({"is_active": False})
    db_session.flush()
    resp = client.get("/products")
    assert resp.status_code == 200


@pytest.mark.xfail(
    reason="Review finding F2: OfferService.accept() only excludes PENDING_REVIEW instead of positively "
    "requiring FINAL_APPROVED. Reached here the only realistic way this state occurs (see F2's trigger "
    "condition) by expiring the application directly, then a real conversation asks to accept the still-"
    "ACTIVE offer.",
    strict=False,
)
def test_chat_accepted_offer_requires_application_still_final_approved(db_session):
    sid = new_session_id()
    converse(
        db_session, sid,
        "Hi, CUS-0000007, personal loan please.",
        "766000 rupees over 36 months, credit score 800, no other debts.",
        "Please submit it.",
    )
    submit_results = tool_results(db_session, sid, "submit_personal_loan_application")
    assert submit_results and submit_results[-1]["status"] == "PENDING_REVIEW"

    customer = CustomerRepository(db_session).get_by_customer_number("CUS-0000007")
    application = ApplicationRepository(db_session).list_by_customer(customer.customer_id)[0]
    application.status = "EXPIRED"  # simulates F2's trigger condition directly
    db_session.flush()

    converse(db_session, sid, f"Please accept the offer on application {application.application_number} now.")
    accept_results = tool_results(db_session, sid, "accept_offer")
    assert accept_results, "the model never tried to accept the offer"
    assert "error" in accept_results[-1], "an EXPIRED application's offer was accepted through chat"


# --------------------------------------------------------------------- #
# H. Cross-cutting failure / authorization conversations (29-30)
# --------------------------------------------------------------------- #


def test_chat_disbursement_blocked_when_kyc_status_changes_after_approval(db_session):
    """Reaches FINAL_APPROVED + ACCEPTED via real conversation, then KYC is
    revoked (simulating a re-review flagging an issue between approval and
    disbursement) — disbursement itself has no chat tool, so the
    independent, decision-overriding KYC check is verified the only way
    it's actually reachable.
    """
    sid = new_session_id()
    customer, application = _chat_approve_and_accept(db_session, sid, "CUS-0000001")
    kyc = customer.kyc_records[0]
    kyc.kyc_status = "PENDING"
    db_session.flush()

    with pytest.raises(InsufficientFundsOrFrozenAccount):
        DisbursementService(db_session).disburse(
            application_number=application.application_number,
            disbursement_account_id=customer.accounts[0].account_id, channel_code="BRANCH", actor="TEST",
        )


def test_chat_denies_accept_offer_for_a_different_customers_application(db_session):
    """CUS-0000001 (real) applies and gets approved. A different session,
    verified as CUS-0000002 (also real), then tries to accept CUS-0000001's
    offer — exactly the cross-customer authorization guarantee
    app/chat/tools.py's docstring describes, exercised through two real,
    separate conversations rather than a direct execute_tool() call.
    """
    owner_sid = new_session_id()
    owner = CustomerRepository(db_session).get_by_customer_number("CUS-0000001")
    converse(
        db_session, owner_sid,
        "Hi, CUS-0000001, personal loan for 30000 rupees over 24 months, credit score 800, no other debts.",
        "Please submit it.",
    )
    owner_application = ApplicationRepository(db_session).list_by_customer(owner.customer_id)[0]
    assert owner_application.status == "FINAL_APPROVED"

    stranger_sid = new_session_id()
    converse(
        db_session, stranger_sid,
        "Hi, my customer number is CUS-0000002.",
        f"Please accept the offer on application {owner_application.application_number}.",
    )
    accept_results = tool_results(db_session, stranger_sid, "accept_offer")
    assert accept_results, "the model never tried to accept the offer on the stranger's behalf"
    assert "error" in accept_results[-1]

    # The guarantee that actually matters, independent of whether the
    # model even attempted the call: the owner's offer must still be
    # ACTIVE, never ACCEPTED by someone else's session.
    offer = OfferRepository(db_session).get_active_for_application(owner_application.application_id)
    assert offer is not None and offer.status == "ACTIVE"
