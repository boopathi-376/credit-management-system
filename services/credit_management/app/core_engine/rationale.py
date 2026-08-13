"""Stage 06 "Explanation" — deterministic, template-based rationale text.

Not an LLM call: this pass of the system is the deterministic core only
(the conversational/LLM layer from the spec's §7/§12 is deferred). A
template is a legitimate, fully-compliant implementation of "explanation
generation" — §12 only forbids an LLM from *deciding*; presentation text
can come from anywhere, including a plain template, and this one never
re-derives or overrides the decision it describes.
"""
from __future__ import annotations

from app.core_engine.dto import FinancialSnapshot, RuleCheckResult
from app.core_engine.enums import DecisionOutcome


def build_rationale(
    product_name: str, decision: DecisionOutcome, rule_results: list[RuleCheckResult], financial: FinancialSnapshot
) -> str:
    failed = [r for r in rule_results if not r.passed]

    if decision == DecisionOutcome.DECLINE and failed:
        reasons = "; ".join(r.detail for r in failed)
        return f"{product_name} application declined: {reasons}."

    if decision == DecisionOutcome.DECLINE:
        return (
            f"{product_name} application declined: FOIR of {financial.foir:.1%} exceeds the "
            "product's maximum acceptable threshold."
        )

    if decision == DecisionOutcome.REFER:
        return (
            f"{product_name} application referred for manual review: all eligibility rules passed, "
            f"but FOIR of {financial.foir:.1%} is above the auto-approval band."
        )

    return (
        f"{product_name} application approved: all eligibility rules passed with FOIR of "
        f"{financial.foir:.1%}, within the auto-approval band."
    )
