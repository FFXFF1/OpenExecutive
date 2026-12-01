"""One main chat per person, and the side chats the Executive starts there.

A person talks to the Executive in one place: their main chat. When an ask
takes several steps or waits on someone (quotes from three movers, a flight
to book), the Executive gives it a side chat of its own and keeps the main
chat short. A side chat that is clearly one specialist's area (money,
contracts, hiring…) is led by that specialist (``lead``); any other is a
regular chat with the Executive.

Each side chat reports back: after every turn in it, its status (working,
needs you, done), a one-line update and a short report are saved here, and
the update shows in the main chat as a line (``chat_messages.note``). The
main chat reads every open side chat's report each turn (its open-work
board) and a short summary of its own talk that scrolled out of what the
model reads word for word (``summary``), so a long main chat keeps its
thread without growing.

Everything here is one person's own: their main chat and their side chats
are owned by them like any chat, and nobody else lists or reads them.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from openexecutive.memory.episodic import DB_PATH, _get_conn

WORKING = "working"
NEEDS_YOU = "needs_you"
DONE = "done"
STATUSES = (WORKING, NEEDS_YOU, DONE)

# A done side chat stays on the board (and under "Done this week") this long.
DONE_SHOWN_FOR = timedelta(days=7)

# The specialists that can lead a side chat, by their registry name, with the
# plain name people see. The triage agent sorts priorities for the Executive
# itself; it leads nothing.
LEADS: dict[str, str] = {
    "cfo": "Finance",
    "gc": "Legal",
    "chro": "People",
    "coo": "Operations",
    "cmo": "Marketing",
    "cpo": "Product",
    "sales": "Sales",
    "cso": "Strategy",
    "board_comms": "Board",
}

TITLE_MAX = 80
LINE_MAX = 200
REPORT_MAX = 1200
SUMMARY_MAX = 2000
BACKGROUND_MAX = 2000


def lead_name(lead: str) -> str:
    """The plain name of a side chat's lead, "" for none."""
    return LEADS.get(lead, "")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split()) if limit <= LINE_MAX else str(text or "").strip()
    return text[:limit]


def main_chat_of(person_id: int, db_path: Path = DB_PATH) -> str | None:
    """The person's main chat id, or None before they have one (or when its
    chat row is gone)."""
    if not db_path.exists():
        return None
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT m.session_id FROM main_chats m JOIN sessions s ON s.session_id = m.session_id "
            "WHERE m.person_id = ?",
            (person_id,),
        ).fetchone()
    return str(row["session_id"]) if row is not None else None


def ensure_main_chat(person_id: int, title: str, new_id: str, db_path: Path = DB_PATH) -> str:
    """The person's main chat, made now (as ``new_id``, called ``title``)
    when they have none. Its title is kept like a name they gave it."""
    now = _now()
    with _get_conn(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT m.session_id, s.session_id AS alive FROM main_chats m "
            "LEFT JOIN sessions s ON s.session_id = m.session_id WHERE m.person_id = ?",
            (person_id,),
        ).fetchone()
        if row is not None and row["alive"] is not None:
            return str(row["session_id"])
        if row is not None:
            # Its chat was deleted: start a fresh one.
            conn.execute("DELETE FROM main_chats WHERE person_id = ?", (person_id,))
        conn.execute(
            "INSERT INTO sessions (session_id, title, created_at, updated_at, caller_person_id, title_locked) "
            "VALUES (?, ?, ?, ?, ?, 1)",
            (new_id, _clip(title, TITLE_MAX) or "Executive", now, now, person_id),
        )
        conn.execute(
            "INSERT INTO main_chats (person_id, session_id, created_at) VALUES (?, ?, ?)",
            (person_id, new_id, now),
        )
        return new_id


def main_chat_owner(session_id: str, db_path: Path = DB_PATH) -> int | None:
    """Whose main chat ``session_id`` is, or None when it is no main chat."""
    if not db_path.exists():
        return None
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT person_id FROM main_chats WHERE session_id = ?", (session_id,)
        ).fetchone()
    return int(row["person_id"]) if row is not None else None


def create_side_chat(
    session_id: str,
    main_session_id: str,
    person_id: int,
    title: str,
    lead: str = "",
    background: str = "",
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Make a side chat of ``main_session_id`` owned by ``person_id``: its chat
    row (title kept) and its side-chat row. ``lead`` is one of ``LEADS`` or
    "" for a regular chat with the Executive. Returns the side chat."""
    now = _now()
    lead = lead if lead in LEADS else ""
    title = _clip(title, TITLE_MAX) or "New chat"
    with _get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO sessions (session_id, title, created_at, updated_at, caller_person_id, title_locked) "
            "VALUES (?, ?, ?, ?, ?, 1)",
            (session_id, title, now, now, person_id),
        )
        conn.execute(
            "INSERT INTO side_chats (session_id, main_session_id, person_id, title, lead, background, "
            "status, line, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?)",
            (session_id, main_session_id, person_id, title, lead,
             _clip(background, BACKGROUND_MAX), WORKING, now, now),
        )
    return {
        "session_id": session_id, "main_session_id": main_session_id, "person_id": person_id,
        "title": title, "lead": lead, "status": WORKING, "line": "", "report": "",
        "created_at": now, "updated_at": now, "done_at": None,
    }


def _row(r: Any) -> dict[str, Any]:
    return {
        "session_id": str(r["session_id"]),
        "main_session_id": str(r["main_session_id"]),
        "person_id": int(r["person_id"]),
        "title": str(r["title"]),
        "lead": str(r["lead"] or ""),
        "background": str(r["background"] or ""),
        "status": str(r["status"]),
        "line": str(r["line"] or ""),
        "report": str(r["report"] or ""),
        "created_at": str(r["created_at"]),
        "updated_at": str(r["updated_at"]),
        "done_at": str(r["done_at"]) if r["done_at"] else None,
    }


def get_side_chat(session_id: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    """One side chat, or None when ``session_id`` is no side chat (or its
    chat was deleted)."""
    if not db_path.exists():
        return None
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT c.* FROM side_chats c JOIN sessions s ON s.session_id = c.session_id "
            "WHERE c.session_id = ?",
            (session_id,),
        ).fetchone()
    return _row(row) if row is not None else None


def side_chats_of(
    main_session_id: str, now: datetime | None = None, db_path: Path = DB_PATH
) -> list[dict[str, Any]]:
    """The main chat's side chats still shown: every one not done, then the
    ones done in the last week, newest first within each."""
    if not db_path.exists():
        return []
    since = ((now or datetime.now(UTC)) - DONE_SHOWN_FOR).isoformat()
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT c.* FROM side_chats c JOIN sessions s ON s.session_id = c.session_id "
            "WHERE c.main_session_id = ? AND (c.status != ? OR c.done_at >= ?) "
            "ORDER BY c.status = ?, c.updated_at DESC",
            (main_session_id, DONE, since, DONE),
        ).fetchall()
    return [_row(r) for r in rows]


def set_report(
    session_id: str,
    status: str,
    line: str,
    report: str,
    db_path: Path = DB_PATH,
) -> dict[str, Any] | None:
    """Save what a side chat's latest turn came to. Returns the side chat as
    it was before, or None when it is no side chat."""
    status = status if status in STATUSES else WORKING
    now = _now()
    with _get_conn(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        before = conn.execute(
            "SELECT * FROM side_chats WHERE session_id = ?", (session_id,)
        ).fetchone()
        if before is None:
            return None
        conn.execute(
            "UPDATE side_chats SET status = ?, line = ?, report = ?, updated_at = ?, "
            "done_at = CASE WHEN ? = ? THEN COALESCE(done_at, ?) ELSE NULL END "
            "WHERE session_id = ?",
            (status, _clip(line, LINE_MAX), _clip(report, REPORT_MAX), now, status, DONE, now, session_id),
        )
    return _row(before)


def set_status_working(session_id: str, db_path: Path = DB_PATH) -> None:
    """The side chat was handed something new: it is working again."""
    with _get_conn(db_path) as conn:
        conn.execute(
            "UPDATE side_chats SET status = ?, done_at = NULL, updated_at = ? WHERE session_id = ?",
            (WORKING, _now(), session_id),
        )


def post_note(
    main_session_id: str,
    text: str,
    side_chat: str,
    status: str,
    lead: str,
    db_path: Path = DB_PATH,
) -> int:
    """Put a line about a side chat in the main chat: one Executive message
    the main chat shows as a small line (``note``), which the model reads
    with the rest of the chat. Returns its id."""
    note = json.dumps({"side_chat": side_chat, "status": status, "lead": lead})
    now = _now()
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO chat_messages (session_id, role, content, created_at, note) "
            "VALUES (?, 'assistant', ?, ?, ?)",
            (main_session_id, _clip(text, LINE_MAX + TITLE_MAX + 40), now, note),
        )
        conn.execute("UPDATE sessions SET updated_at = ? WHERE session_id = ?", (now, main_session_id))
        return int(cur.lastrowid or 0)


def summary_of(main_session_id: str, db_path: Path = DB_PATH) -> tuple[str, int]:
    """The main chat's summary of its older talk, and the id of the last
    message folded into it (0: none yet)."""
    if not db_path.exists():
        return "", 0
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT summary, summary_through FROM main_chats WHERE session_id = ?",
            (main_session_id,),
        ).fetchone()
    if row is None:
        return "", 0
    return str(row["summary"] or ""), int(row["summary_through"] or 0)


def set_summary(
    main_session_id: str,
    summary: str,
    through: int | None = None,
    db_path: Path = DB_PATH,
    *,
    was: str | None = None,
) -> bool:
    """Save the main chat's summary, and how far it reaches when ``through``
    is given (a person's own correction leaves that as it was). With ``was``,
    only while the summary is still that: a fold never overwrites a
    correction the person saved while it was being written."""
    sets = "summary = ?" if through is None else "summary = ?, summary_through = ?"
    params: list[Any] = [_clip(summary, SUMMARY_MAX)] + ([] if through is None else [int(through)])
    where = "session_id = ?"
    params.append(main_session_id)
    if was is not None:
        where += " AND COALESCE(summary, '') = ?"
        params.append(was)
    with _get_conn(db_path) as conn:
        cur = conn.execute(f"UPDATE main_chats SET {sets} WHERE {where}", params)  # noqa: S608 - fixed column names
        return cur.rowcount > 0


def messages_to_fold(
    main_session_id: str, window_start: int, db_path: Path = DB_PATH
) -> list[dict[str, Any]]:
    """The main chat's messages that scrolled out of what the model reads
    word for word (before position ``window_start`` of the chat) and aren't
    in its summary yet, oldest first: ``id``, ``role``, ``content``."""
    if window_start <= 0 or not db_path.exists():
        return []
    _, through = summary_of(main_session_id, db_path)
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT id, role, content FROM chat_messages WHERE session_id = ? ORDER BY id LIMIT ?",
            (main_session_id, window_start),
        ).fetchall()
    return [
        {"id": int(r["id"]), "role": str(r["role"]), "content": str(r["content"])}
        for r in rows
        if int(r["id"]) > through
    ]


def forget_chat(session_id: str, conn: Any) -> None:
    """A chat is being deleted: a side chat stops being one, and a deleted
    main chat's side chats become ordinary chats (a new main chat starts
    fresh)."""
    conn.execute("DELETE FROM side_chats WHERE session_id = ? OR main_session_id = ?", (session_id, session_id))
    conn.execute("DELETE FROM main_chats WHERE session_id = ?", (session_id,))
