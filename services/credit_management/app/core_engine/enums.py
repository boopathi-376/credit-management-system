"""Canonical status/outcome vocabularies for the credit management engine.

Each Enum is a `str` subclass so it serializes cleanly to/from the database
(a plain VARCHAR) and JSON without a converter. These are the *only* valid
values the state machines in `state_machine.py` will accept — see that
module for the transition graph.
"""
from __future__ import annotations

from enum import Enum


class ProductCode(str, Enum):
    PERSONAL_LOAN = "PERSONAL_LOAN"
    HOME_LOAN = "HOME_LOAN"
    VEHICLE_LOAN = "VEHICLE_LOAN"
    EDUCATION_LOAN = "EDUCATION_LOAN"


class ApplicationStatus(str, Enum):
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    REJECTED_INVALID_INPUT = "REJECTED_INVALID_INPUT"
    PENDING_REVIEW = "PENDING_REVIEW"
    FINAL_APPROVED = "FINAL_APPROVED"
    FINAL_DECLINED = "FINAL_DECLINED"
    DISBURSED = "DISBURSED"
    DECLINED_BY_APPLICANT = "DECLINED_BY_APPLICANT"
    WITHDRAWN = "WITHDRAWN"
    EXPIRED = "EXPIRED"

    @property
    def is_terminal(self) -> bool:
        return self in _APPLICATION_TERMINAL_STATES


_APPLICATION_TERMINAL_STATES = {
    ApplicationStatus.REJECTED_INVALID_INPUT,
    ApplicationStatus.FINAL_DECLINED,
    ApplicationStatus.DISBURSED,
    ApplicationStatus.DECLINED_BY_APPLICANT,
    ApplicationStatus.WITHDRAWN,
    ApplicationStatus.EXPIRED,
}


class LoanStatus(str, Enum):
    ACTIVE = "ACTIVE"
    OVERDUE = "OVERDUE"
    NON_PERFORMING = "NON_PERFORMING"
    CLOSED = "CLOSED"
    WRITTEN_OFF = "WRITTEN_OFF"

    @property
    def is_terminal(self) -> bool:
        return self in {LoanStatus.CLOSED, LoanStatus.WRITTEN_OFF}


class DecisionOutcome(str, Enum):
    APPROVE = "APPROVE"
    REFER = "REFER"
    DECLINE = "DECLINE"


class ReviewStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    DECLINED = "DECLINED"


class OfferStatus(str, Enum):
    ACTIVE = "ACTIVE"
    ACCEPTED = "ACCEPTED"
    DECLINED = "DECLINED"
    EXPIRED = "EXPIRED"
