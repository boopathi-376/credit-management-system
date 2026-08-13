"""Applicant-facing offer actions: accept or decline an ACTIVE offer.

Accepting an offer doesn't disburse anything by itself — see
DisbursementService for that. This service only records the applicant's
decision on the offer itself.

A REFER decision creates its offer immediately, before a human reviewer
has looked at the application (see WorkflowService._apply_result) — so
accept() must refuse while the application is still PENDING_REVIEW.
Without that check, a customer could accept the priced offer before the
review happens; HumanReviewService.resolve() only ever looks for an
ACTIVE offer to promote on approval, so an already-ACCEPTED offer would
make that application permanently unapprovable (and, on a decline,
leaves an ACCEPTED offer stranded on a FINAL_DECLINED application,
since the decline cleanup path also only touches an ACTIVE offer).
Declining during review is unaffected by this: it still leaves the
application and offer in a matching declined state either way.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.core_engine.application_transitions import transition_application
from app.core_engine.enums import ApplicationStatus, OfferStatus
from app.core_engine.exceptions import CreditEngineError
from app.models.lending import LoanOffer
from app.repositories.application_repository import ApplicationRepository
from app.repositories.audit_repository import AuditRepository
from app.repositories.offer_repository import OfferRepository


class OfferService:
    def __init__(self, db: Session):
        self.db = db
        self.applications = ApplicationRepository(db)
        self.offers = OfferRepository(db)
        self.audit = AuditRepository(db)

    def accept(self, *, application_number: str, actor: str) -> LoanOffer:
        application, offer = self._get_active_offer(application_number)
        if application.status == ApplicationStatus.PENDING_REVIEW.value:
            raise CreditEngineError(
                f"Application {application_number!r} is still under manual review — "
                "the offer can't be accepted until a reviewer decides."
            )
        self.offers.accept(offer)
        self.audit.log(
            table_name="lending.loan_offers", record_id=offer.offer_id, action="UPDATE",
            changed_by=actor, new_value={"status": offer.status},
        )
        self.db.commit()
        return offer

    def decline(self, *, application_number: str, actor: str) -> LoanOffer:
        application, offer = self._get_active_offer(application_number)
        self.offers.decline(offer)
        transition_application(application, ApplicationStatus.DECLINED_BY_APPLICANT, self.applications)
        self.audit.log(
            table_name="lending.loan_offers", record_id=offer.offer_id, action="UPDATE",
            changed_by=actor, new_value={"status": offer.status, "application_status": application.status},
        )
        self.db.commit()
        return offer

    def _get_active_offer(self, application_number: str) -> tuple:
        application = self.applications.get_by_number(application_number)
        if application is None:
            raise CreditEngineError(f"No application {application_number!r}")
        offer = self.offers.get_active_for_application(application.application_id)
        if offer is None or offer.status != OfferStatus.ACTIVE.value:
            raise CreditEngineError(f"No active offer for application {application_number!r}")
        return application, offer
