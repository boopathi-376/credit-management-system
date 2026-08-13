"""Stage 11 — Offer assembly."""
from __future__ import annotations

from app.core_engine.dto import PricingResult


def assemble_offer(pricing: PricingResult) -> PricingResult:
    terms = {**pricing.other_terms, "disbursement_mode": "DEALER_PAYOUT"}
    return pricing.model_copy(update={"other_terms": terms})
