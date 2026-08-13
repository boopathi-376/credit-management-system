"""Tool surface exposed to the chat model, and the dispatcher that executes
tool calls against the existing service layer.

Hard boundary: every tool here either (a) reads data, (b) hands structured
input straight to WorkflowService / OfferService — the same deterministic
engine the old form UI called — or (c) for estimate_default_risk only,
returns an informational ML estimate that is explicitly never the credit
decision (see app/chat/risk_model.py). The model never sees or sets
`decision`, `status`, or any rate/score field on an actual application; it
only collects the raw application fields a human applicant would type
into a form, and the engine decides what happens next. Tool descriptions
are deliberately explicit about required fields so the model asks for
exactly what it needs before calling submit.

Authorization boundary (see session_store.bind_customer /
get_bound_customer_id): a chat session is not authenticated in any real
sense — there is no login upstream of this API. What this dispatcher does
guarantee is narrower but still load-bearing: once a session has verified
itself as a specific customer via lookup_customer, no tool call in that
session can act on a *different* customer's application/offer, regardless
of what customer_number or application_number the model is told or
guesses. That check happens here, in the dispatcher, never in the LLM.
"""
from __future__ import annotations

import datetime as dt
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.chat import risk_model, session_store
from app.config import Settings
from app.core_engine.exceptions import CreditEngineError
from app.core_engine.plugin_registry import get_registry
from app.models.lending import LoanApplication
from app.models.master import Product
from app.plugins.education_loan.schema import EducationLoanApplicationInput
from app.plugins.home_loan.schema import HomeLoanApplicationInput
from app.plugins.personal_loan.schema import PersonalLoanApplicationInput
from app.plugins.vehicle_loan.schema import VehicleLoanApplicationInput
from app.repositories.application_repository import ApplicationRepository
from app.repositories.customer_repository import CustomerRepository
from app.repositories.loan_repository import LoanRepository
from app.repositories.offer_repository import OfferRepository
from app.repositories.product_repository import ProductRepository
from app.schemas.application import ApplicationResponse
from app.schemas.customer import CustomerProfileResponse
from app.services.offer_service import OfferService
from app.services.workflow_service import WorkflowService

CHAT_ACTOR = "CUSTOMER_CHAT"

# Best-effort chat-layer idempotency window for submit_*_application — see
# _find_recent_duplicate_application()'s docstring for what this does and
# does not guarantee.
_IDEMPOTENCY_WINDOW = dt.timedelta(minutes=5)


class ToolError(Exception):
    """A tool-level failure to report back to the model as a tool result,
    not a request-level error — the agent loop catches this and lets the
    model see the message and recover (ask again, try another tool).

    `details` carries structured, field-level information (currently:
    Pydantic validation errors) for cases where a flat message string
    isn't enough for the model to know what to fix. Optional and additive
    — every existing ToolError(str) call site is unaffected.
    """

    def __init__(self, message: str, *, details: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.details = details


class AuthorizationError(ToolError):
    """A ToolError specifically for ownership/identity violations — kept as
    a distinct type (rather than a plain ToolError) so authorization
    failures are unambiguous in logs, even though the model sees the same
    {"error": ...} shape as any other ToolError today.
    """


# --------------------------------------------------------------------- #
# Tool schemas (OpenAI-style function definitions — Ollama's native tool
# calling API uses the same shape).
# --------------------------------------------------------------------- #

_MONEY_FIELDS_COMMON = {
    "requested_amount": {"type": "number", "description": "Amount requested, in INR."},
    "credit_score": {"type": "integer", "description": "Applicant's credit score, 300-900."},
    "other_monthly_obligations": {
        "type": "number",
        "description": "Applicant's existing monthly EMI/debt obligations, in INR. 0 if none.",
    },
}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "lookup_customer",
            "description": (
                "Look up an existing bank customer by their customer number (format CUS-0000001). "
                "Returns their name, KYC status, accounts, and any existing loan applications/loans. "
                "Always call this first to confirm who you're talking to before collecting a loan application — "
                "this is also what verifies the customer for accept_offer/decline_offer later in the conversation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_number": {"type": "string", "description": "e.g. CUS-0000021"},
                },
                "required": ["customer_number"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_products",
            "description": (
                "List the loan products this bank offers (Personal, Home, Vehicle, Education Loan), each "
                "with its exact min_tenure_months/max_tenure_months. Always relay these two numbers to the "
                "customer exactly as returned, in months — do not convert to years or approximate/round them."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_personal_loan_application",
            "description": (
                "Submit a Personal Loan application for the customer once you have collected every "
                "required field below. This runs the bank's real underwriting engine and returns an "
                "actual decision (approve / refer for manual review / decline) — you cannot predict or "
                "override this decision yourself."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_number": {"type": "string"},
                    **_MONEY_FIELDS_COMMON,
                    "requested_tenure_months": {
                        "type": "integer",
                        "description": "Repayment tenure in months, 6-84.",
                    },
                },
                "required": ["customer_number", "requested_amount", "requested_tenure_months", "credit_score"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_home_loan_application",
            "description": (
                "Submit a Home Loan application once you have collected every required field below. "
                "Runs the real underwriting engine — decision is not yours to predict."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_number": {"type": "string"},
                    **_MONEY_FIELDS_COMMON,
                    "requested_tenure_months": {
                        "type": "integer",
                        "description": "Repayment tenure in months, 12-360.",
                    },
                    "property_value": {"type": "number", "description": "Market value of the property, in INR."},
                    "property_address": {"type": "string"},
                    "title_verified": {
                        "type": "boolean",
                        "description": "Whether the property title has been legally verified.",
                    },
                },
                "required": [
                    "customer_number", "requested_amount", "requested_tenure_months", "credit_score",
                    "property_value", "property_address", "title_verified",
                ],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_vehicle_loan_application",
            "description": (
                "Submit a Vehicle Loan application once you have collected every required field below. "
                "Runs the real underwriting engine — decision is not yours to predict."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_number": {"type": "string"},
                    **_MONEY_FIELDS_COMMON,
                    "requested_tenure_months": {
                        "type": "integer",
                        "description": "Repayment tenure in months, 6-84.",
                    },
                    "vehicle_make": {"type": "string"},
                    "vehicle_model": {"type": "string"},
                    "vehicle_value": {"type": "number", "description": "Vehicle's market value, in INR."},
                    "vehicle_age_years": {"type": "number", "description": "Vehicle age in years, 0-30."},
                    "dealer_reference": {"type": "string", "description": "Dealer's reference/invoice number."},
                },
                "required": [
                    "customer_number", "requested_amount", "requested_tenure_months", "credit_score",
                    "vehicle_make", "vehicle_model", "vehicle_value", "vehicle_age_years", "dealer_reference",
                ],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_education_loan_application",
            "description": (
                "Submit an Education Loan application once you have collected every required field "
                "below. This product is entirely co-applicant-qualified — do NOT ask the student "
                "applicant for their own income or credit score, only the co-applicant's. Runs the "
                "real underwriting engine — decision is not yours to predict."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_number": {"type": "string"},
                    "requested_amount": {"type": "number", "description": "Amount requested, in INR."},
                    "requested_tenure_months": {
                        "type": "integer",
                        "description": "Repayment tenure in months, 12-180. Must be >= moratorium_months.",
                    },
                    "institution_name": {"type": "string"},
                    "institution_recognized": {"type": "boolean"},
                    "course_name": {"type": "string"},
                    "course_duration_months": {"type": "integer"},
                    "admission_confirmed": {"type": "boolean"},
                    "moratorium_months": {
                        "type": "integer",
                        "description": "Months of repayment holiday during the course, typically course duration.",
                    },
                    "co_applicant_name": {"type": "string"},
                    "co_applicant_monthly_income": {"type": "number"},
                    "co_applicant_credit_score": {"type": "integer", "description": "300-900."},
                    "co_applicant_existing_monthly_debt": {"type": "number"},
                },
                "required": [
                    "customer_number", "requested_amount", "requested_tenure_months",
                    "institution_name", "institution_recognized", "course_name", "course_duration_months",
                    "admission_confirmed", "moratorium_months", "co_applicant_name",
                    "co_applicant_monthly_income", "co_applicant_credit_score",
                ],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "estimate_default_risk",
            "description": (
                "Get a rough, informational default-risk estimate for a prospective application, based on "
                "a statistical model trained on this bank's own historical loan outcomes. This is NOT the "
                "credit decision and never determines what submit_*_application returns — only call it when "
                "the customer asks about their odds/chances/risk before applying, or wants a sense of things "
                "before committing to a full application. Always relay its disclaimer alongside the number, "
                "and never state or imply this estimate is the actual outcome."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "customer_number": {"type": "string"},
                    "product_code": {
                        "type": "string",
                        "enum": ["PERSONAL_LOAN", "HOME_LOAN", "VEHICLE_LOAN", "EDUCATION_LOAN"],
                    },
                    "requested_amount": {"type": "number"},
                    "requested_tenure_months": {"type": "integer"},
                },
                "required": ["customer_number", "product_code", "requested_amount", "requested_tenure_months"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_application_status",
            "description": "Look up the current status and decision detail of a loan application by its number (format APP-0000001).",
            "parameters": {
                "type": "object",
                "properties": {"application_number": {"type": "string"}},
                "required": ["application_number"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "accept_offer",
            "description": (
                "Accept the active loan offer on an approved application, on the customer's explicit instruction. "
                "Only works for an application belonging to the customer this chat session already verified via "
                "lookup_customer — it cannot be used to act on someone else's application."
            ),
            "parameters": {
                "type": "object",
                "properties": {"application_number": {"type": "string"}},
                "required": ["application_number"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "decline_offer",
            "description": (
                "Decline the active loan offer on an approved application, on the customer's explicit instruction. "
                "Only works for an application belonging to the customer this chat session already verified via "
                "lookup_customer — it cannot be used to act on someone else's application."
            ),
            "parameters": {
                "type": "object",
                "properties": {"application_number": {"type": "string"}},
                "required": ["application_number"],
            },
        },
    },
]


def _tenure_bounds_months(schema_cls: type) -> tuple[int, int]:
    """Read min/max tenure straight from the plugin's own input schema — the
    same single source of truth products.py uses — instead of a second,
    independently-typed copy of numbers that could drift from it.
    """
    field_schema = schema_cls.model_json_schema()["properties"]["requested_tenure_months"]
    return field_schema["minimum"], field_schema["maximum"]


def _json_schema_constraints(schema_cls: type, field_name: str) -> dict[str, Any]:
    """Pull enforceable JSON-schema keywords (minimum/maximum/
    exclusiveMinimum/exclusiveMaximum/minLength/maxLength) straight from
    the plugin's own Pydantic schema — the same single-source-of-truth
    principle as _tenure_bounds_months() above, generalized to any field.
    Additive only: never touches type/description, just layers on
    constraints the model-facing JSON schema didn't previously enforce
    (they lived only in prose descriptions before), so the tool schema
    can't silently drift from what the engine actually accepts.
    """
    field_schema = schema_cls.model_json_schema()["properties"][field_name]
    keys = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength")
    return {k: v for k, v in field_schema.items() if k in keys}


# (tool_name, tool-schema field name) -> (Pydantic schema class, field name
# on that schema). requested_tenure_months IS included here (unlike an
# earlier draft of this table) — _tenure_bounds_months() below reads the
# same model_json_schema() data for a different purpose (the min/max
# shown in list_products' summary text), but the *tool's own parameter
# schema* still needs the bound enforced directly, or item 2's requirement
# ("constraints in the JSON schema, not just prose") isn't actually met for
# this field. Both call sites read the same underlying schema; neither is
# a hand-maintained copy that could drift from it.
_DYNAMIC_CONSTRAINT_FIELDS: dict[tuple[str, str], tuple[type, str]] = {
    ("submit_personal_loan_application", "requested_amount"): (PersonalLoanApplicationInput, "requested_amount"),
    ("submit_personal_loan_application", "requested_tenure_months"):
        (PersonalLoanApplicationInput, "requested_tenure_months"),
    ("submit_personal_loan_application", "credit_score"): (PersonalLoanApplicationInput, "credit_score"),
    ("submit_personal_loan_application", "other_monthly_obligations"):
        (PersonalLoanApplicationInput, "other_monthly_obligations"),

    ("submit_home_loan_application", "requested_amount"): (HomeLoanApplicationInput, "requested_amount"),
    ("submit_home_loan_application", "requested_tenure_months"):
        (HomeLoanApplicationInput, "requested_tenure_months"),
    ("submit_home_loan_application", "credit_score"): (HomeLoanApplicationInput, "credit_score"),
    ("submit_home_loan_application", "other_monthly_obligations"):
        (HomeLoanApplicationInput, "other_monthly_obligations"),
    ("submit_home_loan_application", "property_value"): (HomeLoanApplicationInput, "property_value"),
    ("submit_home_loan_application", "property_address"): (HomeLoanApplicationInput, "property_address"),

    ("submit_vehicle_loan_application", "requested_amount"): (VehicleLoanApplicationInput, "requested_amount"),
    ("submit_vehicle_loan_application", "requested_tenure_months"):
        (VehicleLoanApplicationInput, "requested_tenure_months"),
    ("submit_vehicle_loan_application", "credit_score"): (VehicleLoanApplicationInput, "credit_score"),
    ("submit_vehicle_loan_application", "other_monthly_obligations"):
        (VehicleLoanApplicationInput, "other_monthly_obligations"),
    ("submit_vehicle_loan_application", "vehicle_value"): (VehicleLoanApplicationInput, "vehicle_value"),
    ("submit_vehicle_loan_application", "vehicle_age_years"): (VehicleLoanApplicationInput, "vehicle_age_years"),
    ("submit_vehicle_loan_application", "vehicle_make"): (VehicleLoanApplicationInput, "vehicle_make"),
    ("submit_vehicle_loan_application", "vehicle_model"): (VehicleLoanApplicationInput, "vehicle_model"),
    ("submit_vehicle_loan_application", "dealer_reference"): (VehicleLoanApplicationInput, "dealer_reference"),

    ("submit_education_loan_application", "requested_amount"): (EducationLoanApplicationInput, "requested_amount"),
    ("submit_education_loan_application", "requested_tenure_months"):
        (EducationLoanApplicationInput, "requested_tenure_months"),
    ("submit_education_loan_application", "institution_name"): (EducationLoanApplicationInput, "institution_name"),
    ("submit_education_loan_application", "course_name"): (EducationLoanApplicationInput, "course_name"),
    ("submit_education_loan_application", "course_duration_months"):
        (EducationLoanApplicationInput, "course_duration_months"),
    ("submit_education_loan_application", "moratorium_months"): (EducationLoanApplicationInput, "moratorium_months"),
    ("submit_education_loan_application", "co_applicant_name"): (EducationLoanApplicationInput, "co_applicant_name"),
    ("submit_education_loan_application", "co_applicant_monthly_income"):
        (EducationLoanApplicationInput, "co_applicant_monthly_income"),
    ("submit_education_loan_application", "co_applicant_credit_score"):
        (EducationLoanApplicationInput, "co_applicant_credit_score"),
    ("submit_education_loan_application", "co_applicant_existing_monthly_debt"):
        (EducationLoanApplicationInput, "co_applicant_existing_monthly_debt"),
}


def _apply_dynamic_constraints(tool_definitions: list[dict[str, Any]]) -> None:
    """Mutate TOOL_DEFINITIONS in place: layer _DYNAMIC_CONSTRAINT_FIELDS'
    minimum/maximum/minLength/etc. onto the hand-written property
    definitions above. Runs once at import time, same pattern as
    _PRODUCT_SUMMARIES being built once from _build_product_summaries().
    """
    by_name = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in tool_definitions}
    for (tool_name, field_name), (schema_cls, schema_field) in _DYNAMIC_CONSTRAINT_FIELDS.items():
        properties = by_name.get(tool_name)
        if properties is None or field_name not in properties:
            continue
        properties[field_name].update(_json_schema_constraints(schema_cls, schema_field))


_apply_dynamic_constraints(TOOL_DEFINITIONS)


def _build_product_summaries() -> list[dict[str, Any]]:
    bounds = {
        "PERSONAL_LOAN": _tenure_bounds_months(PersonalLoanApplicationInput),
        "HOME_LOAN": _tenure_bounds_months(HomeLoanApplicationInput),
        "VEHICLE_LOAN": _tenure_bounds_months(VehicleLoanApplicationInput),
        "EDUCATION_LOAN": _tenure_bounds_months(EducationLoanApplicationInput),
    }
    names = {
        "PERSONAL_LOAN": ("Personal Loan", "Unsecured loan for general personal use."),
        "HOME_LOAN": ("Home Loan", "Secured loan against residential property."),
        "VEHICLE_LOAN": ("Vehicle Loan", "Secured loan against a new or used vehicle."),
        "EDUCATION_LOAN": (
            "Education Loan",
            "Co-applicant-qualified loan for tuition/course fees, with a moratorium during study.",
        ),
    }
    return [
        {
            "product_code": code,
            "name": names[code][0],
            "description": names[code][1],
            "min_tenure_months": bounds[code][0],
            "max_tenure_months": bounds[code][1],
        }
        for code in names
    ]


# Built once at import time from the plugins' own schemas — never
# hand-maintained, so it can't drift from the numbers evaluate_rules()
# and the Pydantic input models actually enforce.
_PRODUCT_SUMMARIES = _build_product_summaries()

_SUBMIT_TOOL_TO_PRODUCT_CODE = {
    "submit_personal_loan_application": "PERSONAL_LOAN",
    "submit_home_loan_application": "HOME_LOAN",
    "submit_vehicle_loan_application": "VEHICLE_LOAN",
    "submit_education_loan_application": "EDUCATION_LOAN",
}

# Reused for pre-validation (item 1) — the exact schema WorkflowService's
# own plugin pipeline validates against internally (stage 01). Validating
# here too is not redundant with that: this catches a malformed *tool
# call* (wrong type, LLM extraction mistake) before it creates a database
# row at all; the engine's own stage-01/04 validation still runs
# afterward and still owns what counts as a legitimate business rejection
# (REJECTED_INVALID_INPUT stays a real, audited outcome for values that
# are well-formed but business-invalid).
_TOOL_TO_SCHEMA: dict[str, type] = {
    "submit_personal_loan_application": PersonalLoanApplicationInput,
    "submit_home_loan_application": HomeLoanApplicationInput,
    "submit_vehicle_loan_application": VehicleLoanApplicationInput,
    "submit_education_loan_application": EducationLoanApplicationInput,
}

# Fields sent to WorkflowService.submit_application as the raw application
# payload — everything in the tool call args except customer_number, which
# is only used to resolve the customer_id.
_APPLICATION_FIELDS_BY_TOOL = {
    "submit_personal_loan_application": {
        "requested_amount", "requested_tenure_months", "credit_score", "other_monthly_obligations",
    },
    "submit_home_loan_application": {
        "requested_amount", "requested_tenure_months", "credit_score", "other_monthly_obligations",
        "property_value", "property_address", "title_verified",
    },
    "submit_vehicle_loan_application": {
        "requested_amount", "requested_tenure_months", "credit_score", "other_monthly_obligations",
        "vehicle_make", "vehicle_model", "vehicle_value", "vehicle_age_years", "dealer_reference",
    },
    "submit_education_loan_application": {
        "requested_amount", "requested_tenure_months", "institution_name", "institution_recognized",
        "course_name", "course_duration_months", "admission_confirmed", "moratorium_months",
        "co_applicant_name", "co_applicant_monthly_income", "co_applicant_credit_score",
        "co_applicant_existing_monthly_debt",
    },
}


def _money(value: Any) -> str:
    """A monetary amount as a comma-grouped, 2-decimal string — e.g.
    1929728.36 -> "1,929,728.36". Added as a "<field>_formatted" sibling
    next to every raw money value the chat model sees (see
    _add_formatted_money below): qwen2.5:7b was observed reliably
    shifting the decimal point one place right when asked to relay a raw
    float as a comma-grouped string itself — 1,929,728.36 came back from
    the model as "19,297,283.60" despite the system prompt explicitly
    saying not to reformat numbers. A structural fix (hand it the correct
    string already, so there's nothing left to compute) instead of a
    stronger prompt, consistent with this project's usual preference for
    guarantees the model can't get wrong over ones it's merely told not to.
    """
    return f"{float(value):,.2f}"


def _add_formatted_money(entry: dict[str, Any], *fields: str) -> None:
    for field in fields:
        value = entry.get(field)
        if value is not None:
            entry[f"{field}_formatted"] = _money(value)


def _require_customer(db: Session, customer_number: str):
    customer = CustomerRepository(db).get_by_customer_number(customer_number)
    if customer is None:
        raise ToolError(f"No customer found with number {customer_number!r}.")
    return customer


def _bind_or_check_session_customer(db: Session, session_id: str, customer_id: int) -> None:
    """Establish (or confirm) this session's verified identity. Called by
    lookup_customer (always rebinds — a customer correcting a typo'd
    number is normal) and by submit_*_application (binds only if nothing
    is bound yet; rejects if the session already verified as someone
    else). accept_offer/decline_offer use _require_session_owns_application
    below instead, since they must never bind — only check.
    """
    bound = session_store.get_bound_customer_id(db, session_id)
    if bound is not None and bound != customer_id:
        raise AuthorizationError(
            "This chat session already verified a different customer this conversation. "
            "Start a new conversation to act as a different customer."
        )
    session_store.bind_customer(db, session_id, customer_id)


def _require_session_owns_application(db: Session, session_id: str, application_number: str) -> LoanApplication:
    """The core of item 3: resolve the application, then require that the
    customer this session verified via lookup_customer (never an
    LLM-supplied customer_number — there isn't one on accept_offer/
    decline_offer's schema, and even if there were, it would not be
    trusted here) is the same customer who owns it. Raises ToolError for
    "not found" and AuthorizationError for "not yours" — both surface to
    the model as a plain {"error": ...} today, kept as distinct exception
    types so a real auth/observability layer can tell them apart later.
    """
    application = ApplicationRepository(db).get_by_number(application_number)
    if application is None:
        raise ToolError(f"No application {application_number!r}.")

    bound_customer_id = session_store.get_bound_customer_id(db, session_id)
    if bound_customer_id is None:
        raise AuthorizationError(
            "I need to verify who you are first — please give me your customer number so I can look you up."
        )
    if application.customer_id != bound_customer_id:
        raise AuthorizationError(
            f"Application {application_number!r} does not belong to the customer verified in this conversation."
        )
    return application


def _find_recent_duplicate_application(
    db: Session, *, customer_id: int, product_code: str, raw_application: dict[str, Any]
) -> LoanApplication | None:
    """Best-effort chat-layer idempotency (item 4): if this customer
    already submitted the identical (product, amount, tenure) combination
    within the last few minutes, treat a repeat submit_*_application call
    as a retry — an LLM re-invoking the tool after a slow response, or a
    network timeout causing the client to resend — and return the
    existing application instead of creating a second one.

    This is deliberately a time-windowed, field-matching heuristic at the
    dispatcher layer, not a real idempotency key persisted at the database
    layer. It catches the common retry case without a schema change (see
    the hardening report for why a DB-level idempotency-key column would
    be the more bulletproof fix if this needs to tolerate longer or
    arbitrary retry windows in production).
    """
    plugin = get_registry().get(product_code)
    product = ProductRepository(db).get_by_code(plugin.db_product_code)
    if product is None:
        return None

    cutoff = dt.datetime.utcnow() - _IDEMPOTENCY_WINDOW
    requested_amount = raw_application.get("requested_amount")
    requested_tenure = raw_application.get("requested_tenure_months")
    if requested_amount is None or requested_tenure is None:
        return None

    for application in ApplicationRepository(db).list_by_customer(customer_id):
        if application.product_id != product.product_id:
            continue
        if application.application_date < cutoff:
            continue
        if float(application.requested_amount) != float(requested_amount):
            continue
        if application.requested_tenure_months != requested_tenure:
            continue
        return application
    return None


def _find_existing_offer_for_same_terms(
    db: Session, *, customer_id: int, product_code: str, raw_application: dict[str, Any]
) -> tuple[LoanApplication, str] | None:
    """Distinct from _find_recent_duplicate_application above (which only
    guards a short retry window): this has no time limit and looks for an
    application the customer already has an ACTIVE or ACCEPTED offer on
    for the identical (product, amount, tenure) combination — so the
    assistant can point them at accepting that offer instead of walking
    them through a pointless duplicate submission for something they
    already have. Purely a chat-flow nicety: WorkflowService would happily
    re-evaluate a genuine resubmission on its own merits; this only
    short-circuits before the conversation gets there. Returns
    (application, "active"|"accepted") so the caller can phrase the note
    correctly, or None if nothing matches.
    """
    plugin = get_registry().get(product_code)
    product = ProductRepository(db).get_by_code(plugin.db_product_code)
    if product is None:
        return None

    requested_amount = raw_application.get("requested_amount")
    requested_tenure = raw_application.get("requested_tenure_months")
    if requested_amount is None or requested_tenure is None:
        return None

    offers = OfferRepository(db)
    for application in ApplicationRepository(db).list_by_customer(customer_id):
        if application.product_id != product.product_id:
            continue
        if float(application.requested_amount) != float(requested_amount):
            continue
        if application.requested_tenure_months != requested_tenure:
            continue
        if offers.get_active_for_application(application.application_id) is not None:
            return application, "active"
        if offers.get_accepted_for_application(application.application_id) is not None:
            return application, "accepted"
    return None


def _estimate_default_risk(db: Session, arguments: dict[str, Any]) -> dict[str, Any]:
    customer = _require_customer(db, arguments["customer_number"])
    result = risk_model.estimate(
        db, customer_id=customer.customer_id, product_code=arguments["product_code"],
        requested_amount=arguments["requested_amount"], requested_tenure_months=arguments["requested_tenure_months"],
    )
    if not result.get("available"):
        raise ToolError(f"Risk estimate unavailable: {result.get('reason', 'unknown reason')}.")
    return result


def _enrich_application(db: Session, application: LoanApplication, customer_number: str) -> ApplicationResponse:
    """Mirrors app.api.applications._enrich(): product_code and
    loan_account_number aren't real columns on LoanApplication, only
    populated via this explicit join — which the REST /applications
    endpoint already does, but lookup_customer's applications list never
    did, leaving every entry's product_code silently None. That left the
    chat model with no way to know which product an *existing*
    application was for, so a follow-up question about "these loans"
    could only guess — caught when it guessed PERSONAL_LOAN for two
    applications that were actually HOME_LOAN, producing a materially
    meaningless (wrong-product) default-risk estimate.
    """
    product = db.get(Product, application.product_id)
    response = ApplicationResponse.model_validate(application)
    response.customer_number = customer_number
    response.product_code = product.product_code if product else None
    response.loan_account_number = application.loan.loan_account_number if application.loan else None
    return response


def _lookup_customer(db: Session, session_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
    customer = _require_customer(db, arguments["customer_number"])
    session_store.bind_customer(db, session_id, customer.customer_id)
    applications = [
        _enrich_application(db, application, customer.customer_number)
        for application in ApplicationRepository(db).list_by_customer(customer.customer_id)
    ]
    current_employment = customer.current_employment()
    profile = CustomerProfileResponse(
        customer_id=customer.customer_id,
        customer_number=customer.customer_number,
        full_legal_name=customer.full_legal_name,
        customer_type=customer.customer_type,
        customer_status=customer.customer_status,
        accounts=customer.accounts,
        applications=applications,
        # Previously hardcoded to [] despite the tool description promising
        # "existing loan applications/loans" — LoanRepository.list_by_customer()
        # already exists and is what api/customers.py's equivalent REST
        # endpoint uses for the same field; this was an oversight, not a
        # deliberate scope decision, so wiring it up is a straight fix
        # rather than new functionality.
        loans=LoanRepository(db).list_by_customer(customer.customer_id),
        # Previously absent entirely, so a question broader than "do I have
        # a loan" (e.g. "tell me about this customer") had nothing to
        # relay beyond applications/loans/accounts — same source the
        # underwriting engine itself trusts, not new data invented for chat.
        employment_type=current_employment.employment_type if current_employment else None,
        verified_monthly_income=customer.verified_monthly_income() or None,
    )
    profile_dict = profile.model_dump(mode="json")
    for account in profile_dict["accounts"]:
        _add_formatted_money(account, "ledger_balance")
    for application in profile_dict["applications"]:
        _add_formatted_money(application, "requested_amount")
    for loan in profile_dict["loans"]:
        _add_formatted_money(loan, "principal_amount", "emi_amount", "outstanding_principal")
    _add_formatted_money(profile_dict, "verified_monthly_income")
    return profile_dict


def _list_products(_db: Session, _arguments: dict[str, Any]) -> dict[str, Any]:
    return {"products": _PRODUCT_SUMMARIES}


def _validate_application_payload(tool_name: str, raw_application: dict[str, Any]) -> None:
    """Pre-validate a submit_*_application tool call against the exact
    Pydantic schema WorkflowService's plugin pipeline validates against
    internally (item 1) — catches a malformed tool call (wrong type, out-
    of-range value from an LLM extraction mistake) before it reaches the
    engine or creates a database row. Raises ToolError with structured
    per-field `details` on failure; does nothing on success.
    """
    schema_cls = _TOOL_TO_SCHEMA[tool_name]
    try:
        schema_cls(**raw_application)
    except ValidationError as exc:
        details = [
            {"field": ".".join(str(part) for part in error["loc"]), "message": error["msg"]}
            for error in exc.errors()
        ]
        raise ToolError("Invalid application data — please correct the following and try again.", details=details) from exc


def _submit_application(
    db: Session, settings: Settings, session_id: str, tool_name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    customer = _require_customer(db, arguments["customer_number"])
    _bind_or_check_session_customer(db, session_id, customer.customer_id)

    product_code = _SUBMIT_TOOL_TO_PRODUCT_CODE[tool_name]
    allowed_fields = _APPLICATION_FIELDS_BY_TOOL[tool_name]
    raw_application = {k: v for k, v in arguments.items() if k in allowed_fields}

    _validate_application_payload(tool_name, raw_application)

    # Broader check first (no time limit): does the customer already have
    # an active or accepted offer for this exact (product, amount, tenure)?
    # If so, point them at accept_offer instead of walking them through a
    # pointless duplicate submission for something they already have.
    existing_offer = _find_existing_offer_for_same_terms(
        db, customer_id=customer.customer_id, product_code=product_code, raw_application=raw_application,
    )
    if existing_offer is not None:
        existing_application, offer_state = existing_offer
        response = _get_application_status(db, {"application_number": existing_application.application_number})
        response["existing_offer_found"] = True
        if offer_state == "active":
            response["note"] = (
                f"You already have an active offer on application {existing_application.application_number!r} "
                "for these exact terms — no need to reapply. Ask the customer if they'd like to accept that "
                "offer via accept_offer instead of submitting a new application."
            )
        else:
            response["note"] = (
                f"You already accepted an offer on application {existing_application.application_number!r} "
                "for these exact terms — this would be a duplicate."
            )
        return response

    # Narrower, time-windowed check (item 4): guards against an LLM/tool
    # retry or network timeout re-sending the *same* call within a few
    # minutes, regardless of what the outcome was (including a decline,
    # which the check above wouldn't catch since a declined application
    # has no offer at all).
    duplicate = _find_recent_duplicate_application(
        db, customer_id=customer.customer_id, product_code=product_code, raw_application=raw_application,
    )
    if duplicate is not None:
        response = _get_application_status(db, {"application_number": duplicate.application_number})
        response["idempotent_replay"] = True
        response["note"] = (
            "An identical application was already submitted moments ago in this conversation — "
            "returning that result instead of creating a duplicate."
        )
        return response

    service = WorkflowService(
        db, application_expiry_days=settings.application_expiry_days, offer_validity_days=settings.offer_validity_days
    )
    try:
        outcome = service.submit_application(
            customer_id=customer.customer_id, product_code=product_code,
            raw_application=raw_application, actor=CHAT_ACTOR,
        )
    except CreditEngineError as exc:
        raise ToolError(str(exc)) from exc

    result = outcome.result
    response: dict[str, Any] = {
        "application_number": outcome.application.application_number,
        "status": outcome.application.status,
        "is_valid": result.is_valid,
        "validation_errors": [e.model_dump() for e in result.validation_errors],
        "decision": result.decision.value if result.decision else None,
        "rationale": result.rationale,
        "financial": result.financial.model_dump() if result.financial else None,
    }
    if result.decision and result.decision.value in ("APPROVE", "REFER") and result.pricing is not None:
        offer = OfferRepository(db).get_active_for_application(outcome.application.application_id)
        if offer is not None:
            response["offer"] = {
                "offered_amount": float(offer.offered_amount),
                "interest_rate_pct": float(offer.interest_rate),
                "tenure_months": offer.tenure_months,
                "emi_amount": float(offer.emi_amount),
                "processing_fee": float(offer.processing_fee),
                "expires_at": offer.expires_at.isoformat(),
            }
            _add_formatted_money(response["offer"], "offered_amount", "emi_amount", "processing_fee")
    return response


def _get_application_status(db: Session, arguments: dict[str, Any]) -> dict[str, Any]:
    application = ApplicationRepository(db).get_by_number(arguments["application_number"])
    if application is None:
        raise ToolError(f"No application {arguments['application_number']!r}.")
    product = db.get(Product, application.product_id)
    result: dict[str, Any] = {
        "application_number": application.application_number,
        "product_code": product.product_code if product else None,
        "status": application.status,
        "requested_amount": float(application.requested_amount),
        "rejection_reason": application.rejection_reason,
    }
    _add_formatted_money(result, "requested_amount")
    offer = OfferRepository(db).get_active_for_application(application.application_id)
    if offer is not None:
        result["active_offer"] = {
            "offered_amount": float(offer.offered_amount),
            "interest_rate_pct": float(offer.interest_rate),
            "tenure_months": offer.tenure_months,
            "emi_amount": float(offer.emi_amount),
            "expires_at": offer.expires_at.isoformat(),
        }
        _add_formatted_money(result["active_offer"], "offered_amount", "emi_amount")
    return result


def _accept_offer(db: Session, session_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
    _require_session_owns_application(db, session_id, arguments["application_number"])
    try:
        offer = OfferService(db).accept(application_number=arguments["application_number"], actor=CHAT_ACTOR)
    except CreditEngineError as exc:
        raise ToolError(str(exc)) from exc
    return {"application_number": arguments["application_number"], "offer_status": offer.status}


def _decline_offer(db: Session, session_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
    _require_session_owns_application(db, session_id, arguments["application_number"])
    try:
        offer = OfferService(db).decline(application_number=arguments["application_number"], actor=CHAT_ACTOR)
    except CreditEngineError as exc:
        raise ToolError(str(exc)) from exc
    return {"application_number": arguments["application_number"], "offer_status": offer.status}


def execute_tool(
    tool_name: str, arguments: dict[str, Any], *, db: Session, settings: Settings, session_id: str
) -> dict[str, Any]:
    """Dispatch one tool call to the matching handler. Never raises for
    business-logic failures (bad customer number, invalid input,
    authorization denial, etc.) — those come back as a structured
    `{"error": ..., "details": [...]}` payload so the model can react;
    only truly unexpected failures (a bug, a DB error) propagate
    uncaught, so they stay visible in logs/monitoring instead of being
    silently swallowed into a generic error message.
    """
    try:
        if tool_name == "lookup_customer":
            return _lookup_customer(db, session_id, arguments)
        if tool_name == "list_products":
            return _list_products(db, arguments)
        if tool_name in _SUBMIT_TOOL_TO_PRODUCT_CODE:
            return _submit_application(db, settings, session_id, tool_name, arguments)
        if tool_name == "get_application_status":
            return _get_application_status(db, arguments)
        if tool_name == "accept_offer":
            return _accept_offer(db, session_id, arguments)
        if tool_name == "decline_offer":
            return _decline_offer(db, session_id, arguments)
        if tool_name == "estimate_default_risk":
            return _estimate_default_risk(db, arguments)
        return {"error": f"Unknown tool {tool_name!r}."}
    except ToolError as exc:
        response: dict[str, Any] = {"error": str(exc)}
        if exc.details:
            response["details"] = exc.details
        return response
    except KeyError as exc:
        return {"error": f"Missing required argument: {exc}"}
