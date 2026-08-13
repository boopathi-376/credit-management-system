"""Request/response DTOs for the applications API — decoupled from the ORM
models so the wire format can evolve independently of the database schema.
"""
from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, ConfigDict


class SubmitApplicationRequest(BaseModel):
    customer_id: int
    product_code: str
    application: dict  # validated by the product's own stage-01 schema inside the plugin
    actor: str = "CUSTOMER"


class ApplicationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    application_number: str
    customer_id: int
    product_id: int
    requested_amount: float
    requested_tenure_months: int | None
    status: str
    application_date: dt.datetime
    decision_date: dt.datetime | None
    rejection_reason: str | None
    # Not present on the ORM model itself — populated explicitly by the API
    # handler (a small join) so the frontend doesn't need a second round
    # trip just to link back to the customer or show a product name.
    customer_number: str | None = None
    product_code: str | None = None
    loan_account_number: str | None = None


class RuleResultResponse(BaseModel):
    rule_name: str
    passed: bool
    detail: str


class FinancialSnapshotResponse(BaseModel):
    monthly_income: float
    existing_monthly_debt: float
    emi: float
    foir: float
    dti: float
    ltv: float | None
    indicative_rate_pct: float


class SubmissionResultResponse(BaseModel):
    """The full decision detail — why the application landed where it
    did — alongside the persisted application. See
    WorkflowService.SubmissionOutcome for why this exists.
    """

    application: ApplicationResponse
    is_valid: bool
    validation_errors: list[dict] = []
    decision: str | None
    rule_results: list[RuleResultResponse]
    financial: FinancialSnapshotResponse | None
    rationale: str | None


class ReviewDecisionRequest(BaseModel):
    approved: bool
    reviewer_id: int
    comments: str | None = None
    actor: str = "EMPLOYEE"


class OfferActionRequest(BaseModel):
    actor: str = "CUSTOMER"


class OfferResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    offer_id: int
    application_id: int
    offered_amount: float
    interest_rate: float
    tenure_months: int
    emi_amount: float
    processing_fee: float
    other_terms: dict | None
    status: str
    expires_at: dt.datetime
