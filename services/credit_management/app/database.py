"""SQLAlchemy engine and session management.

One engine per process, short-lived sessions per request. Nothing in this
module is ORM-model-specific — models live in app.models.
"""
from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

settings = get_settings()

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    future=True,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_timeout=settings.db_pool_timeout_seconds,
    # Database-side bounds so a stuck transaction (e.g. one holding
    # LoanRepository.get_for_update()'s row lock) can't starve every other
    # request sharing this pool indefinitely — there was previously no
    # bound on either at all.
    connect_args={
        "options": (
            f"-c statement_timeout={settings.db_statement_timeout_ms} "
            f"-c lock_timeout={settings.db_lock_timeout_ms}"
        )
    },
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    """Shared declarative base for every ORM model in this service."""


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency: one session per request, always closed.

    Explicit rollback on exception rather than relying on the connection
    pool's checkin reset (pool_pre_ping resets the connection, but that's
    an implicit side effect of pool behavior, not something this code
    asserts — it would silently stop holding under a different pool
    configuration, e.g. a transaction-mode external pooler).
    """
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """Context manager for use outside request handlers (scripts, tests)."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
