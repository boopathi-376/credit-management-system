"""Persistence for audit.audit_logs — append-only, no update/delete methods
exist here on purpose. Every decision and every state transition this
service makes is logged here before the caller gets a response.
"""
from __future__ import annotations

import datetime as dt

from app.models.audit import AuditLog
from app.repositories.base import BaseRepository


class AuditRepository(BaseRepository[AuditLog]):
    model = AuditLog

    def log(
        self,
        *,
        table_name: str,
        record_id: int,
        action: str,
        changed_by: str,
        old_value: dict | None = None,
        new_value: dict | None = None,
    ) -> AuditLog:
        entry = AuditLog(
            table_name=table_name,
            record_id=record_id,
            action=action,
            changed_by=changed_by,
            changed_at=dt.datetime.utcnow(),
            old_value=old_value,
            new_value=new_value,
        )
        return self.add(entry)
