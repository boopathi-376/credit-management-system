"""Persistence for lending.loan_applications.

Owns the application row itself. Its two child record types
(ApplicationReview, LoanOffer) are owned by ReviewRepository and
OfferRepository respectively — each is its own aggregate with its own
lifecycle, not a field bag on the application.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from app.core_engine.enums import ApplicationStatus
from app.models.lending import LoanApplication
from app.repositories.base import BaseRepository


class ApplicationRepository(BaseRepository[LoanApplication]):
    model = LoanApplication

    def create(
        self,
        *,
        customer_id: int,
        product_id: int,
        requested_amount: float,
        requested_tenure_months: int | None,
        application_payload: dict,
        expires_at: dt.datetime,
    ) -> LoanApplication:
        now = dt.datetime.utcnow()
        application = LoanApplication(
            application_number="",  # backfilled below once the PK exists
            customer_id=customer_id,
            product_id=product_id,
            requested_amount=requested_amount,
            requested_tenure_months=requested_tenure_months,
            application_date=now,
            status=ApplicationStatus.DRAFT.value,
            application_payload=application_payload,
            expires_at=expires_at,
            updated_at=now,
        )
        self.add(application)  # flush assigns application_id
        application.application_number = f"APP-{application.application_id:07d}"
        self.db.flush()
        return application

    def get_by_number(self, application_number: str) -> LoanApplication | None:
        # See CustomerRepository.get_by_customer_number for why this
        # normalizes before the exact match — same case-sensitivity gap,
        # same canonical-uppercase identifier format (APP-0000001).
        normalized = application_number.strip().upper()
        return (
            self.db.query(LoanApplication)
            .filter(LoanApplication.application_number == normalized)
            .first()
        )

    def list_by_customer(self, customer_id: int) -> list[LoanApplication]:
        return (
            self.db.query(LoanApplication)
            .filter(LoanApplication.customer_id == customer_id)
            .order_by(LoanApplication.application_date.desc())
            .all()
        )

    def list_expiry_candidates(self, as_of: dt.datetime, non_terminal_statuses: list[str]) -> list[LoanApplication]:
        """Applications past their expiry deadline that are still in a
        non-terminal status — what the expiry sweep operates on.
        """
        return (
            self.db.query(LoanApplication)
            .filter(
                LoanApplication.status.in_(non_terminal_statuses),
                LoanApplication.expires_at.isnot(None),
                LoanApplication.expires_at < as_of,
            )
            .all()
        )

    def touch(self, application: LoanApplication) -> None:
        """Call after mutating an application's fields directly, before the
        service layer's transaction commits — keeps updated_at honest.
        """
        application.updated_at = dt.datetime.utcnow()
