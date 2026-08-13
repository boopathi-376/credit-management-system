"""Data transfer objects passed between plugin stages and out to the service
layer. These are plain Pydantic models — no DB or business logic — so every
stage can be unit tested by constructing/inspecting them directly.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.core_engine.enums import DecisionOutcome


class FieldError(BaseModel):
    field: str
    message: str


class RuleCheckResult(BaseModel):
    """One rule's outcome. A DECLINE must always be explainable as a list
    of these — never a bare boolean.
    """

    rule_name: str
    passed: bool
    detail: str


class FinancialSnapshot(BaseModel):
    """The numbers stage 05 computed, at the *indicative* rate — never
    persisted to the database as columns; this travels with the response
    and, when a decision is made, gets logged into the audit trail as part
    of that decision event.
    """

    monthly_income: float
    existing_monthly_debt: float
    emi: float
    foir: float
    dti: float
    ltv: float | None = None
    indicative_rate_pct: float


class PricingResult(BaseModel):
    priced_rate_pct: float
    emi_at_priced_rate: float
    processing_fee: float
    other_terms: dict = Field(default_factory=dict)


class PluginResult(BaseModel):
    """The single return value of `Plugin.process()`."""

    model_config = ConfigDict(frozen=True)

    is_valid: bool
    validation_errors: list[FieldError] = Field(default_factory=list)

    decision: DecisionOutcome | None = None
    rule_results: list[RuleCheckResult] = Field(default_factory=list)
    financial: FinancialSnapshot | None = None
    rationale: str | None = None
    pricing: PricingResult | None = None

    def failed_rules(self) -> list[RuleCheckResult]:
        return [r for r in self.rule_results if not r.passed]
