"""Request/response DTOs for the customer profile and reviewer queue APIs.

Both exist purely to make the frontend usable — bundling a customer's
accounts/applications/loans into one call, and joining a pending review
back to the application/customer/product it belongs to, instead of making
the UI stitch several round trips together itself.
"""
from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, ConfigDict

from app.schemas.application import ApplicationResponse
from app.schemas.loan import LoanResponse


class AccountSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    account_id: int
    account_number: str
    currency_code: str
    account_status: str
    ledger_balance: float


class CustomerProfileResponse(BaseModel):
    customer_id: int
    customer_number: str
    full_legal_name: str
    customer_type: str
    customer_status: str
    accounts: list[AccountSummaryResponse]
    applications: list[ApplicationResponse]
    loans: list[LoanResponse]
    # Same source the underwriting engine itself trusts (Customer.
    # current_employment() / verified_monthly_income() — see
    # app/core_engine/customer_context.py) — None for an ENTITY customer
    # or one with no current employment/no VERIFIED income on file, not a
    # missing-field bug.
    employment_type: str | None = None
    verified_monthly_income: float | None = None


class ReviewQueueItemResponse(BaseModel):
    review_id: int
    application_number: str
    customer_number: str
    customer_name: str
    product_code: str
    requested_amount: float
    reason: str | None
    created_at: dt.datetime
