"""Stage 03 — Cross-field Validation.

Personal loan is unsecured with no collateral/co-applicant fields, so it
has no genuine cross-field structural check beyond what schema.py's type
bounds already express — this stage exists (every product runs the same
pipeline) but is honestly a pass-through here rather than inventing a
check the product doesn't need. Compare to home_loan/validation.py, which
has a real one (requested amount vs. property value).
"""
from __future__ import annotations

from app.core_engine.dto import FieldError
from app.plugins.personal_loan.schema import PersonalLoanApplicationInput


def validate_cross_fields(data: PersonalLoanApplicationInput) -> list[FieldError]:
    return []
