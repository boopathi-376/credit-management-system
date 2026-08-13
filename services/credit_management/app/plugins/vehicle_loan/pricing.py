"""Stage 10 — Pricing: vehicle-age-banded rate card (depreciation-tiered).
Only runs when decision is APPROVE.
"""
from __future__ import annotations

from app.core_engine.calculations import calculate_emi
from app.core_engine.dto import PricingResult

_AGE_BANDS = (
    (2.0, 9.50),
    (5.0, 11.00),
    (8.0, 13.50),
)
_PROCESSING_FEE_RATE = 0.0075
_PROCESSING_FEE_FLOOR = 1_000.0


def price(*, principal: float, tenure_months: int, vehicle_age_years: float) -> PricingResult:
    rate = next(rate for ceiling, rate in _AGE_BANDS if vehicle_age_years <= ceiling)
    emi = calculate_emi(principal, rate, tenure_months)
    fee = max(_PROCESSING_FEE_FLOOR, round(principal * _PROCESSING_FEE_RATE, 2))
    return PricingResult(priced_rate_pct=rate, emi_at_priced_rate=emi, processing_fee=fee, other_terms={})
