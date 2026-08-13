"""Stage 10 — Pricing: loan-amount-tiered, with collateral automatically
required above a threshold. Only runs when decision is APPROVE.
"""
from __future__ import annotations

from app.core_engine.calculations import calculate_emi
from app.core_engine.dto import PricingResult

# (amount ceiling, rate pct, collateral required)
_AMOUNT_BANDS = (
    (750_000, 10.50, False),
    (1_500_000, 9.50, True),
    (4_000_000, 8.75, True),
)
_PROCESSING_FEE_RATE = 0.005
_PROCESSING_FEE_FLOOR = 0.0  # many education-loan schemes waive the processing fee entirely


def price(*, principal: float, tenure_months: int) -> PricingResult:
    rate, collateral_required = next(
        (rate, collateral) for ceiling, rate, collateral in _AMOUNT_BANDS if principal <= ceiling
    )
    emi = calculate_emi(principal, rate, tenure_months)
    fee = max(_PROCESSING_FEE_FLOOR, round(principal * _PROCESSING_FEE_RATE, 2))
    return PricingResult(
        priced_rate_pct=rate, emi_at_priced_rate=emi, processing_fee=fee,
        other_terms={"collateral_required": collateral_required},
    )
