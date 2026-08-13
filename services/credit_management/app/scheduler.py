"""Background jobs — the expiry sweep and chat session cleanup that
previously had no execution path anywhere in this service.

`ApplicationRepository.list_expiry_candidates()` and `OfferRepository.
list_expiry_candidates()` existed specifically to support an expiry sweep,
but nothing ever called them: no scheduler/worker dependency, no cron, no
process outside the request-response cycle. An application or offer that
should have auto-expired per application_expiry_days/offer_validity_days
could sit "ACTIVE" and acceptable forever.

APScheduler's BackgroundScheduler runs jobs on its own thread pool inside
this same process — the right amount of infrastructure for a single-
instance service. It deliberately does NOT belong here for a multi-
instance deployment (every instance would run the sweep redundantly,
which is harmless but wasteful for this idempotent job, though a
different job might not be) — that would need a real external
scheduler/worker instead. Out of scope for this service as it stands.
"""
from __future__ import annotations

import datetime as dt
import logging

from apscheduler.schedulers.background import BackgroundScheduler

from app.chat.session_store import ChatSession
from app.config import get_settings
from app.core_engine.enums import ApplicationStatus
from app.database import SessionLocal
from app.repositories.application_repository import ApplicationRepository
from app.repositories.offer_repository import OfferRepository

logger = logging.getLogger(__name__)

_NON_TERMINAL_APPLICATION_STATUSES = [status.value for status in ApplicationStatus if not status.is_terminal]

# How long a chat session may sit untouched before the cleanup job removes
# it — the DB-backed store (see app.chat.session_store) fixed "gone the
# moment the process restarts" but still needs its own bound on unbounded
# growth, the same way the old in-memory dict needed (and never got) one.
_CHAT_SESSION_TTL = dt.timedelta(days=30)

_scheduler: BackgroundScheduler | None = None


def _run_expiry_sweep() -> None:
    db = SessionLocal()
    try:
        now = dt.datetime.utcnow()

        applications = ApplicationRepository(db).list_expiry_candidates(now, _NON_TERMINAL_APPLICATION_STATUSES)
        for application in applications:
            application.status = ApplicationStatus.EXPIRED.value
            application.updated_at = now

        offer_repo = OfferRepository(db)
        offers = offer_repo.list_expiry_candidates(now)
        for offer in offers:
            offer_repo.expire(offer)

        db.commit()
        if applications or offers:
            logger.info("expiry sweep: expired %d applications, %d offers", len(applications), len(offers))
    except Exception:
        db.rollback()
        logger.exception("expiry sweep failed")
    finally:
        db.close()


def _run_chat_session_cleanup() -> None:
    db = SessionLocal()
    try:
        cutoff = dt.datetime.utcnow() - _CHAT_SESSION_TTL
        deleted = db.query(ChatSession).filter(ChatSession.updated_at < cutoff).delete(synchronize_session=False)
        db.commit()
        if deleted:
            logger.info("chat session cleanup: removed %d stale session(s)", deleted)
    except Exception:
        db.rollback()
        logger.exception("chat session cleanup failed")
    finally:
        db.close()


def start() -> None:
    global _scheduler
    if _scheduler is not None:
        return
    settings = get_settings()
    # Explicit UTC: every timestamp elsewhere in this codebase (created_at,
    # updated_at, expires_at, ...) is naive UTC via dt.datetime.utcnow() —
    # APScheduler otherwise defaults a bare BackgroundScheduler() to the
    # host's local timezone, which reinterprets the utcnow() next_run_time
    # below as local time and throws off every interval by the local UTC
    # offset (misfires jobs by that many hours on every run, not just startup).
    _scheduler = BackgroundScheduler(timezone="UTC")
    _scheduler.add_job(
        _run_expiry_sweep, "interval",
        hours=settings.expiry_sweep_interval_hours, next_run_time=dt.datetime.utcnow(),
    )
    _scheduler.add_job(
        _run_chat_session_cleanup, "interval",
        hours=settings.chat_session_cleanup_interval_hours, next_run_time=dt.datetime.utcnow(),
    )
    _scheduler.start()
    logger.info("background scheduler started")


def stop() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
