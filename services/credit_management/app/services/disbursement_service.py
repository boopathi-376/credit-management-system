"""Turns an accepted offer into an actual loan: creates the loan +
amortization schedule, posts the disbursement to the ledger, and marks the
application DISBURSED — all in one committed transaction.

Idempotent on application_number: a retried call for an application that
already has a loan just returns that loan rather than disbursing twice.
Disbursement is blocked by the account's own state (frozen/closed) or
unverified KYC independently of how strong the credit decision was —
neither check is something a good FOIR overrides.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from app.core_engine.application_transitions import transition_application
from app.core_engine.enums import ApplicationStatus
from app.core_engine.exceptions import CreditEngineError, InsufficientFundsOrFrozenAccount, InvalidStateTransition
from app.models.core import Account, Customer
from app.models.lending import Loan
from app.repositories.application_repository import ApplicationRepository
from app.repositories.audit_repository import AuditRepository
from app.repositories.ledger_repository import LedgerRepository
from app.repositories.loan_repository import LoanRepository
from app.repositories.offer_repository import OfferRepository


class DisbursementService:
    def __init__(self, db: Session):
        self.db = db
        self.applications = ApplicationRepository(db)
        self.offers = OfferRepository(db)
        self.loans = LoanRepository(db)
        self.ledger = LedgerRepository(db)
        self.audit = AuditRepository(db)

    def disburse(
        self, *, application_number: str, disbursement_account_id: int, channel_code: str, actor: str
    ) -> Loan:
        application = self.applications.get_by_number(application_number)
        if application is None:
            raise CreditEngineError(f"No application {application_number!r}")

        if application.loan is not None:
            return application.loan  # already disbursed — idempotent no-op

        if application.status != ApplicationStatus.FINAL_APPROVED.value:
            raise InvalidStateTransition("Application", application.status, "DISBURSE")

        offer = self.offers.get_accepted_for_application(application.application_id)
        if offer is None:
            raise CreditEngineError(f"Application {application_number!r} has no accepted offer to disburse against")

        account = self.db.get(Account, disbursement_account_id)
        if account is None or account.customer_id != application.customer_id:
            raise CreditEngineError(
                f"Account {disbursement_account_id} does not belong to customer {application.customer_id}"
            )
        if not account.is_disbursable():
            raise InsufficientFundsOrFrozenAccount(
                f"Account {account.account_number} is {account.account_status}, cannot receive disbursement"
            )

        customer = self.db.get(Customer, application.customer_id)
        kyc = customer.latest_kyc()
        if kyc is None or kyc.kyc_status != "VERIFIED":
            raise InsufficientFundsOrFrozenAccount(
                f"Customer {application.customer_id} KYC is not VERIFIED — disbursement blocked"
            )

        disbursed_at = dt.datetime.utcnow()
        loan = self.loans.create_from_offer(
            application_id=application.application_id,
            customer_id=application.customer_id,
            disbursement_account_id=disbursement_account_id,
            product_id=application.product_id,
            principal=offer.offered_amount,
            annual_rate_pct=offer.interest_rate,
            tenure_months=offer.tenure_months,
            disbursed_at=disbursed_at,
        )

        self.ledger.post(
            account_id=disbursement_account_id,
            transaction_type_code="LOAN_DISBURSEMENT",
            channel_code=channel_code,
            amount=offer.offered_amount,
            txn_reference=f"DISB-{loan.loan_account_number}",
            value_date=disbursed_at.date(),
        )

        transition_application(application, ApplicationStatus.DISBURSED, self.applications)

        self.audit.log(
            table_name="lending.loans", record_id=loan.loan_id, action="INSERT", changed_by=actor,
            new_value={
                "loan_account_number": loan.loan_account_number, "principal_amount": float(loan.principal_amount),
                "application_number": application_number,
            },
        )
        self.db.commit()
        return loan
