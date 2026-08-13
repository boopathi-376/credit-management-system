"""The one place that mutates LoanApplication.status.

Every service that moves an application forward (WorkflowService,
HumanReviewService, and future OfferService/lifecycle sweeps) calls this
instead of each reimplementing "check the state machine, set the status,
touch updated_at" — the same duplication the repository layer's design
already avoids for queries, applied here to state transitions.
"""
from __future__ import annotations

from app.core_engine.enums import ApplicationStatus
from app.core_engine.state_machine import APPLICATION_STATE_MACHINE
from app.models.lending import LoanApplication
from app.repositories.application_repository import ApplicationRepository


def transition_application(
    application: LoanApplication, to_status: ApplicationStatus, applications: ApplicationRepository
) -> None:
    APPLICATION_STATE_MACHINE.assert_allowed(application.status, to_status.value)
    application.status = to_status.value
    applications.touch(application)
