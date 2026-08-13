"""Stage 11 — Offer assembly.

Surfaces the collateral requirement pricing.py already determined, in
plain language, as an explicit offer term rather than a buried boolean.
"""
from __future__ import annotations

from app.core_engine.dto import PricingResult


def assemble_offer(pricing: PricingResult, *, moratorium_months: int) -> PricingResult:
    collateral_required = pricing.other_terms.get("collateral_required", False)
    terms = {
        **pricing.other_terms,
        "moratorium_months": moratorium_months,
        "disbursement_mode": "INSTITUTION_PAYOUT",
        "collateral_note": (
            "Collateral required before disbursement" if collateral_required else "No collateral required"
        ),
    }
    return pricing.model_copy(update={"other_terms": terms})
