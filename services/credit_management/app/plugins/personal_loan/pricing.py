"""Stage 10 — Pricing: the actual rate card, credit-score-banded.

Only runs when the decision is APPROVE. May differ from stage 05's flat
14.0% indicative rate — this is the rate that ends up on the offer.

Processing fee (1% of principal, floor 500) is not specified anywhere in
the source report — a reasonable default, called out here rather than
silently invented, and easy to change in one place if the bank has an
actual fee schedule.
"""
from __future__ import annotations

from app.core_engine.calculations import calculate_emi
from app.core_engine.dto import PricingResult

_RATE_BANDS = (
    (800, 11.5),
    (750, 13.0),
    (700, 14.5),
    (650, 16.5),
)
_PROCESSING_FEE_RATE = 0.01
_PROCESSING_FEE_FLOOR = 500.0


def price(*, principal: float, tenure_months: int, credit_score: int) -> PricingResult:
    rate = next(rate for floor, rate in _RATE_BANDS if credit_score >= floor)
    emi = calculate_emi(principal, rate, tenure_months)
    fee = max(_PROCESSING_FEE_FLOOR, round(principal * _PROCESSING_FEE_RATE, 2))
    return PricingResult(priced_rate_pct=rate, emi_at_priced_rate=emi, processing_fee=fee, other_terms={})
