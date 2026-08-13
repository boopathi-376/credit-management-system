"""Stage 11 — Offer assembly. Property loans are explicitly disclosed as
indicative pending legal/technical verification — this is a real term of
the offer, not boilerplate, since `title_verified` at application time is
a self-reported/attached flag, not an independent bank inspection.
"""
from __future__ import annotations

from app.core_engine.dto import PricingResult


def assemble_offer(pricing: PricingResult) -> PricingResult:
    terms = {
        **pricing.other_terms,
        "disbursement_mode": "ACCOUNT_CREDIT",
        "offer_basis": "Indicative — subject to legal and technical verification of the property",
    }
    return pricing.model_copy(update={"other_terms": terms})
