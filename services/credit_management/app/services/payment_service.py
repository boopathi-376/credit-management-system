"""Records a loan repayment and, on request, forecloses a loan.

`record_payment` is the hot path that motivated pessimistic locking:
`LoanRepository.get_for_update()` takes a row lock on the loan for the
duration of this one transaction, so two concurrent payments against the
same loan can't race on outstanding_principal. Idempotent on `reference` —
retrying with the same reference returns the original payment rather than
posting twice, because LedgerRepository's txn_reference uniqueness makes
that safe.

Payment allocation: `amount` is applied against pending installments in
due order, oldest first. An installment is only marked PAID once the sum
of every payment ever recorded against it (via PaymentRepository.
sum_paid_for_schedule) reaches its total_due — a partial payment lowers
outstanding_principal by its proportional share of that installment's
principal_due but leaves the installment PENDING, and a later payment
picks up exactly where the last one left off. An overpayment spills into
the next installment(s) the same way. This is the fix for the bug where
outstanding_principal used to drop by the installment's full principal_due
regardless of how much was actually paid.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from app.core_engine.enums import LoanStatus
from app.core_engine.exceptions import CreditEngineError
from app.core_engine.state_machine import LOAN_STATE_MACHINE
from app.models.lending import Loan, LoanPayment
from app.repositories.audit_repository import AuditRepository
from app.repositories.ledger_repository import LedgerRepository
from app.repositories.loan_repository import LoanRepository
from app.repositories.payment_repository import PaymentRepository


class PaymentService:
    def __init__(self, db: Session):
        self.db = db
        self.loans = LoanRepository(db)
        self.payments = PaymentRepository(db)
        self.ledger = LedgerRepository(db)
        self.audit = AuditRepository(db)

    def record_payment(
        self, *, loan_id: int, amount: float, payment_mode: str, channel_code: str, reference: str, actor: str
    ) -> LoanPayment:
        loan = self.loans.get_for_update(loan_id)
        if loan is None:
            raise CreditEngineError(f"No loan with loan_id={loan_id}")
        if LoanStatus(loan.loan_status).is_terminal:
            raise CreditEngineError(f"Loan {loan.loan_account_number} is {loan.loan_status}, not payable")

        txn = self.ledger.post(
            account_id=loan.disbursement_account_id,
            transaction_type_code="LOAN_REPAYMENT",
            channel_code=channel_code,
            amount=amount,
            txn_reference=reference,
        )

        existing = self.payments.get_by_transaction_id(txn.transaction_id)
        if existing is not None:
            return existing  # already recorded against this reference — idempotent no-op

        remaining = amount
        principal_reduction = 0.0
        schedule_id = None
        while remaining > 1e-6:
            installment = self.loans.get_next_pending_installment(loan_id)
            if installment is None:
                break  # payment exceeds the full remaining schedule — nothing further to allocate

            schedule_id = installment.schedule_id
            total_due = float(installment.total_due or 0.0)
            principal_due = float(installment.principal_due or 0.0)
            already_paid = self.payments.sum_paid_for_schedule(installment.schedule_id)
            remaining_due = max(0.0, total_due - already_paid)

            if remaining_due <= 1e-6:
                # Fully covered by prior payments already but not yet
                # flagged PAID (shouldn't normally happen) — close it out
                # and move on without consuming any of this payment.
                installment.status = "PAID"
                self.db.flush()
                continue

            applied = min(remaining, remaining_due)
            if total_due > 0:
                principal_reduction += applied * (principal_due / total_due)
            remaining -= applied

            if applied >= remaining_due - 1e-6:
                installment.status = "PAID"
                self.db.flush()

        payment = self.payments.create(
            loan_id=loan_id, schedule_id=schedule_id, transaction_id=txn.transaction_id,
            amount_paid=amount, payment_mode=payment_mode,
        )

        loan.outstanding_principal = round(max(0.0, loan.outstanding_principal - principal_reduction), 2)
        loan.updated_at = dt.datetime.utcnow()

        remaining_pending = self.loans.get_next_pending_installment(loan_id)
        if remaining_pending is None:
            self._transition_loan(loan, LoanStatus.CLOSED)
        elif loan.loan_status in (LoanStatus.OVERDUE.value, LoanStatus.NON_PERFORMING.value):
            still_overdue = remaining_pending.due_date < dt.date.today()
            if not still_overdue:
                self._transition_loan(loan, LoanStatus.ACTIVE)

        self.audit.log(
            table_name="lending.loan_payments", record_id=payment.payment_id, action="INSERT", changed_by=actor,
            new_value={"loan_id": loan_id, "amount_paid": amount, "outstanding_principal": loan.outstanding_principal},
        )
        self.db.commit()
        return payment

    def request_foreclosure(self, *, loan_id: int, channel_code: str, reference: str, actor: str) -> Loan:
        loan = self.loans.get_for_update(loan_id)
        if loan is None:
            raise CreditEngineError(f"No loan with loan_id={loan_id}")
        if LoanStatus(loan.loan_status).is_terminal:
            raise CreditEngineError(f"Loan {loan.loan_account_number} is already {loan.loan_status}")

        payoff_amount = loan.outstanding_principal
        self.ledger.post(
            account_id=loan.disbursement_account_id, transaction_type_code="LOAN_REPAYMENT",
            channel_code=channel_code, amount=payoff_amount, txn_reference=reference,
        )
        for installment in loan.repayment_schedule:
            if installment.status == "PENDING":
                installment.status = "PAID"

        loan.outstanding_principal = 0.0
        loan.updated_at = dt.datetime.utcnow()
        self._transition_loan(loan, LoanStatus.CLOSED)

        self.audit.log(
            table_name="lending.loans", record_id=loan.loan_id, action="UPDATE", changed_by=actor,
            new_value={"loan_status": loan.loan_status, "foreclosure_amount": payoff_amount},
        )
        self.db.commit()
        return loan

    def _transition_loan(self, loan: Loan, to_status: LoanStatus) -> None:
        LOAN_STATE_MACHINE.assert_allowed(loan.loan_status, to_status.value)
        loan.loan_status = to_status.value
