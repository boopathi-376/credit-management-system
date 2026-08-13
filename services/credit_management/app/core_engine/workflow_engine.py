"""The core router — the one sanctioned entry point into a plugin.

`route()` does no error handling of its own and contains no product logic.
Every channel (REST API, a future batch job, a future chat layer) must call
this function rather than reaching into a plugin directly — that's what
guarantees every channel gets the same validation and the same audit
trail. See app.services.workflow_service for what wraps this with
persistence and auditing.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.core_engine.dto import PluginResult
from app.core_engine.plugin_registry import get_registry


def route(product_code: str, raw_application: dict, *, customer_id: int, db: Session) -> PluginResult:
    plugin = get_registry().get(product_code)
    return plugin.process(raw_application, customer_id=customer_id, db=db)
