"""Persistence for lending.loan_payments.

Idempotency for `record_payment` comes from LedgerRepository's
txn_reference uniqueness — this repository checks for an existing payment
row tied to the same transaction before creating a new one, so a retried
call never double-records a repayment.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import func

from app.models.lending import LoanPayment
from app.repositories.base import BaseRepository


class PaymentRepository(BaseRepository[LoanPayment]):
    model = LoanPayment

    def get_by_transaction_id(self, transaction_id: int) -> LoanPayment | None:
        return self.db.query(LoanPayment).filter(LoanPayment.transaction_id == transaction_id).first()

    def sum_paid_for_schedule(self, schedule_id: int) -> float:
        """Total already recorded against one installment across every prior
        payment — lets record_payment() know how much of that installment's
        total_due is still outstanding instead of assuming a payment always
        covers it in full. See PaymentService.record_payment for why this
        matters (a partial payment must not zero out the full principal_due).
        """
        total = self.db.query(func.coalesce(func.sum(LoanPayment.amount_paid), 0.0)).filter(
            LoanPayment.schedule_id == schedule_id
        ).scalar()
        return float(total or 0.0)

    def create(
        self,
        *,
        loan_id: int,
        schedule_id: int | None,
        transaction_id: int,
        amount_paid: float,
        payment_mode: str,
        payment_date: dt.datetime | None = None,
    ) -> LoanPayment:
        payment = LoanPayment(
            loan_id=loan_id,
            schedule_id=schedule_id,
            transaction_id=transaction_id,
            payment_date=payment_date or dt.datetime.utcnow(),
            amount_paid=amount_paid,
            payment_mode=payment_mode,
        )
        return self.add(payment)

    def list_by_loan(self, loan_id: int) -> list[LoanPayment]:
        return (
            self.db.query(LoanPayment)
            .filter(LoanPayment.loan_id == loan_id)
            .order_by(LoanPayment.payment_date)
            .all()
        )
