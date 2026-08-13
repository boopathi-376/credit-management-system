"""Stage 01 — Input Schema. Loose sanity bounds only; see rules.py for the
actual business eligibility bounds.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class HomeLoanApplicationInput(BaseModel):
    requested_amount: float = Field(gt=0)
    requested_tenure_months: int = Field(ge=12, le=360)
    credit_score: int = Field(ge=300, le=900)
    other_monthly_obligations: float = Field(ge=0, default=0.0)

    property_value: float = Field(gt=0)
    property_address: str = Field(min_length=1)
    title_verified: bool
