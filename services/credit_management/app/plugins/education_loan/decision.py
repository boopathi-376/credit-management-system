"""Stage 06 — Decision Engine for EDUCATION_LOAN.

Loosest FOIR bands of the four products — deliberately lower risk-weighting
for education lending.
"""
from __future__ import annotations

from app.core_engine.decision_logic import decide
from app.core_engine.dto import FinancialSnapshot, RuleCheckResult
from app.core_engine.enums import DecisionOutcome

AUTO_APPROVE_MAX_FOIR = 0.55
REFER_MAX_FOIR = 0.70


def make_decision(rule_results: list[RuleCheckResult], financial: FinancialSnapshot) -> DecisionOutcome:
    return decide(rule_results, financial.foir, auto_approve_max=AUTO_APPROVE_MAX_FOIR, refer_max=REFER_MAX_FOIR)
