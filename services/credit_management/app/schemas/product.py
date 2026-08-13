"""Request/response DTOs for the products and utility APIs."""
from __future__ import annotations

from pydantic import BaseModel


class ProductSummaryResponse(BaseModel):
    product_code: str
    product_name: str
    product_category: str
    currency_code: str | None


class ProductRulesResponse(BaseModel):
    """Reads live from the plugin's own modules — never a hand-maintained
    copy of the numbers in rules.py/pricing.py/decision.py. If a threshold
    changes in the plugin, this response changes with it automatically.
    """

    product_code: str
    input_schema: dict
    eligibility_constants: dict[str, float | int]
    decision_thresholds: dict[str, float]


class EmiCalculationRequest(BaseModel):
    principal: float
    annual_rate_pct: float
    tenure_months: int


class EmiCalculationResponse(BaseModel):
    emi: float
