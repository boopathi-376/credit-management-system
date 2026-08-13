"""Stage 01 — Input Schema.

Loose sanity bounds only: type/range checks a human could never legitimately
violate. Business eligibility (age 21-60, income floor, etc.) belongs to
stage 04 (rules.py), not here — this schema would happily accept a
19-year-old applicant; rules.py is what declines them. Keeping the two
layers separate is deliberate, not a gap to "simplify" away.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class PersonalLoanApplicationInput(BaseModel):
    requested_amount: float = Field(gt=0)
    requested_tenure_months: int = Field(ge=6, le=84)
    credit_score: int = Field(ge=300, le=900)
    other_monthly_obligations: float = Field(ge=0, default=0.0)
