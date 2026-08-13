"""Reads the verified, source-of-truth facts about a customer that every
plugin's rule/financial stages need.

This is the concrete mechanism behind a deliberate design decision: income,
employment tenure, KYC status, and this bank's own existing loan
obligations are read from the core banking database — never trusted from
the applicant's self-reported form — because that data already exists as
verified operational fact. Only things the bank has no other source for
(credit bureau score, other-lender debt, product-specific details like a
property or vehicle) come from the submitted application payload. See each
plugin's schema.py for the fields that DOES cover.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core_engine.exceptions import CustomerNotFound
from app.models.core import Customer
from app.models.lending import Loan

_OUTSTANDING_LOAN_STATUSES = ("ACTIVE", "OVERDUE", "NON_PERFORMING")


@dataclass(frozen=True)
class CustomerFinancialContext:
    customer_id: int
    customer_type: str
    age_years: float
    kyc_status: str
    is_pep: bool
    monthly_income: float
    employment_type: str | None
    employment_years: float
    existing_bank_emi: float


def load_customer_financial_context(
    customer_id: int, db: Session, *, as_of: dt.date | None = None
) -> CustomerFinancialContext:
    as_of = as_of or dt.date.today()

    customer = db.get(Customer, customer_id)
    if customer is None:
        raise CustomerNotFound(customer_id)

    age_years = 0.0
    if customer.date_of_birth is not None:
        age_years = (as_of - customer.date_of_birth).days / 365.25

    kyc = customer.latest_kyc()
    kyc_status = kyc.kyc_status if kyc else "PENDING"
    is_pep = bool(kyc.is_pep) if kyc else False

    current_employment = next((e for e in customer.employments if e.is_current()), None)
    employment_type = current_employment.employment_type if current_employment else None
    employment_years = current_employment.tenure_years(as_of) if current_employment else 0.0

    existing_bank_emi = (
        db.query(func.coalesce(func.sum(Loan.emi_amount), 0))
        .filter(Loan.customer_id == customer_id, Loan.loan_status.in_(_OUTSTANDING_LOAN_STATUSES))
        .scalar()
    )

    return CustomerFinancialContext(
        customer_id=customer_id,
        customer_type=customer.customer_type,
        age_years=age_years,
        kyc_status=kyc_status,
        is_pep=is_pep,
        monthly_income=customer.verified_monthly_income(),
        employment_type=employment_type,
        employment_years=employment_years,
        existing_bank_emi=float(existing_bank_emi or 0.0),
    )
