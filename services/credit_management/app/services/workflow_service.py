"""Orchestrates one application submission: calls the router, persists the
outcome, creates a review or offer as needed, and writes the audit trail
— all as one committed unit of work.

This is the service-layer wrapper the architecture report insists on:
`workflow_engine.route()` itself does no persistence and no error
handling, so every channel that wants those things goes through a service
like this one, never around it.
"""
from __future__ import annotations

import datetime as dt
from typing import NamedTuple

from sqlalchemy.orm import Session

from app.core_engine.application_transitions import transition_application
from app.core_engine.dto import PluginResult
from app.core_engine.enums import ApplicationStatus, DecisionOutcome
from app.core_engine.exceptions import UnknownProductCode
from app.core_engine.plugin_registry import get_registry
from app.core_engine.workflow_engine import route
from app.models.lending import LoanApplication
from app.repositories.application_repository import ApplicationRepository
from app.repositories.audit_repository import AuditRepository
from app.repositories.offer_repository import OfferRepository
from app.repositories.product_repository import ProductRepository
from app.repositories.review_repository import ReviewRepository


class SubmissionOutcome(NamedTuple):
    """What submit_application() hands back: the persisted application row
    plus the full decision detail (rule-by-rule results, FOIR/DTI, and the
    plain-language rationale) that would otherwise only live in the audit
    log — an applicant or officer needs to see *why*, not just the status.
    """

    application: LoanApplication
    result: PluginResult


class WorkflowService:
    def __init__(self, db: Session, *, application_expiry_days: int, offer_validity_days: int):
        self.db = db
        self.applications = ApplicationRepository(db)
        self.reviews = ReviewRepository(db)
        self.offers = OfferRepository(db)
        self.products = ProductRepository(db)
        self.audit = AuditRepository(db)
        self._application_expiry_days = application_expiry_days
        self._offer_validity_days = offer_validity_days

    def submit_application(
        self, *, customer_id: int, product_code: str, raw_application: dict, actor: str
    ) -> SubmissionOutcome:
        plugin = get_registry().get(product_code)  # raises UnknownProductCode for a bad code

        product = self.products.get_by_code(plugin.db_product_code)
        if product is None:
            raise UnknownProductCode(product_code)

        application = self.applications.create(
            customer_id=customer_id,
            product_id=product.product_id,
            requested_amount=raw_application.get("requested_amount", 0),
            requested_tenure_months=raw_application.get("requested_tenure_months"),
            application_payload=raw_application,
            expires_at=dt.datetime.utcnow() + dt.timedelta(days=self._application_expiry_days),
        )
        transition_application(application, ApplicationStatus.SUBMITTED, applications=self.applications)

        result = route(product_code, raw_application, customer_id=customer_id, db=self.db)
        self._apply_result(application, result, actor)

        self.db.commit()
        return SubmissionOutcome(application=application, result=result)

    def withdraw_application(self, *, application_number: str, actor: str) -> LoanApplication:
        application = self.applications.get_by_number(application_number)
        if application is None:
            raise ValueError(f"No application {application_number!r}")

        transition_application(application, ApplicationStatus.WITHDRAWN, applications=self.applications)
        application.withdrawn_at = dt.datetime.utcnow()

        active_offer = self.offers.get_active_for_application(application.application_id)
        if active_offer is not None:
            self.offers.decline(active_offer)

        self.audit.log(
            table_name="lending.loan_applications", record_id=application.application_id, action="UPDATE",
            changed_by=actor, new_value={"status": application.status},
        )
        self.db.commit()
        return application

    def _apply_result(self, application: LoanApplication, result: PluginResult, actor: str) -> None:
        if not result.is_valid:
            transition_application(application, ApplicationStatus.REJECTED_INVALID_INPUT, applications=self.applications)
            application.rejection_reason = "; ".join(f"{e.field}: {e.message}" for e in result.validation_errors)
            self.audit.log(
                table_name="lending.loan_applications",
                record_id=application.application_id,
                action="UPDATE",
                changed_by=actor,
                new_value={"status": application.status, "errors": [e.model_dump() for e in result.validation_errors]},
            )
            return

        application.decision_date = dt.datetime.utcnow()

        if result.decision == DecisionOutcome.DECLINE:
            transition_application(application, ApplicationStatus.FINAL_DECLINED, applications=self.applications)
            application.rejection_reason = result.rationale
        elif result.decision == DecisionOutcome.REFER:
            transition_application(application, ApplicationStatus.PENDING_REVIEW, applications=self.applications)
            self.reviews.create(application_id=application.application_id, reason=result.rationale)
            if result.pricing is not None:
                self._create_offer(application, result)
        elif result.decision == DecisionOutcome.APPROVE:
            transition_application(application, ApplicationStatus.FINAL_APPROVED, applications=self.applications)
            self._create_offer(application, result)

        self._log_decision(application, result, actor)

    def _create_offer(self, application: LoanApplication, result: PluginResult) -> None:
        self.offers.create(
            application_id=application.application_id,
            offered_amount=application.requested_amount,
            tenure_months=application.requested_tenure_months,
            pricing=result.pricing,
            validity_days=self._offer_validity_days,
        )

    def _log_decision(self, application: LoanApplication, result: PluginResult, actor: str) -> None:
        self.audit.log(
            table_name="lending.loan_applications",
            record_id=application.application_id,
            action="UPDATE",
            changed_by=actor,
            new_value={
                "status": application.status,
                "decision": result.decision.value if result.decision else None,
                "rule_results": [r.model_dump() for r in result.rule_results],
                "financial": result.financial.model_dump() if result.financial else None,
                "rationale": result.rationale,
            },
        )
