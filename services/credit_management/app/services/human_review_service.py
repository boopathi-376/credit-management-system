"""Resolves a PENDING_REVIEW application — the only way that status ever
moves forward. A human reviewer approves or declines; nothing else does.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from app.core_engine.application_transitions import transition_application
from app.core_engine.enums import ApplicationStatus
from app.core_engine.exceptions import CreditEngineError
from app.models.lending import LoanApplication
from app.repositories.application_repository import ApplicationRepository
from app.repositories.audit_repository import AuditRepository
from app.repositories.offer_repository import OfferRepository
from app.repositories.review_repository import ReviewRepository


class NoPendingReviewError(CreditEngineError):
    def __init__(self, application_number: str):
        self.application_number = application_number
        super().__init__(f"No pending review for application {application_number!r}")


class HumanReviewService:
    def __init__(self, db: Session):
        self.db = db
        self.applications = ApplicationRepository(db)
        self.reviews = ReviewRepository(db)
        self.offers = OfferRepository(db)
        self.audit = AuditRepository(db)

    def resolve(
        self, *, application_number: str, approved: bool, reviewer_id: int, comments: str | None, actor: str
    ) -> LoanApplication:
        application = self.applications.get_by_number(application_number)
        if application is None:
            raise CreditEngineError(f"No application {application_number!r}")

        review = self.reviews.get_pending_for_application(application.application_id)
        if review is None:
            raise NoPendingReviewError(application_number)

        self.reviews.resolve(review, approved=approved, reviewer_id=reviewer_id, comments=comments)

        to_status = ApplicationStatus.FINAL_APPROVED if approved else ApplicationStatus.FINAL_DECLINED
        transition_application(application, to_status, applications=self.applications)
        application.decision_by = reviewer_id
        application.decision_date = dt.datetime.utcnow()

        active_offer = self.offers.get_active_for_application(application.application_id)
        if approved:
            # WorkflowService creates the offer at submit time for every
            # REFER whose rules passed (see its docstring) — if one isn't
            # here, pricing genuinely couldn't be computed and there is
            # nothing to disburse against.
            if active_offer is None:
                raise CreditEngineError(
                    f"Application {application_number!r} approved but has no computed offer to activate"
                )
        else:
            application.rejection_reason = comments or "Declined by human reviewer"
            if active_offer is not None:
                self.offers.decline(active_offer)

        self.audit.log(
            table_name="lending.application_reviews",
            record_id=review.review_id,
            action="UPDATE",
            changed_by=actor,
            new_value={"status": review.status, "approved": approved, "reviewer_id": reviewer_id, "comments": comments},
        )

        self.db.commit()
        return application
