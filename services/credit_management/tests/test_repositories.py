"""Repository-level lookup behavior not covered by the service/API tests —
currently just the case/whitespace normalization on the three user-typed
identifier lookups (customer number, application number, loan account
number). Found live: a chat user typing "cus-0000200" got told that
customer didn't exist, even though CUS-0000200 was a real row — a
case-sensitive exact match against a canonically-uppercase identifier.
"""
from app.repositories.application_repository import ApplicationRepository
from app.repositories.customer_repository import CustomerRepository
from app.repositories.loan_repository import LoanRepository


def test_customer_lookup_is_case_and_whitespace_insensitive(db_session):
    repo = CustomerRepository(db_session)
    canonical = repo.get_by_customer_number("CUS-0000001")
    assert canonical is not None
    assert repo.get_by_customer_number("cus-0000001").customer_id == canonical.customer_id
    assert repo.get_by_customer_number("  CUS-0000001  ").customer_id == canonical.customer_id


def test_application_lookup_is_case_and_whitespace_insensitive(db_session):
    repo = ApplicationRepository(db_session)
    application = repo.get_by_number("APP-0000001")
    assert application is not None
    assert repo.get_by_number("app-0000001").application_id == application.application_id
    assert repo.get_by_number("  APP-0000001  ").application_id == application.application_id


def test_loan_lookup_is_case_and_whitespace_insensitive(db_session):
    repo = LoanRepository(db_session)
    loan = repo.get_by_account_number("LN-0000001")
    assert loan is not None
    assert repo.get_by_account_number("ln-0000001").loan_id == loan.loan_id
    assert repo.get_by_account_number("  LN-0000001  ").loan_id == loan.loan_id
