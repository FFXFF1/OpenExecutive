"""Chat turns still being answered, so a restart never loses one without a trace.

A web chat saves the person's message together with the reply, once the reply
is over (``api.routes.chat._persist_turn``). A restart in the middle (a
deploy, a crash) used to drop both: the chat showed nothing of what they had
asked. Now a turn is written here when it starts and taken off once it is
over, whatever way it ended. One still here when the app starts again was cut
off: ``recover`` saves the person's message with a short reply saying the
Executive restarted before it could answer, so they see what they asked and
know to ask again.

``running`` is how many turns this process is answering now. Once the
process is stopping (``stopping``), a turn that ends unsaved keeps its row: a
stop cancels the turns still running, and those are the ones ``recover``
saves. One the server lets finish and save goes as usual.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

RESTARTED_REPLY = (
    "I was restarted before I could finish answering this, so nothing after your "
    "message ran. Please ask me again."
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS turns_in_flight (
    turn_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    person_id INTEGER,
    message TEXT NOT NULL,
    sender_surface TEXT,
    started_at TEXT NOT NULL
)
"""

_running: set[str] = set()
_lock = threading.Lock()
_stopping = threading.Event()


def _path(db_path: Path | None) -> Path:
    from openexecutive.memory import episodic

    return db_path if db_path is not None else episodic.DB_PATH


def _conn(db_path: Path | None):  # type: ignore[no-untyped-def]
    from openexecutive.memory import episodic

    return episodic._get_conn(_path(db_path))


def started(
    turn_id: str,
    session_id: str,
    message: str,
    *,
    person_id: int | None = None,
    sender_surface: str | None = None,
    db_path: Path | None = None,
) -> None:
    """Note a turn as being answered. Best effort: never fails the turn."""
    with _lock:
        _running.add(turn_id)
    try:
        with _conn(db_path) as conn:
            conn.execute(_SCHEMA)
            conn.execute(
                "INSERT OR REPLACE INTO turns_in_flight "
                "(turn_id, session_id, person_id, message, sender_surface, started_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (turn_id, session_id, person_id, message, sender_surface, datetime.now(UTC).isoformat()),
            )
    except Exception:
        logger.warning("turns_in_flight: couldn't note turn %s", turn_id, exc_info=True)


def ended(turn_id: str, db_path: Path | None = None, *, settled: bool = False) -> None:
    """The turn is over. Best effort. ``settled``: saved, or the person was
    told it failed, so its row goes even while the process stops. One that
    wasn't (cancelled before that) keeps its row once the process is
    stopping, for ``recover``."""
    with _lock:
        _running.discard(turn_id)
    if _stopping.is_set() and not settled:
        return
    try:
        with _conn(db_path) as conn:
            # The table is made by ``started``; none means nothing to clear.
            conn.execute("DELETE FROM turns_in_flight WHERE turn_id = ?", (turn_id,))
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            logger.warning("turns_in_flight: couldn't clear turn %s", turn_id, exc_info=True)
    except Exception:
        logger.warning("turns_in_flight: couldn't clear turn %s", turn_id, exc_info=True)


def stopping() -> None:
    """The process is stopping (a signal, or the app's shutdown): turns that
    end from now on were cut off by it."""
    _stopping.set()


def running() -> int:
    """How many turns this process is answering now."""
    with _lock:
        return len(_running)


def recover(db_path: Path | None = None) -> int:
    """At start: every turn left here was cut off by the restart. Save the
    person's message and ``RESTARTED_REPLY`` in its chat (if the chat is
    still there) and clear the row. Returns how many were
    saved. Never raises."""
    from openexecutive.memory.session_store import get_session_metadata, save_message

    _stopping.clear()  # starting, so not stopping (an app started again in one process)
    saved = 0
    try:
        with _conn(db_path) as conn:
            conn.execute(_SCHEMA)
            rows = conn.execute(
                "SELECT turn_id, session_id, person_id, message, sender_surface "
                "FROM turns_in_flight ORDER BY started_at"
            ).fetchall()
    except Exception:
        logger.warning("turns_in_flight: couldn't read cut-off turns", exc_info=True)
        return 0
    for turn_id, session_id, person_id, message, surface in rows:
        try:
            # The same database the row is in (session_store binds its own
            # default at import).
            path = _path(db_path)
            # Cleared first: a save that fails half way must not repeat the
            # question at every later start.
            with _conn(db_path) as conn:
                conn.execute("DELETE FROM turns_in_flight WHERE turn_id = ?", (turn_id,))
            if get_session_metadata(session_id, db_path=path) is not None:
                save_message(
                    session_id, "user", message, sender_person_id=person_id, sender_surface=surface, db_path=path,
                )
                save_message(session_id, "assistant", RESTARTED_REPLY, stopped=True, db_path=path)
                saved += 1
        except Exception:
            logger.warning("turns_in_flight: couldn't save cut-off turn %s", turn_id, exc_info=True)
    if saved:
        logger.info("turns_in_flight: saved %d turn(s) cut off by a restart", saved)
    return saved
