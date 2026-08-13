"""Stage 03 — Cross-field Validation.

A genuine structural check for this product: the requested amount cannot
exceed the value of the property securing it (LTV > 100% is not a
"declined for risk" business decision, it's a structurally impossible
loan). The *actual* business LTV ceiling (80%) is a rules.py concern.
"""
from __future__ import annotations

from app.core_engine.dto import FieldError
from app.plugins.home_loan.schema import HomeLoanApplicationInput


def validate_cross_fields(data: HomeLoanApplicationInput) -> list[FieldError]:
    errors: list[FieldError] = []
    if data.requested_amount > data.property_value:
        errors.append(
            FieldError(
                field="requested_amount",
                message=(
                    f"requested_amount ({data.requested_amount:.2f}) cannot exceed property_value "
                    f"({data.property_value:.2f})"
                ),
            )
        )
    return errors
