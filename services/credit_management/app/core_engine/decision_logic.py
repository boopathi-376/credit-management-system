"""The decision shape every product shares — only the FOIR thresholds
differ per product (each plugin's own decision.py supplies those).

    1. Any failed eligibility rule -> DECLINE, regardless of FOIR.
    2. Else FOIR <= auto-approve threshold -> APPROVE.
    3. Else FOIR <= refer threshold -> REFER.
    4. Else -> DECLINE.

Extracted once so four plugins can't drift on the ordering (e.g. one
accidentally checking FOIR before rules).
"""
from __future__ import annotations

from app.core_engine.dto import RuleCheckResult
from app.core_engine.enums import DecisionOutcome


def decide(
    rule_results: list[RuleCheckResult], foir: float, *, auto_approve_max: float, refer_max: float
) -> DecisionOutcome:
    if any(not r.passed for r in rule_results):
        return DecisionOutcome.DECLINE
    if foir <= auto_approve_max:
        return DecisionOutcome.APPROVE
    if foir <= refer_max:
        return DecisionOutcome.REFER
    return DecisionOutcome.DECLINE
