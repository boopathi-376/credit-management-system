"""Stage 10 — Pricing: LTV-banded rate card. Only runs when decision is
APPROVE.
"""
from __future__ import annotations

from app.core_engine.calculations import calculate_emi, calculate_ltv
from app.core_engine.dto import PricingResult

_LTV_BANDS = (
    (0.50, 8.00),
    (0.65, 8.50),
    (0.80, 9.25),
)
_PROCESSING_FEE_RATE = 0.005  # lower than unsecured products — collateral reduces risk
_PROCESSING_FEE_FLOOR = 2_000.0


def price(*, principal: float, tenure_months: int, property_value: float) -> PricingResult:
    ltv = calculate_ltv(principal, property_value)
    rate = next(rate for ceiling, rate in _LTV_BANDS if ltv <= ceiling)
    emi = calculate_emi(principal, rate, tenure_months)
    fee = max(_PROCESSING_FEE_FLOOR, round(principal * _PROCESSING_FEE_RATE, 2))
    return PricingResult(priced_rate_pct=rate, emi_at_priced_rate=emi, processing_fee=fee, other_terms={})
