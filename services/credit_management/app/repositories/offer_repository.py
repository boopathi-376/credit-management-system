"""Persistence for lending.loan_offers.

A formal, time-bound document distinct from the application — real banks
issue more than one over an application's life (a counter-offer, a
revised-rate offer). Only an ACTIVE offer can be accepted; accepting one
supersedes any other ACTIVE offer on the same application.
"""
from __future__ import annotations

import datetime as dt

from app.core_engine.dto import PricingResult
from app.core_engine.enums import OfferStatus
from app.models.lending import LoanOffer
from app.repositories.base import BaseRepository


class OfferRepository(BaseRepository[LoanOffer]):
    model = LoanOffer

    def create(
        self,
        *,
        application_id: int,
        offered_amount: float,
        tenure_months: int,
        pricing: PricingResult,
        validity_days: int,
    ) -> LoanOffer:
        now = dt.datetime.utcnow()
        offer = LoanOffer(
            application_id=application_id,
            offered_amount=offered_amount,
            interest_rate=pricing.priced_rate_pct,
            tenure_months=tenure_months,
            emi_amount=pricing.emi_at_priced_rate,
            processing_fee=pricing.processing_fee,
            other_terms=pricing.other_terms,
            status=OfferStatus.ACTIVE.value,
            created_at=now,
            expires_at=now + dt.timedelta(days=validity_days),
        )
        return self.add(offer)

    def get_active_for_application(self, application_id: int) -> LoanOffer | None:
        return (
            self.db.query(LoanOffer)
            .filter(LoanOffer.application_id == application_id, LoanOffer.status == OfferStatus.ACTIVE.value)
            .order_by(LoanOffer.created_at.desc())
            .first()
        )

    def get_accepted_for_application(self, application_id: int) -> LoanOffer | None:
        return (
            self.db.query(LoanOffer)
            .filter(LoanOffer.application_id == application_id, LoanOffer.status == OfferStatus.ACCEPTED.value)
            .order_by(LoanOffer.accepted_at.desc())
            .first()
        )

    def list_expiry_candidates(self, as_of: dt.datetime) -> list[LoanOffer]:
        return (
            self.db.query(LoanOffer)
            .filter(LoanOffer.status == OfferStatus.ACTIVE.value, LoanOffer.expires_at < as_of)
            .all()
        )

    def accept(self, offer: LoanOffer) -> None:
        offer.status = OfferStatus.ACCEPTED.value
        offer.accepted_at = dt.datetime.utcnow()

    def decline(self, offer: LoanOffer) -> None:
        offer.status = OfferStatus.DECLINED.value

    def expire(self, offer: LoanOffer) -> None:
        offer.status = OfferStatus.EXPIRED.value
