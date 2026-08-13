"""Persistence for lending.loans and its aggregate children
(repayment_schedule, guarantors, collateral) — all created together at
disbursement and read together thereafter, so they live in one repository
rather than three.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core_engine.calculations import calculate_emi, generate_amortization_schedule
from app.core_engine.enums import LoanStatus
from app.models.lending import Collateral, Loan, LoanGuarantor, RepaymentScheduleEntry
from app.repositories.base import BaseRepository


class LoanRepository(BaseRepository[Loan]):
    model = Loan

    def create_from_offer(
        self,
        *,
        application_id: int,
        customer_id: int,
        disbursement_account_id: int,
        product_id: int,
        principal: float,
        annual_rate_pct: float,
        tenure_months: int,
        disbursed_at: dt.datetime,
    ) -> Loan:
        emi = calculate_emi(principal, annual_rate_pct, tenure_months)
        maturity = disbursed_at.date().replace(day=1)

        loan = Loan(
            loan_account_number="",  # backfilled below once the PK exists
            application_id=application_id,
            customer_id=customer_id,
            disbursement_account_id=disbursement_account_id,
            product_id=product_id,
            principal_amount=principal,
            interest_rate=annual_rate_pct,
            tenure_months=tenure_months,
            emi_amount=emi,
            outstanding_principal=principal,
            disbursed_at=disbursed_at,
            loan_status=LoanStatus.ACTIVE.value,
            overdue_days=0,
            updated_at=disbursed_at,
        )
        self.add(loan)  # flush assigns loan_id
        loan.loan_account_number = f"LN-{loan.loan_id:07d}"

        schedule = generate_amortization_schedule(principal, annual_rate_pct, tenure_months, disbursed_at.date())
        loan.maturity_date = schedule[-1].due_date
        for installment in schedule:
            self.db.add(
                RepaymentScheduleEntry(
                    loan_id=loan.loan_id,
                    installment_no=installment.installment_no,
                    due_date=installment.due_date,
                    principal_due=installment.principal_due,
                    interest_due=installment.interest_due,
                    total_due=installment.total_due,
                    status="PENDING",
                )
            )
        self.db.flush()
        return loan

    def add_guarantor(self, *, loan_id: int, guarantor_customer_id: int, guarantee_amount: float) -> LoanGuarantor:
        return self.add(
            LoanGuarantor(
                loan_id=loan_id,
                guarantor_customer_id=guarantor_customer_id,
                guarantee_amount=guarantee_amount,
                consent_date=dt.date.today(),
            )
        )

    def add_collateral(
        self, *, loan_id: int, collateral_type: str, description: str, declared_value: float
    ) -> Collateral:
        return self.add(
            Collateral(
                loan_id=loan_id,
                collateral_type=collateral_type,
                description=description,
                declared_value=declared_value,
                valuation_date=dt.date.today(),
            )
        )

    def get_by_account_number(self, loan_account_number: str) -> Loan | None:
        # See CustomerRepository.get_by_customer_number for why this
        # normalizes before the exact match — same case-sensitivity gap,
        # same canonical-uppercase identifier format (LN-0000001).
        normalized = loan_account_number.strip().upper()
        return self.db.query(Loan).filter(Loan.loan_account_number == normalized).first()

    def get_for_update(self, loan_id: int) -> Loan | None:
        """Pessimistic row lock — used by the payment-recording hot path,
        where outstanding_principal is read, modified in Python, and
        written back. Held only for the duration of that one transaction.
        """
        stmt = select(Loan).where(Loan.loan_id == loan_id).with_for_update()
        return self.db.execute(stmt).scalar_one_or_none()

    def list_by_customer(self, customer_id: int) -> list[Loan]:
        return self.db.query(Loan).filter(Loan.customer_id == customer_id).all()

    def get_next_pending_installment(self, loan_id: int) -> RepaymentScheduleEntry | None:
        return (
            self.db.query(RepaymentScheduleEntry)
            .filter(RepaymentScheduleEntry.loan_id == loan_id, RepaymentScheduleEntry.status == "PENDING")
            .order_by(RepaymentScheduleEntry.installment_no)
            .first()
        )
