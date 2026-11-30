"""Moving the end of a chat into a new chat when the talk changed topic.

A chat that started on one thing (a Sentry review) and moved on to another
(Stripe) can carry its latest turns into a new chat of their own. The
messages move as they are, ids and all. The old chat keeps a note of where
they went (``moves_out``) and the new chat a short background of the old one
(``carried``), which the Executive reads with the new chat's history.

A move can be taken back (``undo_move``) until the new chat has moved on.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openexecutive.memory.episodic import DB_PATH, _get_conn


def move_turns(
    session_id: str,
    from_reply_id: int,
    new_session_id: str,
    title: str,
    summary: str,
    owner_person_id: int | None,
    db_path: Path = DB_PATH,
) -> dict[str, Any] | None:
    """Move the turn answered by ``from_reply_id`` and everything after it
    from ``session_id`` into a new chat ``new_session_id``.

    The turn starts after the reply before it, so a person's message and its
    answer always move together. Who the old chat is shared with can read
    the new one too. Returns ``{"move_id", "message_count"}``, or None when
    ``from_reply_id`` is not one of the chat's replies or the move would
    take the whole chat (there is nothing to move it away from)."""
    now = datetime.now(UTC).isoformat()
    with _get_conn(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        reply = conn.execute(
            "SELECT id FROM chat_messages WHERE session_id = ? AND id = ? AND role = 'assistant'",
            (session_id, from_reply_id),
        ).fetchone()
        if reply is None:
            return None
        before = conn.execute(
            "SELECT MAX(id) AS id FROM chat_messages "
            "WHERE session_id = ? AND role = 'assistant' AND id < ?",
            (session_id, from_reply_id),
        ).fetchone()
        since = int(before["id"]) if before is not None and before["id"] is not None else 0
        if since == 0:
            return None
        ids = [
            int(r["id"])
            for r in conn.execute(
                "SELECT id FROM chat_messages WHERE session_id = ? AND id > ? ORDER BY id",
                (session_id, since),
            ).fetchall()
        ]
        if not ids:
            return None
        # The title is the one this move chose, kept like a name the owner
        # gave it, so the automatic title never writes over it.
        conn.execute(
            "INSERT INTO sessions (session_id, title, created_at, updated_at, caller_person_id, title_locked) "
            "VALUES (?, ?, ?, ?, ?, 1)",
            (new_session_id, title, now, now, owner_person_id),
        )
        # What the old chat is marked as goes with its messages: a chat that
        # read its owner's mail stays theirs alone (the moved messages may
        # quote it; when it read is left unknown, which keeps it so for
        # good), and one a host page wrote in stays marked so.
        conn.execute(
            "UPDATE sessions SET mail_private = (SELECT mail_private FROM sessions WHERE session_id = ?), "
            "host_wrote = (SELECT host_wrote FROM sessions WHERE session_id = ?) WHERE session_id = ?",
            (session_id, session_id, new_session_id),
        )
        conn.execute(
            "UPDATE chat_messages SET session_id = ? WHERE session_id = ? AND id > ?",
            (new_session_id, session_id, since),
        )
        # What the moved turns booked or left behind is the new chat's: a
        # Try again there takes a booking back, how it went is told there,
        # and deleting that chat deletes what was kept of its turns.
        # A turn's messages are saved when it ends, so what it booked
        # predates its own messages: cut at the reply before it instead.
        cut = conn.execute(
            "SELECT created_at FROM chat_messages WHERE id = ?", (since,)
        ).fetchone()
        _repoint_turn_rows(conn, session_id, new_session_id, str(cut["created_at"]))
        _copy_drive_memory(conn, session_id, new_session_id)
        # An earlier move out of the part that moved now leaves its note
        # (and its Undo) in the new chat, under the reply it follows.
        conn.execute(
            "UPDATE chat_moves SET from_session_id = ? "
            "WHERE from_session_id = ? AND undone_at IS NULL AND after_message_id > ?",
            (new_session_id, session_id, since),
        )
        # The newest message anywhere when the move was made: a message in
        # the new chat past it was written there since, so Undo stops.
        newest = conn.execute("SELECT MAX(id) AS id FROM chat_messages").fetchone()
        cur = conn.execute(
            "INSERT INTO chat_moves (from_session_id, to_session_id, after_message_id, "
            "first_message_id, last_message_id, message_count, summary, moved_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (session_id, new_session_id, since, ids[0], int(newest["id"]), len(ids), summary, owner_person_id, now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO session_shares (session_id, person_id, shared_by_person_id, created_at) "
            "SELECT ?, person_id, shared_by_person_id, ? FROM session_shares WHERE session_id = ?",
            (new_session_id, now, session_id),
        )
        conn.execute("UPDATE sessions SET updated_at = ? WHERE session_id = ?", (now, session_id))
        return {"move_id": int(cur.lastrowid or 0), "message_count": len(ids)}


def undo_move(move_id: int, db_path: Path = DB_PATH) -> str | None:
    """Put a move's messages back in the chat they came from and remove the
    new chat. Returns the old chat's id, or None when there is no such move,
    it was already taken back, or the new chat has moved on since (a new
    message there, or the chat deleted)."""
    now = datetime.now(UTC).isoformat()
    with _get_conn(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        move = conn.execute(
            "SELECT * FROM chat_moves WHERE id = ? AND undone_at IS NULL", (move_id,)
        ).fetchone()
        if move is None:
            return None
        to_id, from_id = move["to_session_id"], move["from_session_id"]
        if not from_id:
            # The chat it came from was deleted: nowhere to put them back.
            return None
        # Whatever the new chat holds came with the move, or came back to
        # it when a later move out of the moved part was taken back; a
        # message written there since the move is newer than any then.
        span = conn.execute(
            "SELECT MAX(id) AS hi FROM chat_messages WHERE session_id = ?", (to_id,)
        ).fetchone()
        exists = conn.execute("SELECT 1 FROM sessions WHERE session_id = ?", (to_id,)).fetchone()
        if exists is None or span["hi"] is None or span["hi"] > move["last_message_id"]:
            return None
        # The reply they followed was taken back (Try again) in the old
        # chat: put back by id, they would land before its redo.
        anchor = conn.execute(
            "SELECT 1 FROM chat_messages WHERE id = ? AND session_id = ?",
            (move["after_message_id"], from_id),
        ).fetchone()
        if anchor is None:
            return None
        conn.execute(
            "UPDATE chat_messages SET session_id = ? WHERE session_id = ?", (from_id, to_id)
        )
        _repoint_turn_rows(conn, to_id, str(from_id), None)
        # Notes of moves made out of the new chat come back with its messages.
        conn.execute(
            "UPDATE chat_moves SET from_session_id = ? WHERE from_session_id = ? AND undone_at IS NULL",
            (from_id, to_id),
        )
        conn.execute("DELETE FROM session_shares WHERE session_id = ?", (to_id,))
        conn.execute("DELETE FROM sessions WHERE session_id = ?", (to_id,))
        conn.execute("UPDATE chat_moves SET undone_at = ? WHERE id = ?", (now, move_id))
        conn.execute("UPDATE sessions SET updated_at = ? WHERE session_id = ?", (now, from_id))
        return str(from_id)


# What other stores keep per turn under the chat's id, as (table, the
# column naming the chat, when the row was written): texts booked from it
# (delegation.texts: the chat told how one went, and the one whose person
# asked), its turns kept for the nightly review (memory.chat_review), the
# questions it couldn't answer (memory.knowledge_gaps), and asks it noticed
# repeating and the schedule offers made of them (workflows.repeat_asks). They follow the turns they came from.
_TURN_ROWS = (
    ("delegation_text_sends", "tell_session", "created_at"),
    ("delegation_text_sends", "asked_in", "created_at"),
    ("chat_review_turns", "session_id", "created_at"),
    ("knowledge_gap_asks", "session_id", "asked_at"),
    ("repeat_asks", "session_id", "created_at"),
    ("repeat_ask_offers", "session_id", "created_at"),
)


def _repoint_turn_rows(conn: Any, from_id: str, to_id: str, since: str | None) -> None:
    """Rows kept for chat ``from_id``'s turns written after ``since`` (an
    ISO time; None: all of them) now belong to ``to_id``."""
    present = {
        str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    for table, column, written in _TURN_ROWS:
        if table not in present:
            continue
        conn.execute(
            f"UPDATE {table} SET {column} = ? "  # noqa: S608 - constant names only
            f"WHERE {column} = ? AND (? IS NULL OR {written} > ?)",
            (to_id, from_id, since, since),
        )


_DRIVE_FILE_COLUMNS = (
    "person_id, file_id, name, mime_type, link, summary, opened, found_by, first_seen_at, last_seen_at"
)


def _copy_drive_memory(conn: Any, from_id: str, to_id: str) -> None:
    """The Drive files and searches the old chat remembers (memory.drive_reads)
    are the new chat's too: "the file you opened" there still finds it. Copied,
    not moved, since that memory is the whole chat's, not one turn's."""
    present = {
        str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    if "session_drive_files" in present:
        conn.execute(
            f"INSERT OR IGNORE INTO session_drive_files (session_id, {_DRIVE_FILE_COLUMNS}) "  # noqa: S608
            f"SELECT ?, {_DRIVE_FILE_COLUMNS} FROM session_drive_files WHERE session_id = ?",
            (to_id, from_id),
        )
    if "session_drive_searches" in present:
        conn.execute(
            "INSERT INTO session_drive_searches (session_id, person_id, query, result_count, searched_at) "
            "SELECT ?, person_id, query, result_count, searched_at FROM session_drive_searches WHERE session_id = ?",
            (to_id, from_id),
        )


def forget_chat(session_id: str, conn: Any) -> None:
    """A chat is being deleted. A move into it goes with it (one taken back
    stays on record, as taken back). A move out of
    it stays, so the chat its messages went to keeps its background, but no
    longer names the deleted chat: a new chat that later takes the id (any
    web chat id is free once deleted) never inherits the note or the Undo."""
    conn.execute("DELETE FROM chat_moves WHERE to_session_id = ? AND undone_at IS NULL", (session_id,))
    conn.execute(
        "UPDATE chat_moves SET from_session_id = '' WHERE from_session_id = ?", (session_id,)
    )


def source_moved_on(move: dict[str, Any], db_path: Path = DB_PATH) -> bool:
    """Whether the chat a move came out of has messages after the point it
    was moved from, so the moved turn, put back, would no longer be its
    last."""
    if not move.get("from_session_id") or not db_path.exists():
        return False
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM chat_messages WHERE session_id = ? AND id > ? LIMIT 1",
            (move["from_session_id"], move["after_message_id"]),
        ).fetchone()
    return row is not None


def get_move(move_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    """One move that still stands, or None."""
    if not db_path.exists():
        return None
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM chat_moves WHERE id = ? AND undone_at IS NULL", (move_id,)
        ).fetchone()
    return dict(row) if row is not None else None


def moves_out(session_id: str, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    """Where this chat's messages went: one entry per move that still
    stands and whose new chat still exists, oldest first. ``after_message_id``
    is the reply the moved messages followed, where the chat shows the note."""
    if not db_path.exists():
        return []
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT m.id, m.to_session_id, s.title, m.after_message_id, m.message_count, m.created_at "
            "FROM chat_moves m JOIN sessions s ON s.session_id = m.to_session_id "
            "WHERE m.from_session_id = ? AND m.undone_at IS NULL ORDER BY m.id",
            (session_id,),
        ).fetchall()
    return [
        {
            "move_id": int(r["id"]),
            "session_id": str(r["to_session_id"]),
            "title": str(r["title"]),
            "after_message_id": int(r["after_message_id"]),
            "message_count": int(r["message_count"]),
            "moved_at": str(r["created_at"]),
        }
        for r in rows
    ]


def carried(session_id: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    """The chat this one was moved out of, and the background carried over
    from it: ``move_id``, ``session_id``, ``title`` (None once that chat is
    deleted) and ``summary``. None for a chat that wasn't moved out of one."""
    if not db_path.exists():
        return None
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT m.id, m.from_session_id, m.summary, s.title FROM chat_moves m "
            "LEFT JOIN sessions s ON s.session_id = m.from_session_id "
            "WHERE m.to_session_id = ? AND m.undone_at IS NULL ORDER BY m.id DESC LIMIT 1",
            (session_id,),
        ).fetchone()
    if row is None:
        return None
    return {
        "move_id": int(row["id"]),
        "session_id": str(row["from_session_id"]) if row["title"] is not None else None,
        "title": str(row["title"]) if row["title"] is not None else None,
        "summary": str(row["summary"] or ""),
    }


def _branch_state(session_id: str, db_path: Path) -> dict[str, Any]:
    if not db_path.exists():
        return {}
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT branch_topics FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
    if row is None or not row["branch_topics"]:
        return {}
    try:
        state = json.loads(row["branch_topics"])
    except (ValueError, TypeError):
        return {}
    return state if isinstance(state, dict) else {}


def _change_state(
    session_id: str, change: Callable[[dict[str, Any]], bool], db_path: Path
) -> bool:
    """Read the chat's branch state, let ``change`` edit it, and save it if
    ``change`` says so, all in one transaction: two asks at once never
    write over each other. Returns whether it saved."""
    if not db_path.exists():
        return False
    with _get_conn(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT branch_topics FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        if row is None:
            return False
        try:
            state = json.loads(row["branch_topics"]) if row["branch_topics"] else {}
        except (ValueError, TypeError):
            state = {}
        if not isinstance(state, dict):
            state = {}
        if not change(state):
            return False
        conn.execute(
            "UPDATE sessions SET branch_topics = ? WHERE session_id = ?", (json.dumps(state), session_id)
        )
    return True


def _topic_key(topic: str) -> str:
    return " ".join(topic.lower().split())


def branch_topics(session_id: str, db_path: Path = DB_PATH) -> list[str]:
    """The topics this chat was already offered a new chat for, or kept."""
    topics = _branch_state(session_id, db_path).get("topics")
    return [str(t) for t in topics if isinstance(t, str)] if isinstance(topics, list) else []


def saved_offer(session_id: str, reply_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    """The new-chat offer made under reply ``reply_id``, while it is still
    open (not kept here, not taken). None otherwise."""
    offer = _branch_state(session_id, db_path).get("offer")
    if isinstance(offer, dict) and offer.get("reply_id") == reply_id:
        return offer
    return None


def reply_written_at(reply_id: int, db_path: Path = DB_PATH) -> datetime | None:
    """When a message was written, or None if unknown."""
    if not db_path.exists():
        return None
    with _get_conn(db_path) as conn:
        row = conn.execute("SELECT created_at FROM chat_messages WHERE id = ?", (reply_id,)).fetchone()
    try:
        at = datetime.fromisoformat(str(row["created_at"])) if row is not None else None
    except ValueError:
        return None
    if at is not None and at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return at


def checked_reply(session_id: str, db_path: Path = DB_PATH) -> int:
    """The latest reply already judged for a new topic (offered or not), so
    reopening the chat never asks again about it; 0 if none."""
    checked = _branch_state(session_id, db_path).get("checked")
    return checked if isinstance(checked, int) else 0


def note_checked(session_id: str, reply_id: int, db_path: Path = DB_PATH) -> None:
    """Remember that reply ``reply_id`` was judged and needs no offer."""

    def change(state: dict[str, Any]) -> bool:
        if reply_id <= int(state.get("checked") or 0):
            return False
        state["checked"] = reply_id
        return True

    _change_state(session_id, change, db_path)


def note_offer(session_id: str, offer: dict[str, Any], db_path: Path = DB_PATH) -> bool:
    """Remember the offer made under a reply (``reply_id``, ``topic``,
    ``from_topic``): its topic is never offered again in this chat, and the
    same reply shows it again when the chat is reopened. False, saving
    nothing, when that reply was judged meanwhile or the topic offered
    already (two asks at once: the later one never brings back an offer
    answered in between)."""
    key = _topic_key(str(offer.get("topic") or ""))
    reply_id = int(offer.get("reply_id") or 0)

    def change(state: dict[str, Any]) -> bool:
        topics = [str(t) for t in state.get("topics") or [] if isinstance(t, str)]
        if int(state.get("checked") or 0) >= reply_id or (key and key in topics):
            return False
        state["topics"] = [*topics, key][-20:] if key else topics
        state["offer"] = offer
        state["checked"] = reply_id
        return True

    return _change_state(session_id, change, db_path)


def close_offer(session_id: str, db_path: Path = DB_PATH) -> None:
    """The person kept the talk here (or moved it): the offer goes away and
    its topic stays offered."""
    _change_state(session_id, lambda state: state.pop("offer", None) is not None, db_path)
