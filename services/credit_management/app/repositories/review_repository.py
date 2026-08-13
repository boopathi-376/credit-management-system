"""Persistence for lending.application_reviews — the human review queue.

Append-only in spirit: an application can accumulate more than one review
row over its life (escalated, re-referred), which is the real audit trail
a compliance reviewer expects, not a single mutable status field.
"""
from __future__ import annotations

import datetime as dt

from app.core_engine.enums import ReviewStatus
from app.models.lending import ApplicationReview
from app.repositories.base import BaseRepository


class ReviewRepository(BaseRepository[ApplicationReview]):
    model = ApplicationReview

    def create(self, *, application_id: int, reason: str, assigned_to: int | None = None) -> ApplicationReview:
        review = ApplicationReview(
            application_id=application_id,
            assigned_to=assigned_to,
            reason=reason,
            status=ReviewStatus.PENDING.value,
            created_at=dt.datetime.utcnow(),
        )
        return self.add(review)

    def get_pending_for_application(self, application_id: int) -> ApplicationReview | None:
        return (
            self.db.query(ApplicationReview)
            .filter(
                ApplicationReview.application_id == application_id,
                ApplicationReview.status == ReviewStatus.PENDING.value,
            )
            .order_by(ApplicationReview.created_at.desc())
            .first()
        )

    def list_pending(self, limit: int = 100) -> list[ApplicationReview]:
        return (
            self.db.query(ApplicationReview)
            .filter(ApplicationReview.status == ReviewStatus.PENDING.value)
            .order_by(ApplicationReview.created_at)
            .limit(limit)
            .all()
        )

    def resolve(self, review: ApplicationReview, *, approved: bool, reviewer_id: int, comments: str | None) -> None:
        review.status = ReviewStatus.APPROVED.value if approved else ReviewStatus.DECLINED.value
        review.resolved_by = reviewer_id
        review.reviewer_comments = comments
        review.resolved_at = dt.datetime.utcnow()
