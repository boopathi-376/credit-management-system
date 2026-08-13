"""Typed exceptions for the credit engine.

Every one of these is caught at a specific boundary (the API layer, or a
plugin's own `process()` wrapper) and translated into a clean response —
none of them should ever surface to a caller as a raw traceback.
"""
from __future__ import annotations


class CreditEngineError(Exception):
    """Base class for every exception this engine raises deliberately."""


class UnknownProductCode(CreditEngineError):
    """Raised by the plugin registry when asked to look up a product code
    that has no registered plugin. Caught at the API boundary and turned
    into a 404, never a raw KeyError.
    """

    def __init__(self, product_code: str):
        self.product_code = product_code
        super().__init__(f"No plugin registered for product_code={product_code!r}")


class ApplicationValidationError(CreditEngineError):
    """Raised by a plugin's schema/validation stages. Carries field-level
    errors so the caller gets an actionable response, not a stack trace.
    Caught inside the plugin's own `process()` — never propagates past it.
    """

    def __init__(self, errors: list[dict[str, str]]):
        self.errors = errors
        super().__init__(f"{len(errors)} field error(s)")


class InvalidStateTransition(CreditEngineError):
    """Raised when code attempts a state transition the state machine does
    not allow (e.g. trying to disburse an application that isn't
    FINAL_APPROVED, or reviewing an application that isn't PENDING_REVIEW).
    """

    def __init__(self, entity: str, from_state: str, event: str):
        self.entity = entity
        self.from_state = from_state
        self.event = event
        super().__init__(f"{entity}: cannot apply event {event!r} from state {from_state!r}")


class DuplicateOperationError(CreditEngineError):
    """Raised when an idempotency check finds an operation has already been
    performed (e.g. disbursing an application that already has a loan, or
    recording a payment with a reference that's already been used).
    """


class CustomerNotFound(CreditEngineError):
    def __init__(self, customer_id: int):
        self.customer_id = customer_id
        super().__init__(f"No customer with customer_id={customer_id}")


class InsufficientFundsOrFrozenAccount(CreditEngineError):
    """Raised when disbursement is blocked by the account's own state
    (frozen/closed) — a credit decision, however strong, never overrides
    this.
    """
