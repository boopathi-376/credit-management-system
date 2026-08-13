"""Plugin registry — a pure lookup table, no business logic.

Adding a fifth product means writing one plugin package and adding one
line to `_build_registry()` below. Nothing else in this file, the router,
or any other plugin changes.
"""
from __future__ import annotations

from app.core_engine.enums import ProductCode
from app.core_engine.exceptions import UnknownProductCode
from app.core_engine.plugin_base import ProductPlugin


class PluginRegistry:
    def __init__(self, plugins: dict[ProductCode, ProductPlugin]):
        self._plugins = plugins

    def get(self, product_code: str) -> ProductPlugin:
        try:
            code = ProductCode(product_code)
        except ValueError as exc:
            raise UnknownProductCode(product_code) from exc
        plugin = self._plugins.get(code)
        if plugin is None:
            raise UnknownProductCode(product_code)
        return plugin

    def list_product_codes(self) -> list[ProductCode]:
        return list(self._plugins.keys())


def _build_registry() -> PluginRegistry:
    # Imported lazily inside the function (not at module top-level) so that
    # importing this module doesn't require every plugin package to already
    # exist — useful while a fifth plugin is mid-development.
    from app.plugins.education_loan.plugin import EducationLoanPlugin
    from app.plugins.home_loan.plugin import HomeLoanPlugin
    from app.plugins.personal_loan.plugin import PersonalLoanPlugin
    from app.plugins.vehicle_loan.plugin import VehicleLoanPlugin

    return PluginRegistry(
        {
            ProductCode.PERSONAL_LOAN: PersonalLoanPlugin(),
            ProductCode.HOME_LOAN: HomeLoanPlugin(),
            ProductCode.VEHICLE_LOAN: VehicleLoanPlugin(),
            ProductCode.EDUCATION_LOAN: EducationLoanPlugin(),
        }
    )


_registry: PluginRegistry | None = None


def get_registry() -> PluginRegistry:
    global _registry
    if _registry is None:
        _registry = _build_registry()
    return _registry
