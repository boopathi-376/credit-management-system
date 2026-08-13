"""Request/response DTOs for the loans API."""
from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, ConfigDict, Field


class DisbursementRequest(BaseModel):
    disbursement_account_id: int
    channel_code: str = "BRANCH"
    actor: str = "EMPLOYEE"


class LoanResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    loan_account_number: str
    customer_id: int
    principal_amount: float
    interest_rate: float
    tenure_months: int
    emi_amount: float | None
    outstanding_principal: float
    disbursed_at: dt.datetime | None
    maturity_date: dt.date | None
    loan_status: str
    overdue_days: int


class RepaymentScheduleEntryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    installment_no: int
    due_date: dt.date
    principal_due: float | None
    interest_due: float | None
    total_due: float | None
    status: str


class RecordPaymentRequest(BaseModel):
    amount: float = Field(gt=0)
    payment_mode: str
    channel_code: str = "ONLINE"
    reference: str
    actor: str = "CUSTOMER"


class PaymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    payment_id: int
    loan_id: int
    payment_date: dt.datetime
    amount_paid: float
    payment_mode: str | None


class ForeclosureRequest(BaseModel):
    channel_code: str = "BRANCH"
    reference: str
    actor: str = "CUSTOMER"
