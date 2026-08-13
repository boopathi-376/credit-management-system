"""The PERSONAL_LOAN plugin — implements the ProductPlugin contract.

This is the only file in the package that the registry ever imports.
Everything else (schema, validation, rules, financial, decision, pricing,
offer, workflow) is private to this package.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.core_engine.customer_context import load_customer_financial_context
from app.core_engine.dto import FieldError, PluginResult
from app.core_engine.enums import ProductCode
from app.core_engine.plugin_base import ProductPlugin
from app.plugins.personal_loan import workflow


class PersonalLoanPlugin(ProductPlugin):
    product_code = ProductCode.PERSONAL_LOAN

    def process(self, raw_application: dict, *, customer_id: int, db: Session) -> PluginResult:
        try:
            ctx = load_customer_financial_context(customer_id, db)
        except Exception as exc:  # noqa: BLE001 - process() must never let anything escape
            return PluginResult(
                is_valid=False,
                validation_errors=[FieldError(field="customer_id", message=str(exc))],
            )

        try:
            return workflow.run(raw_application, ctx)
        except Exception as exc:  # noqa: BLE001 - defense of the "never raises" contract
            return PluginResult(
                is_valid=False,
                validation_errors=[FieldError(field="__all__", message=f"Unexpected error: {exc}")],
            )
