"""Stage 01 — Input Schema.

Note: this product's master.products.product_code in the database is
"AUTO_LOAN" (seeded before this spec's "Vehicle Loan" naming existed) —
see plugin.py's `db_product_code` override. The plugin's public
product_code stays VEHICLE_LOAN, matching the spec.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class VehicleLoanApplicationInput(BaseModel):
    requested_amount: float = Field(gt=0)
    requested_tenure_months: int = Field(ge=6, le=84)
    credit_score: int = Field(ge=300, le=900)
    other_monthly_obligations: float = Field(ge=0, default=0.0)

    vehicle_make: str = Field(min_length=1)
    vehicle_model: str = Field(min_length=1)
    vehicle_value: float = Field(gt=0)
    vehicle_age_years: float = Field(ge=0, le=30)
    dealer_reference: str = Field(min_length=1)
