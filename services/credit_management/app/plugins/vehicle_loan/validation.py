"""Stage 03 — Cross-field Validation.

Same structural principle as home_loan: you cannot borrow more than the
asset is worth. The business LTV ceiling (85%) is a rules.py concern.
"""
from __future__ import annotations

from app.core_engine.dto import FieldError
from app.plugins.vehicle_loan.schema import VehicleLoanApplicationInput


def validate_cross_fields(data: VehicleLoanApplicationInput) -> list[FieldError]:
    errors: list[FieldError] = []
    if data.requested_amount > data.vehicle_value:
        errors.append(
            FieldError(
                field="requested_amount",
                message=(
                    f"requested_amount ({data.requested_amount:.2f}) cannot exceed vehicle_value "
                    f"({data.vehicle_value:.2f})"
                ),
            )
        )
    return errors
