"""The plugin contract every product implements.

Deliberately minimal, matching the proven pattern: a plugin exposes a
`product_code` and one entry point, `process()`. Everything inside is
private to the plugin — the router never sees a product's rules, and a
product's rules never see the router.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from sqlalchemy.orm import Session

from app.core_engine.dto import PluginResult
from app.core_engine.enums import ProductCode


class ProductPlugin(ABC):
    """Base class for a product plugin.

    `process()` must never let an exception escape — a schema or
    cross-field validation failure is caught internally and reported back
    as `PluginResult(is_valid=False, validation_errors=[...])`, not raised.
    """

    product_code: ClassVar[ProductCode]

    # The product_code as it exists in master.products.product_code. Equal
    # to `product_code.value` for every product except vehicle loans: the
    # database (seeded before this spec's naming was finalized) uses
    # "AUTO_LOAN" where this spec says "VEHICLE_LOAN". Overridden by the one
    # plugin that needs it rather than leaking the discrepancy into the
    # shared ProductCode enum every other module reads.
    db_product_code: ClassVar[str] = ""

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if not cls.db_product_code:
            cls.db_product_code = cls.product_code.value

    @abstractmethod
    def process(self, raw_application: dict, *, customer_id: int, db: Session) -> PluginResult:
        """Run this product's full pipeline (schema -> validation -> rules
        -> financial -> decision -> pricing, when approved) and return one
        result object. `db` is read-only from the plugin's perspective —
        plugins never write to the database; persistence is the service
        layer's job.
        """
        raise NotImplementedError
