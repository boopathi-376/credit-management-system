"""Tests for the explicit state transition graphs."""
import pytest

from app.core_engine.enums import ApplicationStatus as AS
from app.core_engine.enums import LoanStatus as LS
from app.core_engine.exceptions import InvalidStateTransition
from app.core_engine.state_machine import APPLICATION_STATE_MACHINE, LOAN_STATE_MACHINE


def test_application_happy_path_transitions_allowed():
    assert APPLICATION_STATE_MACHINE.is_allowed(AS.DRAFT, AS.SUBMITTED)
    assert APPLICATION_STATE_MACHINE.is_allowed(AS.SUBMITTED, AS.FINAL_APPROVED)
    assert APPLICATION_STATE_MACHINE.is_allowed(AS.SUBMITTED, AS.PENDING_REVIEW)
    assert APPLICATION_STATE_MACHINE.is_allowed(AS.PENDING_REVIEW, AS.FINAL_APPROVED)
    assert APPLICATION_STATE_MACHINE.is_allowed(AS.FINAL_APPROVED, AS.DISBURSED)


def test_application_terminal_states_have_no_outgoing_transitions():
    for terminal in (AS.REJECTED_INVALID_INPUT, AS.FINAL_DECLINED, AS.DISBURSED, AS.WITHDRAWN, AS.EXPIRED):
        assert APPLICATION_STATE_MACHINE.graph[terminal] == set()


def test_application_illegal_transition_raises():
    with pytest.raises(InvalidStateTransition):
        APPLICATION_STATE_MACHINE.assert_allowed(AS.FINAL_DECLINED, AS.DISBURSED)
    with pytest.raises(InvalidStateTransition):
        APPLICATION_STATE_MACHINE.assert_allowed(AS.DRAFT, AS.DISBURSED)


def test_loan_happy_path_and_npa_recovery():
    assert LOAN_STATE_MACHINE.is_allowed(LS.ACTIVE, LS.OVERDUE)
    assert LOAN_STATE_MACHINE.is_allowed(LS.OVERDUE, LS.NON_PERFORMING)
    assert LOAN_STATE_MACHINE.is_allowed(LS.NON_PERFORMING, LS.ACTIVE)  # recovery, not erased history
    assert LOAN_STATE_MACHINE.is_allowed(LS.NON_PERFORMING, LS.WRITTEN_OFF)


def test_loan_cannot_reactivate_after_write_off_or_closure():
    assert not LOAN_STATE_MACHINE.is_allowed(LS.WRITTEN_OFF, LS.ACTIVE)
    assert not LOAN_STATE_MACHINE.is_allowed(LS.CLOSED, LS.ACTIVE)
