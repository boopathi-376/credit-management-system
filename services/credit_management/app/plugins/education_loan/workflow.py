"""Stage 02 — Workflow: orchestrates stages 03-11 for EDUCATION_LOAN.

Note `ctx` is passed through only for the applicant's age/KYC (stages 04)
— financial.py deliberately does not take `ctx` at all, since this
product's numbers come entirely from the co-applicant fields in `data`.
"""
from __future__ import annotations

from pydantic import ValidationError as PydanticValidationError

from app.core_engine.customer_context import CustomerFinancialContext
from app.core_engine.dto import FieldError, PluginResult
from app.core_engine.enums import DecisionOutcome
from app.core_engine.rationale import build_rationale
from app.plugins.education_loan import decision as decision_stage
from app.plugins.education_loan import financial as financial_stage
from app.plugins.education_loan import offer as offer_stage
from app.plugins.education_loan import pricing as pricing_stage
from app.plugins.education_loan import rules as rules_stage
from app.plugins.education_loan import validation as validation_stage
from app.plugins.education_loan.schema import EducationLoanApplicationInput

PRODUCT_NAME = "Education Loan"


def run(raw_application: dict, ctx: CustomerFinancialContext) -> PluginResult:
    try:
        data = EducationLoanApplicationInput.model_validate(raw_application)
    except PydanticValidationError as exc:
        errors = [FieldError(field=".".join(str(p) for p in e["loc"]), message=e["msg"]) for e in exc.errors()]
        return PluginResult(is_valid=False, validation_errors=errors)

    cross_field_errors = validation_stage.validate_cross_fields(data)
    if cross_field_errors:
        return PluginResult(is_valid=False, validation_errors=cross_field_errors)

    rule_results = rules_stage.evaluate_rules(data, ctx)
    financial = financial_stage.compute_financials(data)
    decision = decision_stage.make_decision(rule_results, financial)
    rationale = build_rationale(PRODUCT_NAME, decision, rule_results, financial)

    result = PluginResult(
        is_valid=True, decision=decision, rule_results=rule_results, financial=financial, rationale=rationale
    )

    # Computed whenever every rule passed (APPROVE or REFER) — see
    # personal_loan/workflow.py's comment for why REFER also prices.
    if decision in (DecisionOutcome.APPROVE, DecisionOutcome.REFER):
        pricing = pricing_stage.price(principal=data.requested_amount, tenure_months=data.requested_tenure_months)
        pricing = offer_stage.assemble_offer(pricing, moratorium_months=data.moratorium_months)
        result = result.model_copy(update={"pricing": pricing})

    return result
