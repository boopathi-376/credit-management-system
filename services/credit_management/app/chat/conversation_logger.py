"""Per-session conversation log files.

Every chat turn — user messages, assistant replies, and tool calls/results
— is appended to a plain-text file at `logs/chat/<session_id>.log`. This
is a write-only audit trail for debugging and review; it is separate from
`session_store`'s in-memory conversation state (what the agent loop
actually replays to the model). Losing a log file doesn't affect a
running conversation, and losing `session_store`'s in-memory state
doesn't affect past logs — the two are independent by design.

`session_id` arrives from the client on every request and is never
re-validated against a value this server actually issued, so it cannot be
trusted as a filename outright — sanitized here to prevent path
traversal (e.g. a crafted `session_id` like `"../../../etc/passwd"`).
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parents[2] / "logs" / "chat"

_UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9_-]")


def _log_path(session_id: str) -> Path:
    safe_id = _UNSAFE_CHARS.sub("_", session_id)[:128] or "unknown"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = (LOG_DIR / f"{safe_id}.log").resolve()
    if LOG_DIR.resolve() not in path.parents:
        # Should be unreachable given the substitution above — defense in
        # depth, not the primary guard.
        raise ValueError(f"unsafe session id: {session_id!r}")
    return path


def log(session_id: str, line: str) -> None:
    timestamp = dt.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    with _log_path(session_id).open("a", encoding="utf-8") as f:
        f.write(f"[{timestamp}] {line}\n")
