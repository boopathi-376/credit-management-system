"""DB-backed chat session storage.

Was an in-process dict — cheap, but meant every conversation lived only
as long as the worker process did, and the service could never run more
than one worker/instance without a customer's follow-up message landing
on a worker that never saw the rest of the conversation. `chat.sessions`
(see database/migrations/003_chat_sessions.sql) fixes both: sessions
survive restarts and are visible to every worker sharing the database.

Every function here takes the request's own `db: Session` and commits its
own change immediately — each mutation is its own small unit of work, the
same "durable the moment it happens" semantics the old dict had, not
bundled into whatever business transaction happens to be in flight
alongside it.
"""
from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.database import Base


class ChatSession(Base):
    __tablename__ = "sessions"
    __table_args__ = {"schema": "chat"}

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    messages: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    bound_customer_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("core.customers.customer_id"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False, default=dt.datetime.utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False, default=dt.datetime.utcnow)


# This is a per-session identity claim, not real authentication — nothing
# here verifies the human typing a customer_number is actually that
# customer. A production deployment would sit a real auth layer (login,
# OTP, etc.) in front of the chat API and inject the authenticated
# customer_id at session-creation time instead of trusting a self-reported
# lookup. See the credit-chat hardening report for this caveat in full.


def exists(db: Session, session_id: str) -> bool:
    return db.get(ChatSession, session_id) is not None


def get_or_create(db: Session, session_id: str, system_prompt: str) -> list[dict[str, Any]]:
    """Returns a plain, disconnected copy of the message list — callers
    mutate it locally and persist changes explicitly via save_messages().
    Handing back the live ORM-tracked list would make in-place `.append()`
    calls silently invisible to SQLAlchemy's change tracking for a JSONB
    column, since it isn't wrapped in a Mutable type.
    """
    row = db.get(ChatSession, session_id)
    if row is None:
        row = ChatSession(session_id=session_id, messages=[{"role": "system", "content": system_prompt}])
        db.add(row)
        db.commit()
    return list(row.messages)


def save_messages(db: Session, session_id: str, messages: list[dict[str, Any]]) -> None:
    row = db.get(ChatSession, session_id)
    if row is None:
        return
    row.messages = messages
    row.updated_at = dt.datetime.utcnow()
    db.commit()


def bind_customer(db: Session, session_id: str, customer_id: int) -> None:
    row = db.get(ChatSession, session_id)
    if row is None:
        return
    row.bound_customer_id = customer_id
    row.updated_at = dt.datetime.utcnow()
    db.commit()


def get_bound_customer_id(db: Session, session_id: str) -> int | None:
    row = db.get(ChatSession, session_id)
    return row.bound_customer_id if row else None


def reset(db: Session, session_id: str) -> None:
    row = db.get(ChatSession, session_id)
    if row is not None:
        db.delete(row)
        db.commit()


def history(db: Session, session_id: str) -> list[dict[str, Any]]:
    """Conversation so far, excluding the system prompt and raw tool-call
    plumbing — what a UI would actually render.
    """
    row = db.get(ChatSession, session_id)
    if row is None:
        return []
    return [
        {"role": m["role"], "content": m.get("content", "")}
        for m in row.messages
        if m["role"] in ("user", "assistant") and m.get("content")
    ]
