"""Stage 02 — Workflow: orchestrates stages 03-11 for PERSONAL_LOAN.

The only place in this plugin that knows the *order* stages run in.
Mirrors the same shape every other plugin uses — compare to
home_loan/workflow.py.
"""
from __future__ import annotations

from pydantic import ValidationError as PydanticValidationError

from app.core_engine.customer_context import CustomerFinancialContext
from app.core_engine.dto import FieldError, PluginResult
from app.core_engine.enums import DecisionOutcome
from app.core_engine.rationale import build_rationale
from app.plugins.personal_loan import decision as decision_stage
from app.plugins.personal_loan import financial as financial_stage
from app.plugins.personal_loan import offer as offer_stage
from app.plugins.personal_loan import pricing as pricing_stage
from app.plugins.personal_loan import rules as rules_stage
from app.plugins.personal_loan import validation as validation_stage
from app.plugins.personal_loan.schema import PersonalLoanApplicationInput

PRODUCT_NAME = "Personal Loan"


def run(raw_application: dict, ctx: CustomerFinancialContext) -> PluginResult:
    # Stage 01 — Schema Validation
    try:
        data = PersonalLoanApplicationInput.model_validate(raw_application)
    except PydanticValidationError as exc:
        errors = [FieldError(field=".".join(str(p) for p in e["loc"]), message=e["msg"]) for e in exc.errors()]
        return PluginResult(is_valid=False, validation_errors=errors)

    # Stage 03 — Cross-field Validation
    cross_field_errors = validation_stage.validate_cross_fields(data)
    if cross_field_errors:
        return PluginResult(is_valid=False, validation_errors=cross_field_errors)

    # Stage 04 — Rule Engine
    rule_results = rules_stage.evaluate_rules(data, ctx)

    # Stage 05 — Financial Calculation
    financial = financial_stage.compute_financials(data, ctx)

    # Stage 06 — Decision Engine
    decision = decision_stage.make_decision(rule_results, financial)

    # Stage 06 (Explanation)
    rationale = build_rationale(PRODUCT_NAME, decision, rule_results, financial)

    result = PluginResult(
        is_valid=True,
        decision=decision,
        rule_results=rule_results,
        financial=financial,
        rationale=rationale,
    )

    # Stage 10-11 — Pricing + Offer. Computed whenever every rule passed
    # (APPROVE or REFER) — REFER means the terms are computed and ready,
    # pending a human reviewer's sign-off, not that pricing is unknown.
    if decision in (DecisionOutcome.APPROVE, DecisionOutcome.REFER):
        pricing = pricing_stage.price(
            principal=data.requested_amount, tenure_months=data.requested_tenure_months, credit_score=data.credit_score
        )
        pricing = offer_stage.assemble_offer(pricing)
        result = result.model_copy(update={"pricing": pricing})

    return result
