"""Stage 03 — Cross-field Validation.

The moratorium must cover at least the course duration — a student
shouldn't owe EMIs before they've graduated. This is validation, not a
rules.py eligibility rule, because it's a structural fact about the
schedule, not a risk-based accept/decline judgment.
"""
from __future__ import annotations

from app.core_engine.dto import FieldError
from app.plugins.education_loan.schema import EducationLoanApplicationInput


def validate_cross_fields(data: EducationLoanApplicationInput) -> list[FieldError]:
    errors: list[FieldError] = []
    if data.moratorium_months < data.course_duration_months:
        errors.append(
            FieldError(
                field="moratorium_months",
                message=(
                    f"moratorium_months ({data.moratorium_months}) must be at least course_duration_months "
                    f"({data.course_duration_months})"
                ),
            )
        )
    return errors
