"""The VEHICLE_LOAN plugin — implements the ProductPlugin contract.

`db_product_code` overrides to "AUTO_LOAN" to match the existing
master.products row — see schema.py's module docstring for why.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.core_engine.customer_context import load_customer_financial_context
from app.core_engine.dto import FieldError, PluginResult
from app.core_engine.enums import ProductCode
from app.core_engine.plugin_base import ProductPlugin
from app.plugins.vehicle_loan import workflow


class VehicleLoanPlugin(ProductPlugin):
    product_code = ProductCode.VEHICLE_LOAN
    db_product_code = "AUTO_LOAN"

    def process(self, raw_application: dict, *, customer_id: int, db: Session) -> PluginResult:
        try:
            ctx = load_customer_financial_context(customer_id, db)
        except Exception as exc:  # noqa: BLE001
            return PluginResult(is_valid=False, validation_errors=[FieldError(field="customer_id", message=str(exc))])

        try:
            return workflow.run(raw_application, ctx)
        except Exception as exc:  # noqa: BLE001
            return PluginResult(
                is_valid=False, validation_errors=[FieldError(field="__all__", message=f"Unexpected error: {exc}")]
            )
