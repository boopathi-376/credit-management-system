"""Stage 11 — Offer assembly. Runs only when the decision is APPROVE.

Takes stage 10's rate-card pricing and packages the final customer-facing
offer terms. For an unsecured product this is mostly pass-through — the
stage exists so every product runs the same pipeline shape, and so a
product that *does* need extra terms (see education_loan/offer.py for
moratorium handling) has an obvious place to add them.
"""
from __future__ import annotations

from app.core_engine.dto import PricingResult


def assemble_offer(pricing: PricingResult) -> PricingResult:
    terms = {**pricing.other_terms, "prepayment_allowed": True, "disbursement_mode": "ACCOUNT_CREDIT"}
    return pricing.model_copy(update={"other_terms": terms})
