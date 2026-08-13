"""Stage 01 — Input Schema.

Entirely co-applicant-qualified: the applicant (student) contributes only
identity and institution/course facts; every income/credit field is the
co-applicant's. There is deliberately no applicant income/employment field
here — see rules.py and financial.py for why that's correct, not missing.
"""
from __future__ import annotations

from pydantic import BaseModel, Field, model_validator


class EducationLoanApplicationInput(BaseModel):
    requested_amount: float = Field(gt=0)
    requested_tenure_months: int = Field(ge=12, le=180)

    institution_name: str = Field(min_length=1)
    institution_recognized: bool
    course_name: str = Field(min_length=1)
    course_duration_months: int = Field(gt=0)
    admission_confirmed: bool
    moratorium_months: int = Field(ge=0)

    co_applicant_name: str = Field(min_length=1)
    co_applicant_monthly_income: float = Field(gt=0)
    co_applicant_credit_score: int = Field(ge=300, le=900)
    co_applicant_existing_monthly_debt: float = Field(ge=0, default=0.0)

    @model_validator(mode="after")
    def _tenure_covers_moratorium(self) -> "EducationLoanApplicationInput":
        # Not a business rule (that's rules.py's job) — a plain structural
        # fact: the repayment tenure has to be at least as long as the
        # moratorium period sitting inside it.
        if self.moratorium_months > self.requested_tenure_months:
            raise ValueError("moratorium_months cannot exceed requested_tenure_months")
        return self
