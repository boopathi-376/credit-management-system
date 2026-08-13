"""Explicit state transition graphs for Application and Loan.

Every legal transition is listed here, once. Any code path that wants to
move an application or loan from one status to another must go through
`StateMachine.assert_allowed()` first — that's what makes "an application
sat untouched past a timeout" or "a channel bypassed validation" structurally
impossible to get wrong silently: an illegal transition raises immediately
instead of writing a status the rest of the system doesn't know how to
handle.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.core_engine.enums import ApplicationStatus as AS
from app.core_engine.enums import LoanStatus as LS
from app.core_engine.exceptions import InvalidStateTransition


@dataclass(frozen=True)
class StateMachine:
    """A directed graph of {from_state: {allowed to_states}}."""

    name: str
    graph: dict[str, set[str]] = field(default_factory=dict)

    def assert_allowed(self, from_state: str, to_state: str) -> None:
        allowed = self.graph.get(from_state, set())
        if to_state not in allowed:
            raise InvalidStateTransition(self.name, from_state, to_state)

    def is_allowed(self, from_state: str, to_state: str) -> bool:
        return to_state in self.graph.get(from_state, set())


# ---------------------------------------------------------------------------
# Application state machine
# ---------------------------------------------------------------------------
_WITHDRAWABLE = {AS.DRAFT, AS.SUBMITTED, AS.PENDING_REVIEW, AS.FINAL_APPROVED}
_EXPIRABLE = {AS.DRAFT, AS.SUBMITTED, AS.PENDING_REVIEW, AS.FINAL_APPROVED}

APPLICATION_STATE_MACHINE = StateMachine(
    name="Application",
    graph={
        AS.DRAFT: {AS.SUBMITTED, AS.WITHDRAWN, AS.EXPIRED},
        AS.SUBMITTED: {
            AS.REJECTED_INVALID_INPUT,
            AS.FINAL_APPROVED,
            AS.FINAL_DECLINED,
            AS.PENDING_REVIEW,
            AS.WITHDRAWN,
            AS.EXPIRED,
        },
        AS.PENDING_REVIEW: {AS.FINAL_APPROVED, AS.FINAL_DECLINED, AS.WITHDRAWN, AS.EXPIRED},
        AS.FINAL_APPROVED: {AS.DISBURSED, AS.DECLINED_BY_APPLICANT, AS.WITHDRAWN, AS.EXPIRED},
        # Terminal states have no outgoing transitions.
        AS.REJECTED_INVALID_INPUT: set(),
        AS.FINAL_DECLINED: set(),
        AS.DISBURSED: set(),
        AS.DECLINED_BY_APPLICANT: set(),
        AS.WITHDRAWN: set(),
        AS.EXPIRED: set(),
    },
)

# ---------------------------------------------------------------------------
# Loan state machine (post-disbursement)
# ---------------------------------------------------------------------------
LOAN_STATE_MACHINE = StateMachine(
    name="Loan",
    graph={
        LS.ACTIVE: {LS.OVERDUE, LS.CLOSED},
        LS.OVERDUE: {LS.ACTIVE, LS.NON_PERFORMING, LS.CLOSED},
        LS.NON_PERFORMING: {LS.ACTIVE, LS.WRITTEN_OFF},
        LS.CLOSED: set(),
        LS.WRITTEN_OFF: set(),
    },
)
