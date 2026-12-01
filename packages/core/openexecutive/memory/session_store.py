from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from openexecutive.memory.conversation_ids import is_rolling
from openexecutive.memory.drive_reads import delete_session_drive_memory
from openexecutive.memory.episodic import DB_PATH, _get_conn


def create_session(
    session_id: str,
    title: str,
    created_at: str,
    caller_person_id: int | None = None,
    db_path: Path = DB_PATH,
) -> None:
    with _get_conn(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO sessions (session_id, title, created_at, updated_at, caller_person_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (session_id, title, created_at, created_at, caller_person_id),
        )
        # Bind the owner late if turn 1 landed without a resolved caller
        # (e.g. principal not yet seeded, or DB lookup transiently failed)
        # and turn 2 succeeded in resolving one. INSERT OR IGNORE would
        # otherwise leave the row orphaned with caller_person_id = NULL,
        # invisible to its real owner forever.
        if caller_person_id is not None:
            conn.execute(
                "UPDATE sessions SET caller_person_id = ? "
                "WHERE session_id = ? AND caller_person_id IS NULL",
                (caller_person_id, session_id),
            )


def update_session_title(session_id: str, title: str, db_path: Path = DB_PATH) -> None:
    """The automatic title (a placeholder, then a generated one). Never
    replaces a name the owner gave the chat (``rename_session``)."""
    with _get_conn(db_path) as conn:
        conn.execute(
            "UPDATE sessions SET title = ? WHERE session_id = ? AND title_locked = 0",
            (title, session_id),
        )


def rename_session(session_id: str, title: str, db_path: Path = DB_PATH) -> bool:
    """The owner's own name for a chat, kept from then on. False when there
    is no such chat."""
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            "UPDATE sessions SET title = ?, title_locked = 1 WHERE session_id = ?",
            (title, session_id),
        )
        return cur.rowcount > 0


def set_pinned(session_id: str, pinned: bool, db_path: Path = DB_PATH) -> bool:
    """Pin a chat to the top of its owner's list, or unpin it. Pinning again
    keeps the first pin's time. False when there is no such chat."""
    now = datetime.now(UTC).isoformat()
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            "UPDATE sessions SET pinned_at = CASE WHEN ? THEN COALESCE(pinned_at, ?) END "
            "WHERE session_id = ?",
            (1 if pinned else 0, now, session_id),
        )
        return cur.rowcount > 0



def as_utc(value: Any) -> Any:
    """A stored time as UTC with its offset. Times are stored in UTC, but a
    chat's first row used to be written without an offset, which a browser
    reads as its own local time. Anything else is returned as it is."""
    if isinstance(value, str) and len(value) >= 19 and value[10:11] == "T":
        tail = value[19:]
        if not tail.endswith("Z") and "+" not in tail and "-" not in tail:
            return value + "+00:00"
    return value


def _times_utc(item: dict[str, Any]) -> dict[str, Any]:
    for key in ("created_at", "updated_at"):
        if key in item:
            item[key] = as_utc(item[key])
    return item


def update_session_timestamp(session_id: str, db_path: Path = DB_PATH) -> None:
    now = datetime.now(UTC).isoformat()
    with _get_conn(db_path) as conn:
        conn.execute("UPDATE sessions SET updated_at = ? WHERE session_id = ?", (now, session_id))


def save_message(
    session_id: str,
    role: str,
    content: str | list[dict[str, Any]],
    db_path: Path = DB_PATH,
    action_chips: str | None = None,
    stopped: bool = False,
    sender_person_id: int | None = None,
    sources: str | None = None,
    sender_surface: str | None = None,
    steps: str | None = None,
) -> int:
    """Persist one chat message and return its row id. ``action_chips`` is a
    JSON-encoded list of the assistant turn's action-chip dicts (or None), so
    reopening a saved session restores the ✓ tool-action pills instead of bare
    prose. ``stopped`` marks an assistant message the user halted mid-stream,
    so the reply is not read back as a complete one. ``sender_person_id`` is
    the rostered Person who actually wrote a user message — pass the resolved
    sender, never the session owner's principal fallback, so per-person
    learning never reads an outsider's words as someone on the roster.
    ``sources`` is the JSON ``TurnSources.payload()`` of an assistant reply —
    what it looked at and which areas it had to leave out — or None.
    ``sender_surface`` is ``"host"`` for a user message a host origin's page
    sent (``host_wrote``). ``steps`` is the JSON timeline of what an
    assistant reply did (``orchestrator.turn_timeline``), or None."""
    text = content if isinstance(content, str) else str(content)
    now = datetime.now(UTC).isoformat()
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO chat_messages "
            "(session_id, role, content, created_at, action_chips, stopped, sender_person_id, "
            "sources, sender_surface, steps) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session_id, role, text, now, action_chips, 1 if stopped else 0,
                sender_person_id, sources, sender_surface, steps,
            ),
        )
        if role == "user" and sender_surface == "host":
            conn.execute("UPDATE sessions SET host_wrote = 1 WHERE session_id = ?", (session_id,))
        return int(cur.lastrowid or 0)


def mark_host_wrote(session_id: str, db_path: Path = DB_PATH) -> bool:
    """Mark ``session_id`` as written in by a host origin's page, now, before
    its turn is saved (``host_wrote``). Never cleared. Whether the mark is
    stored: False when the conversation has no row to carry it."""
    with _get_conn(db_path) as conn:
        cur = conn.execute("UPDATE sessions SET host_wrote = 1 WHERE session_id = ?", (session_id,))
        return cur.rowcount > 0


def host_wrote(session_id: str, db_path: Path = DB_PATH) -> bool:
    """Whether a host origin's page wrote any user message in this
    conversation (``sender_surface`` ``"host"``). Every turn in it is then
    held to the host surface's read-only rules, from any page: the line stays
    in the conversation the model reads, and a script on that page could have
    written it. It sticks (``sessions.host_wrote``): taking the line back
    (Try again, Edit) must not hand its words to a turn that may act."""
    if not db_path.exists():
        return False
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM sessions WHERE session_id = ? AND host_wrote = 1 "
            "UNION ALL SELECT 1 FROM chat_messages WHERE session_id = ? AND role = 'user' "
            "AND sender_surface = 'host' LIMIT 1",
            (session_id, session_id),
        ).fetchone()
    return row is not None


FEEDBACK_VALUES = frozenset({"up", "down"})
_FEEDBACK_NOTE_MAX = 500


def set_message_feedback(
    session_id: str,
    message_id: int,
    feedback: str | None,
    note: str | None = None,
    db_path: Path = DB_PATH,
    by_person_id: int | None = None,
) -> bool:
    """Record 👍/👎 (or clear it with ``None``) on one assistant message.

    Scoped by ``session_id`` as well as the id so a caller cannot rate a
    message in a session it does not own by guessing ids. Returns False when
    no assistant message matched. ``by_person_id`` is who left it (the
    resolved caller), so per-person learning reads only a person's own
    reactions."""
    if feedback is not None and feedback not in FEEDBACK_VALUES:
        raise ValueError(f"feedback must be one of {sorted(FEEDBACK_VALUES)} or None")
    clean_note = (note or "").strip()[:_FEEDBACK_NOTE_MAX] or None
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            "UPDATE chat_messages SET feedback = ?, feedback_note = ?, feedback_by_person_id = ? "
            "WHERE id = ? AND session_id = ? AND role = 'assistant'",
            (feedback, clean_note if feedback is not None else None,
             by_person_id if feedback is not None else None, message_id, session_id),
        )
        return cur.rowcount > 0


def load_messages(
    session_id: str, db_path: Path = DB_PATH, *, with_senders: bool = False
) -> list[dict[str, Any]]:
    """The conversation, oldest first. ``with_senders`` adds who wrote each
    user message (``sender_person_id``, when known), for a chat more than one
    person writes in (``shared_with``)."""
    if not db_path.exists():
        return []
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT id, role, content, action_chips, stopped, feedback, sources, sender_person_id, steps, note "
            "FROM chat_messages "
            "WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        msg: dict[str, Any] = {"role": row["role"], "content": row["content"]}
        # The row id lets the UI attach 👍/👎 to a reloaded reply, and name
        # the turn it takes back when the person edits their message or asks
        # again (``rewind_last_turn``). Only on assistant rows, alongside
        # `feedback`, for the same reason as `actions` below: untouched user
        # rows keep their exact shape.
        if row["role"] == "assistant":
            msg["id"] = row["id"]
            if row["feedback"]:
                msg["feedback"] = row["feedback"]
        elif with_senders and row["sender_person_id"] is not None:
            msg["sender_person_id"] = int(row["sender_person_id"])
        raw = row["action_chips"]
        if raw:
            try:
                chips = json.loads(raw)
            except (ValueError, TypeError):
                chips = None
            if chips:
                msg["actions"] = chips
        # Attached only when true, like `actions` above, so untouched rows keep
        # the exact dict shape every existing consumer expects. Safe to ride
        # along into `Session.conversation_history`: the Executive rebuilds each
        # history turn as {"role", "content"}, so extra keys never reach the
        # Anthropic payload.
        if row["stopped"]:
            msg["stopped"] = True
        # What the reply looked at, for the web chat to show under it. Same
        # attach-only-when-present rule as `actions`.
        if row["role"] == "assistant" and row["sources"]:
            try:
                sources = json.loads(row["sources"])
            except (ValueError, TypeError):
                sources = None
            if isinstance(sources, dict):
                msg["sources"] = sources
        # A line about a side chat (memory.side_chats.post_note), which the
        # main chat shows small, with an Open on that chat.
        if row["role"] == "assistant" and row["note"]:
            try:
                note = json.loads(row["note"])
            except (ValueError, TypeError):
                note = None
            if isinstance(note, dict):
                msg["note"] = note
        # What the reply did, step by step, for its "What I did" timeline.
        if row["role"] == "assistant" and row["steps"]:
            from openexecutive.orchestrator.turn_timeline import from_saved

            try:
                timeline = from_saved(json.loads(row["steps"]))
            except (ValueError, TypeError):
                timeline = None
            if timeline is not None:
                msg["steps"] = timeline
        out.append(msg)
    return out


def replies_after(session_id: str, since: str, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    """The Executive's messages in ``session_id`` saved after ``since`` (ISO
    8601), oldest first, as ``{"content", "actions", "at"}``: what a chat said
    after a turn ended, such as how a call it placed went or the answer to a
    question it asked. A reply stopped part-way is left out."""
    if not session_id or not db_path.exists():
        return []
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT content, action_chips, created_at FROM chat_messages "
            "WHERE session_id = ? AND role = 'assistant' AND created_at > ? AND stopped = 0 ORDER BY id",
            (session_id, since),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            chips = json.loads(row["action_chips"] or "[]")
        except (ValueError, TypeError):
            chips = []
        out.append({
            "content": str(row["content"] or ""), "actions": chips if isinstance(chips, list) else [],
            "at": str(row["created_at"] or ""),
        })
    return out


def list_sessions(
    caller_person_id: int,
    db_path: Path = DB_PATH,
) -> list[dict[str, Any]]:
    """List sessions owned by `caller_person_id`: pinned ones first (newest
    pin first, with ``pinned_at``), then the rest newest first.

    Legacy rows with caller_person_id IS NULL (created before this column
    existed) are excluded — the comparison `NULL = ?` never matches in
    SQLite. Only the principal can still open them by id (see
    `api.routes.chat._session_access`).

    Each row adds ``preview``: the last message as one line (``_preview``),
    and ``unread`` when the Executive wrote in it since the caller last read
    it (``mark_seen``).
    """
    if not db_path.exists():
        return []
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT s.session_id, s.title, s.created_at, s.updated_at, s.pinned_at,
                   s.topic_id, COUNT(m.id) AS message_count, MAX(m.id) AS last_id,
                   mc.person_id AS main_of, sc.status AS side_status, sc.lead AS side_lead,
                   sc.line AS side_line, sc.done_at AS side_done_at,
                   sc.main_session_id AS side_main
            FROM sessions s
            LEFT JOIN chat_messages m ON m.session_id = s.session_id
            LEFT JOIN main_chats mc ON mc.session_id = s.session_id
            LEFT JOIN side_chats sc ON sc.session_id = s.session_id
            WHERE s.caller_person_id = ?
            GROUP BY s.session_id
            ORDER BY s.pinned_at IS NULL, s.pinned_at DESC, s.updated_at DESC
            """,
            (caller_person_id,),
        ).fetchall()
        # Each chat's last message, by its id (the primary key), so the
        # preview costs no second pass over the messages.
        last_ids = [row["last_id"] for row in rows if row["last_id"] is not None]
        last: dict[int, Any] = {}
        for at in range(0, len(last_ids), _IN_BATCH):
            batch = last_ids[at:at + _IN_BATCH]
            marks = ",".join("?" * len(batch))
            for msg in conn.execute(
                "SELECT id, role, substr(content, 1, ?) AS content, sender_person_id FROM chat_messages "
                f"WHERE id IN ({marks})",
                [_PREVIEW_READ_CHARS, *batch],
            ):
                last[msg["id"]] = msg
        unread = _unread_by_session(conn, caller_person_id)
    # A chat-app conversation started with /new has a row before it has a
    # word in it; it shows once the first turn lands.
    out: list[dict[str, Any]] = []
    for row in rows:
        if not row["message_count"] and is_rolling(str(row["session_id"])):
            continue
        item = _times_utc({
            k: row[k]
            for k in ("session_id", "title", "created_at", "updated_at", "message_count")
        })
        if row["pinned_at"]:
            item["pinned_at"] = row["pinned_at"]
        if row["topic_id"] is not None:
            item["topic_id"] = row["topic_id"]
        msg = last.get(row["last_id"]) if row["last_id"] is not None else None
        # In a shared chat the last message may be a teammate's: no "You: ".
        mine = msg is not None and msg["sender_person_id"] in (None, caller_person_id)
        item["preview"] = _preview(msg["role"], msg["content"], mine=mine) if msg is not None else None
        if unread.get(row["session_id"]):
            item["unread"] = unread[row["session_id"]]
        # Their main chat, and the side chats it started (memory.side_chats).
        if row["main_of"] is not None:
            item["main"] = True
        if row["side_status"] is not None:
            from openexecutive.memory.side_chats import lead_name

            item["side"] = {
                "status": row["side_status"],
                "lead": row["side_lead"] or "",
                "lead_name": lead_name(row["side_lead"] or ""),
                "line": row["side_line"] or "",
                "done_at": row["side_done_at"],
                "main_session_id": row["side_main"],
            }
        out.append(item)
    return out


def mark_seen(session_id: str, person_id: int, up_to: int, db_path: Path = DB_PATH) -> None:
    """Note that ``person_id`` has read ``session_id`` up to message id
    ``up_to``. Never moves back, so a slow page can't make a newer reply new
    again."""
    if up_to <= 0:
        return
    with _get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO chat_seen (session_id, person_id, up_to) VALUES (?, ?, ?) "
            "ON CONFLICT(session_id, person_id) DO UPDATE SET up_to = MAX(up_to, excluded.up_to)",
            (session_id, person_id, up_to),
        )


def mark_reply_seen(
    session_id: str, person_id: int, reply_id: int, since: int, db_path: Path = DB_PATH
) -> bool:
    """Mark the reply a person watched stream in (``reply_id``) read, unless
    something else wrote in the chat while it ran (after ``since``, the
    newest reply when the turn began): a text's outcome saved then is still
    new to them, and one mark covers every id below it. Whether it marked."""
    with _get_conn(db_path) as conn:
        between = conn.execute(
            "SELECT 1 FROM chat_messages WHERE session_id = ? AND role = 'assistant' "
            "AND id > ? AND id < ? LIMIT 1",
            (session_id, since, reply_id),
        ).fetchone()
    if between is not None:
        return False
    mark_seen(session_id, person_id, reply_id, db_path=db_path)
    return True


def mark_one_reply_seen(session_id: str, person_id: int, reply_id: int, db_path: Path = DB_PATH) -> bool:
    """Mark one reply a page showed the person read (an ask's answer on its
    row), unless a reply they haven't read comes before it: one mark covers
    every id below it, and that one they never saw. Whether it marked."""
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT up_to FROM chat_seen WHERE session_id = ? AND person_id = ?",
            (session_id, person_id),
        ).fetchone()
    since = int(row["up_to"]) if row is not None else 0
    if reply_id <= since:
        return True
    return mark_reply_seen(session_id, person_id, reply_id, since, db_path=db_path)


def _unread_by_session(conn: Any, caller_person_id: int) -> dict[str, int]:
    """How many of the Executive's messages in each of the caller's own chats
    came after what they last read (``mark_seen``). A chat app's conversation
    is left out: it is read in that app."""
    # Per chat of theirs (idx_sessions_caller), a range over that chat's
    # messages past what they read (idx_chat_messages_session), never their
    # whole history.
    rows = conn.execute(
        f"""
        SELECT s.session_id,
               (SELECT COUNT(*) FROM chat_messages m
                 WHERE m.session_id = s.session_id
                   AND m.id > COALESCE(
                       (SELECT c.up_to FROM chat_seen c
                         WHERE c.session_id = s.session_id AND c.person_id = ?), 0)
                   AND m.role = 'assistant') AS n
        FROM sessions s
        WHERE s.caller_person_id = ? AND {_NOT_CHAT_APP}
        """,
        (caller_person_id, caller_person_id, *(f"{p}%" for p in _CHAT_APP_PREFIXES)),
    ).fetchall()
    return {
        str(r["session_id"]): int(r["n"])
        for r in rows
        if r["n"] and not _read_in_chat_app(str(r["session_id"]))
    }


# The chat apps' namespaces (the web's `sessionChannel` reads the same ones):
# their conversations, threads and email threads included, are read there.
_CHAT_APP_PREFIXES = ("slack:", "telegram:", "discord:", "email:", "google_chat:")
# The same, in SQL, so the count never reads those conversations' messages
# (static text; the prefixes are bound as parameters).
_NOT_CHAT_APP = " AND ".join("s.session_id NOT LIKE ?" for _ in _CHAT_APP_PREFIXES)


def _read_in_chat_app(session_id: str) -> bool:
    """Whether a conversation is read in a chat app (or by email), not here:
    any of the apps' namespaces, or a stream an adapter cuts (``is_rolling``)."""
    return session_id.startswith(_CHAT_APP_PREFIXES) or is_rolling(session_id)


def unread_chat_count(caller_person_id: int, db_path: Path = DB_PATH) -> int:
    """How many of the caller's own chats have a reply they haven't read."""
    if not db_path.exists():
        return 0
    with _get_conn(db_path) as conn:
        return len(_unread_by_session(conn, caller_person_id))


_PREVIEW_CHARS = 120
# How much of a last message the list reads: enough to fill the preview once
# Markdown marks are gone, without loading a long answer in full per chat.
_PREVIEW_READ_CHARS = 2000
# Ids per IN (...) query, under SQLite's bound-parameter limit.
_IN_BATCH = 500
# Markdown's marks, which read as noise in a one-line preview: a link keeps
# its text; emphasis, code ticks, and a heading's or quote's lead go. An
# underscore inside a word (snake_case) and a # mid-line (C#) stay.
_MARKDOWN_MARKS = re.compile(
    r"\[([^\]]*)\]\([^)]*\)|`+|\*+|(?<!\w)_+|_+(?!\w)|^[ \t]*#+[ \t]|^[ \t]*>[ \t]?",
    re.MULTILINE,
)


def _preview(role: str | None, content: str | None, *, mine: bool = True) -> str | None:
    """The chat's last message as one plain line, about ``_PREVIEW_CHARS``
    long, with "You: " before the person's own words (``mine``: not someone
    else's in a shared chat); None for no message."""
    if content is None:
        return None
    text = _MARKDOWN_MARKS.sub(lambda m: m.group(1) or " ", str(content))
    text = " ".join(text.split())
    if not text:
        return None
    if len(text) > _PREVIEW_CHARS:
        cut = text.rfind(" ", 0, _PREVIEW_CHARS)
        text = text[: cut if cut > _PREVIEW_CHARS // 2 else _PREVIEW_CHARS].rstrip(" ,.;:") + "…"
    return f"You: {text}" if role == "user" and mine else text


_SEARCH_LIMIT = 50
_SNIPPET_CHARS = 160


def _like_pattern(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _snippet(content: str, query: str) -> str:
    """About ``_SNIPPET_CHARS`` of ``content`` around the first match of
    ``query``, on one line, with … where it was cut."""
    text = " ".join(str(content or "").split())
    at = text.lower().find(query.lower())
    if at < 0:
        return text[:_SNIPPET_CHARS] + ("…" if len(text) > _SNIPPET_CHARS else "")
    lead = max(0, (_SNIPPET_CHARS - len(query)) // 3)
    start = max(0, at - lead)
    if start:
        space = text.find(" ", start)
        start = space + 1 if 0 <= space < at else start
    end = min(len(text), start + _SNIPPET_CHARS)
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def search_sessions(
    caller_person_id: int,
    query: str,
    db_path: Path = DB_PATH,
) -> list[dict[str, Any]]:
    """The caller's own chats whose title or messages contain ``query``
    (case-insensitive), newest first, at most ``_SEARCH_LIMIT``.

    Scoped exactly like ``list_sessions`` (the caller's own rows), so nobody
    else's conversation can match. Each row adds ``match_count`` (how many
    messages contain the words; 0 when only the title does) and ``snippet``
    (the newest matching message around the match, prefixed with who said
    it), or None for a title-only match."""
    q = " ".join(query.split())
    if not q or not db_path.exists():
        return []
    pattern = _like_pattern(q)
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT s.session_id, s.title, s.created_at, s.updated_at, s.topic_id,
                   (SELECT COUNT(*) FROM chat_messages m
                     WHERE m.session_id = s.session_id) AS message_count,
                   (SELECT COUNT(*) FROM chat_messages m
                     WHERE m.session_id = s.session_id
                       AND m.content LIKE ? ESCAPE '\\') AS match_count,
                   s.title LIKE ? ESCAPE '\\' AS title_match
            FROM sessions s
            WHERE s.caller_person_id = ?
            ORDER BY s.updated_at DESC
            """,
            (pattern, pattern, caller_person_id),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            if not row["message_count"] and is_rolling(str(row["session_id"])):
                continue
            if not row["match_count"] and not row["title_match"]:
                continue
            item = _times_utc({
                k: row[k]
                for k in ("session_id", "title", "created_at", "updated_at",
                          "message_count", "match_count")
            })
            if row["topic_id"] is not None:
                item["topic_id"] = row["topic_id"]
            item["snippet"] = None
            if row["match_count"]:
                hit = conn.execute(
                    "SELECT role, content FROM chat_messages "
                    "WHERE session_id = ? AND content LIKE ? ESCAPE '\\' "
                    "ORDER BY id DESC LIMIT 1",
                    (row["session_id"], pattern),
                ).fetchone()
                if hit is not None:
                    who = "You" if hit["role"] == "user" else "Executive"
                    item["snippet"] = f"{who}: {_snippet(hit['content'], q)}"
            out.append(item)
            if len(out) >= _SEARCH_LIMIT:
                break
    return out


_PAST_CHAT_WORDS = 8
_PAST_CHAT_LIMIT = 8
_PAST_CHAT_PER_CHAT = 2
_PAST_CHAT_EXCERPT_CHARS = 700


def _excerpt(content: str, words: list[str], chars: int) -> str:
    """About ``chars`` of ``content`` on one line, starting a little before
    the first of ``words`` it holds, with … where it was cut."""
    text = " ".join(str(content or "").split())
    low = text.lower()
    hits = [at for at in (low.find(w) for w in words) if at >= 0]
    at = min(hits) if hits else 0
    start = max(0, at - chars // 4)
    if start:
        space = text.find(" ", start)
        start = space + 1 if 0 <= space < at else start
    end = min(len(text), start + chars)
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def search_past_messages(
    caller_person_id: int,
    query: str,
    *,
    exclude_session_id: str | None = None,
    db_path: Path = DB_PATH,
) -> list[dict[str, Any]]:
    """Messages in the caller's own earlier chats that hold every word of
    ``query`` (case-insensitive): the Executive's answers first, then the
    caller's own words, newest first within each, at most
    ``_PAST_CHAT_PER_CHAT`` from one chat and ``_PAST_CHAT_LIMIT`` in all.

    Scoped like ``search_sessions`` (the caller's own rows, never a chat
    shared with them), without ``exclude_session_id`` (the chat in
    progress, whose history the turn already has). Each row: ``session_id``,
    ``title``, ``said_at`` (the message's time), ``role``, ``excerpt``
    around the first match, and ``mail_private`` (``mark_mail_private``)."""
    from openexecutive.orchestrator.content_trust import unwrapped

    words = [w for w in " ".join(query.split()).lower().split(" ") if len(w) > 1][:_PAST_CHAT_WORDS]
    if not words or not db_path.exists():
        return []
    where = " AND ".join("m.content LIKE ? ESCAPE '\\'" for _ in words)
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT m.session_id, s.title, m.role, m.content, m.created_at,
                   COALESCE(s.mail_private, 0) AS mail_private
            FROM chat_messages m JOIN sessions s ON s.session_id = m.session_id
            WHERE s.caller_person_id = ? AND m.session_id != ?
              AND m.role IN ('assistant', 'user') AND {where}
            ORDER BY m.role = 'assistant' DESC, m.id DESC
            LIMIT 200
            """,
            (caller_person_id, exclude_session_id or "", *(_like_pattern(w) for w in words)),
        ).fetchall()
    out: list[dict[str, Any]] = []
    per_chat: dict[str, int] = {}
    for row in rows:
        sid = str(row["session_id"])
        if per_chat.get(sid, 0) >= _PAST_CHAT_PER_CHAT:
            continue
        per_chat[sid] = per_chat.get(sid, 0) + 1
        out.append({
            "session_id": sid,
            "title": row["title"],
            "said_at": row["created_at"],
            "role": row["role"],
            # Our own block labels left out: cut by the excerpt, they read
            # as text trying to give orders (content_trust.unwrapped).
            "excerpt": _excerpt(unwrapped(row["content"]), words, _PAST_CHAT_EXCERPT_CHARS),
            "mail_private": bool(row["mail_private"]),
        })
        if len(out) >= _PAST_CHAT_LIMIT:
            break
    return out


_RECENT_CHAT_LIMIT = 15


def recent_own_chats(
    caller_person_id: int,
    *,
    since: str,
    exclude_session_id: str | None = None,
    limit: int = _RECENT_CHAT_LIMIT,
    db_path: Path = DB_PATH,
) -> list[dict[str, Any]]:
    """The caller's own chats with a message since ``since`` (ISO time),
    newest first, at most ``limit``: ``title``, ``updated_at`` and
    ``mail_private`` (``mark_mail_private``: its title can quote someone
    else's mail, so the caller decides whether to show it).

    Scoped like ``search_past_messages`` (chats they own, never one shared
    with them), without ``exclude_session_id`` (the chat in progress)."""
    if not db_path.exists():
        return []
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT s.title, s.updated_at, COALESCE(s.mail_private, 0) AS mail_private
            FROM sessions s
            WHERE s.caller_person_id = ? AND s.session_id != ?
              AND datetime(s.updated_at) >= datetime(?)
              AND EXISTS (SELECT 1 FROM chat_messages m WHERE m.session_id = s.session_id)
            ORDER BY s.updated_at DESC
            LIMIT ?
            """,
            (caller_person_id, exclude_session_id or "", since, max(0, int(limit))),
        ).fetchall()
    return [
        {
            "title": str(row["title"] or ""),
            "updated_at": str(row["updated_at"] or ""),
            "mail_private": bool(row["mail_private"]),
        }
        for row in rows
    ]


def delete_session(session_id: str, db_path: Path = DB_PATH) -> bool:
    from openexecutive.orchestrator import conversation_files

    conversation_files.forget(session_id)
    if not db_path.exists():
        return False
    with _get_conn(db_path) as conn:
        conn.execute("DELETE FROM chat_messages WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM session_shares WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM chat_seen WHERE session_id = ?", (session_id,))
        from openexecutive.memory.chat_branch import forget_chat

        forget_chat(session_id, conn)
        from openexecutive.memory.side_chats import forget_chat as forget_side_chat

        forget_side_chat(session_id, conn)
        cur = conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
        deleted = cur.rowcount > 0
    delete_session_drive_memory(session_id, db_path)
    from openexecutive.memory.chat_review import forget_session

    forget_session(session_id, db_path=db_path)
    from openexecutive.workflows.repeat_asks import forget_session as forget_asks

    forget_asks(session_id, db_path=db_path)
    return deleted


def get_session_metadata(session_id: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    if not db_path.exists():
        return None
    with _get_conn(db_path) as conn:
        row = conn.execute(
            """
            SELECT s.session_id, s.title, s.created_at, s.updated_at, s.pinned_at,
                   s.topic_id, COUNT(m.id) AS message_count
            FROM sessions s
            LEFT JOIN chat_messages m ON m.session_id = s.session_id
            WHERE s.session_id = ?
            GROUP BY s.session_id
            """,
            (session_id,),
        ).fetchone()
    if row is None:
        return None
    meta = _times_utc(dict(row))
    if not meta.get("pinned_at"):
        meta.pop("pinned_at", None)
    if meta.get("topic_id") is None:
        meta.pop("topic_id", None)
    return meta


def get_session_owner(session_id: str, db_path: Path = DB_PATH) -> tuple[bool, int | None]:
    """``(exists, caller_person_id)`` for one session."""
    if not db_path.exists():
        return False, None
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT caller_person_id FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
    if row is None:
        return False, None
    owner = row["caller_person_id"]
    return True, (int(owner) if owner is not None else None)


# How long a turn can run past something it did before it saves its
# message (own_messages_since's after_turn_in).
_TURN_MINUTES = 15


def own_messages_since(
    person_id: int,
    since: str,
    *,
    limit: int = 30,
    max_chars: int = 300,
    db_path: Path = DB_PATH,
    after_turn_in: str | None = None,
) -> list[dict[str, str]]:
    """What ``person_id`` wrote in chat after ``since`` (ISO 8601), oldest
    first: the newest ``limit`` of their own messages, each as one line of at
    most ``max_chars``. Only their words, never a reply or what someone else
    wrote in a chat they share; a message from before senders were recorded
    counts when the conversation is theirs. Never a line a host origin's page
    sent (``sender_surface``): a script there may have written it.

    ``after_turn_in``: the conversation whose turn ``since`` fell in. A turn
    saves its message, then any it folded in, then its reply, when it ends,
    after anything it did. So that conversation's messages before its first
    reply within a few minutes after ``since`` are what that turn answered,
    not later words, and are left out. With no such reply nothing is."""
    if not db_path.exists():
        return []
    with _get_conn(db_path) as conn:
        turn_reply = -1
        if after_turn_in:
            try:
                turn_end = (datetime.fromisoformat(since) + timedelta(minutes=_TURN_MINUTES)).isoformat()
            except ValueError:
                turn_end = since
            reply = conn.execute(
                "SELECT id FROM chat_messages WHERE session_id = ? AND role = 'assistant' AND note IS NULL "
                "AND created_at > ? AND created_at <= ? ORDER BY created_at, id LIMIT 1",
                (after_turn_in, since, turn_end),
            ).fetchone()
            turn_reply = int(reply["id"]) if reply else -1
        rows = conn.execute(
            "SELECT m.created_at, m.content FROM chat_messages m "
            "JOIN sessions s ON s.session_id = m.session_id "
            # Nor any line of a conversation a host's page wrote in: a host
            # line taken back and sent again (Try again) is saved as theirs.
            "WHERE m.role = 'user' AND m.created_at > ? AND m.sender_surface IS NULL "
            "AND s.host_wrote = 0 AND NOT (m.session_id = ? AND m.id < ?) "
            "AND (m.sender_person_id = ? "
            "OR (m.sender_person_id IS NULL AND s.caller_person_id = ?)) "
            "ORDER BY m.created_at DESC, m.id DESC LIMIT ?",
            (since, after_turn_in or "", turn_reply, person_id, person_id, limit),
        ).fetchall()
    out: list[dict[str, str]] = []
    for row in reversed(rows):
        text = " ".join(str(row["content"] or "").split())
        if len(text) > max_chars:
            text = text[: max_chars - 1].rstrip() + "…"
        if text:
            out.append({"at": str(row["created_at"]), "text": text})
    return out


def own_conversation_since(
    person_id: int,
    since: str,
    *,
    limit: int = 24,
    max_chars: int = 280,
    db_path: Path = DB_PATH,
) -> list[dict[str, str]]:
    """``person_id``'s own conversations with the Executive after ``since``
    (ISO 8601), oldest first: the newest ``limit`` messages, theirs and the
    Executive's replies, as ``{"at", "role", "text"}`` with ``text`` one line
    of at most ``max_chars``. Only conversations they own, so nobody else's
    words or a reply written to someone else ever reach it, and never one a
    host origin's page wrote in (``host_wrote``): its replies answer that
    page's words. The end-of-day digest reads it: what moved today is mostly
    said in chat."""
    if not db_path.exists():
        return []
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT m.created_at, m.role, m.content FROM chat_messages m "
            "JOIN sessions s ON s.session_id = m.session_id "
            "WHERE s.caller_person_id = ? AND m.created_at > ? AND s.host_wrote = 0 "
            "AND m.role IN ('user', 'assistant') "
            "AND (m.role = 'assistant' OR m.sender_person_id IS NULL "
            "OR m.sender_person_id = ?) "
            "ORDER BY m.created_at DESC, m.id DESC LIMIT ?",
            (person_id, since, person_id, limit),
        ).fetchall()
    out: list[dict[str, str]] = []
    for row in reversed(rows):
        text = " ".join(str(row["content"] or "").split())
        if len(text) > max_chars:
            text = text[: max_chars - 1].rstrip() + "…"
        if text:
            out.append({"at": str(row["created_at"]), "role": str(row["role"]), "text": text})
    return out


def mark_mail_private(
    session_id: str,
    owner_person_id: int | None = None,
    db_path: Path = DB_PATH,
    *,
    history_len: int | None = None,
) -> int | None:
    """Make ``session_id`` its owner's alone from now on: a turn in it read or
    drafted in the speaker's own mailbox (Act as me), and its replies quote
    other people's mail. The principal no longer reads it either
    (``api.routes.chat._session_access``). Never undone. Returns the
    conversation's owner as stored.

    A channel adapter writes its session row only after the turn, so a
    missing row is created here, owned by ``owner_person_id`` (the speaker);
    the adapter's ``create_session`` then leaves it as it is. A row without an
    owner gets this one. A row owned by someone else is left exactly as it
    is, unmarked: the caller sees its owner returned and reads nothing.

    ``history_len`` is how many history messages the conversation held before
    this turn (``mail_read_at``); None stores unknown, which carries the
    lockdown for good."""
    now = datetime.now(UTC).isoformat()
    with _get_conn(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT caller_person_id FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        stored = row["caller_person_id"] if row is not None else None
        if stored is not None and stored != owner_person_id:
            return int(stored)
        conn.execute(
            "INSERT INTO sessions (session_id, title, created_at, updated_at, caller_person_id, mail_private, mail_read_at) "
            "VALUES (?, ?, ?, ?, ?, 1, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET mail_private = 1, mail_read_at = excluded.mail_read_at, "
            "caller_person_id = COALESCE(caller_person_id, excluded.caller_person_id)",
            (session_id, session_id, now, now, owner_person_id, history_len),
        )
    return owner_person_id


def mail_read_at(session_id: str, db_path: Path = DB_PATH) -> int | None:
    """How many history messages ``session_id`` held before the last turn
    that read its owner's mail (``mark_mail_private``), or None when unknown
    or never read."""
    if not db_path.exists():
        return None
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT mail_read_at FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
    if row is None or row["mail_read_at"] is None:
        return None
    return int(row["mail_read_at"])


def session_mail_private(session_id: str, db_path: Path = DB_PATH) -> bool:
    """Whether ``session_id`` is its owner's alone (``mark_mail_private``)."""
    if not db_path.exists():
        return False
    import sqlite3

    try:
        with _get_conn(db_path) as conn:
            row = conn.execute(
                "SELECT mail_private FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
    except sqlite3.OperationalError as exc:
        # A DB from before the column (or before the table) never marked one.
        if "no such column" in str(exc) or "no such table" in str(exc):
            return False
        raise
    return bool(row is not None and row["mail_private"])


def last_turn_span(
    session_id: str, last_message_id: int, db_path: Path = DB_PATH
) -> tuple[str | None, str | None]:
    """When the turn ending in reply ``last_message_id`` began and ended
    (ISO): the time of the reply before it (None for the chat's first turn)
    and of that reply (None when it isn't there). What that turn did is what
    happened between them.

    A reply is an assistant row right after a person's message. A message
    the chat got while a turn ran (how a booked text went) is an assistant
    row too, and lands before that turn's own rows, which are saved at its
    end: it is passed over, so it never moves the start past what the turn
    booked."""
    if not db_path.exists():
        return None, None
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT role, created_at FROM chat_messages WHERE session_id = ? AND id < ? AND note IS NULL "
            "ORDER BY id DESC LIMIT 500",
            (session_id, last_message_id),
        ).fetchall()
        end = conn.execute(
            "SELECT created_at FROM chat_messages WHERE session_id = ? AND id = ?", (session_id, last_message_id),
        ).fetchone()
    # The turn's own messages come first (newest first); then the latest
    # assistant row that has a person's message just before it.
    start: str | None = None
    for newer, older in zip(rows, rows[1:], strict=False):
        if newer["role"] == "assistant" and older["role"] == "user" and newer["created_at"]:
            start = str(newer["created_at"])
            break
    return start, (str(end["created_at"]) if end is not None and end["created_at"] else None)


def rewind_last_turn(
    session_id: str, last_message_id: int, db_path: Path = DB_PATH
) -> list[str] | None:
    """Remove the conversation's last turn: its last reply and the person's
    messages it answered (everything after the reply before it). Returns
    those messages' words, oldest first, for the turn that replaces it.

    ``last_message_id`` must be the id of the conversation's last row and that
    row a reply, so a stale page (another tab already moved the chat on)
    removes nothing. None when it isn't."""
    if not db_path.exists():
        return None
    with _get_conn(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        last = conn.execute(
            # A side chat's line (``note``) never ends a turn: it stays.
            "SELECT id, role FROM chat_messages WHERE session_id = ? AND note IS NULL ORDER BY id DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if last is None or last["id"] != last_message_id or last["role"] != "assistant":
            return None
        before = conn.execute(
            "SELECT MAX(id) AS id FROM chat_messages "
            "WHERE session_id = ? AND role = 'assistant' AND note IS NULL AND id < ?",
            (session_id, last_message_id),
        ).fetchone()
        since = int(before["id"]) if before is not None and before["id"] is not None else 0
        asked = conn.execute(
            "SELECT content FROM chat_messages "
            "WHERE session_id = ? AND role = 'user' AND id > ? AND id < ? ORDER BY id",
            (session_id, since, last_message_id),
        ).fetchall()
        conn.execute(
            "DELETE FROM chat_messages WHERE session_id = ? AND note IS NULL AND id > ? AND id <= ?",
            (session_id, since, last_message_id),
        )
    return [str(row["content"]) for row in asked]


# Sharing: a chat's owner adds named teammates to it. They read it and write
# in it with the owner, each turn answered as whoever sent it; only the owner
# renames, pins, shares or deletes it. An Act as me conversation is never
# shared (``session_mail_private``; the routes refuse it).


def shared_with(session_id: str, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    """Who ``session_id`` is shared with: ``person_id`` and ``shared_at``,
    oldest share first."""
    if not db_path.exists():
        return []
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT person_id, created_at FROM session_shares WHERE session_id = ? "
            "ORDER BY created_at, person_id",
            (session_id,),
        ).fetchall()
    return [{"person_id": int(r["person_id"]), "shared_at": r["created_at"]} for r in rows]


def is_shared_with(session_id: str, person_id: int, db_path: Path = DB_PATH) -> bool:
    if not db_path.exists():
        return False
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM session_shares WHERE session_id = ? AND person_id = ?",
            (session_id, person_id),
        ).fetchone()
    return row is not None


def set_shares(
    session_id: str,
    person_ids: list[int],
    shared_by_person_id: int | None,
    db_path: Path = DB_PATH,
) -> tuple[list[int], list[int]]:
    """Share ``session_id`` with exactly ``person_ids``. Returns the ids added
    and the ids removed; someone already on the list keeps their share time."""
    now = datetime.now(UTC).isoformat()
    wanted = set(person_ids)
    with _get_conn(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        have = {
            int(r["person_id"])
            for r in conn.execute(
                "SELECT person_id FROM session_shares WHERE session_id = ?", (session_id,)
            )
        }
        added = sorted(wanted - have)
        removed = sorted(have - wanted)
        for pid in removed:
            conn.execute(
                "DELETE FROM session_shares WHERE session_id = ? AND person_id = ?",
                (session_id, pid),
            )
        for pid in added:
            conn.execute(
                "INSERT INTO session_shares (session_id, person_id, shared_by_person_id, created_at) "
                "VALUES (?, ?, ?, ?)",
                (session_id, pid, shared_by_person_id, now),
            )
    return added, removed


def leave_share(session_id: str, person_id: int, db_path: Path = DB_PATH) -> bool:
    """Take ``person_id`` out of a chat shared with them. False when it wasn't."""
    if not db_path.exists():
        return False
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM session_shares WHERE session_id = ? AND person_id = ?",
            (session_id, person_id),
        )
        return cur.rowcount > 0


def last_turn_sender(session_id: str, db_path: Path = DB_PATH) -> int | None:
    """Who wrote the conversation's newest message from a person, or None."""
    if not db_path.exists():
        return None
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT sender_person_id FROM chat_messages WHERE session_id = ? AND role = 'user' "
            "ORDER BY id DESC LIMIT 1",
            (session_id,),
        ).fetchone()
    if row is None or row["sender_person_id"] is None:
        return None
    return int(row["sender_person_id"])


def list_shared_with_person(person_id: int, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    """The chats shared with ``person_id``, newest activity first, each with
    its owner (``owner_person_id``) and when it was shared (``shared_at``).
    An Act as me conversation is left out even if it was shared before it
    read mail."""
    if not db_path.exists():
        return []
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT s.session_id, s.title, s.created_at, s.updated_at,
                   s.caller_person_id AS owner_person_id, sh.created_at AS shared_at,
                   (SELECT COUNT(*) FROM chat_messages m
                     WHERE m.session_id = s.session_id) AS message_count
            FROM session_shares sh
            JOIN sessions s ON s.session_id = sh.session_id
            WHERE sh.person_id = ? AND s.mail_private = 0
            ORDER BY s.updated_at DESC
            """,
            (person_id,),
        ).fetchall()
    return [_times_utc(dict(r)) for r in rows]


def export_rows(session_id: str, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    """Every message of ``session_id`` with who wrote it, for an export:
    ``role``, ``content``, ``created_at``, ``sender_person_id``, ``stopped``
    and the reply's ``sources`` (decoded, or None), ``sender_surface``
    ("host" for a line a host origin's page sent), and ``note`` (a side
    chat's line)."""
    if not db_path.exists():
        return []
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT role, content, created_at, sender_person_id, stopped, sources, sender_surface, note "
            "FROM chat_messages WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        sources = None
        if row["sources"]:
            try:
                sources = json.loads(row["sources"])
            except (ValueError, TypeError):
                sources = None
        out.append({
            "role": row["role"],
            "content": row["content"],
            "created_at": row["created_at"],
            "sender_person_id": row["sender_person_id"],
            "sender_surface": row["sender_surface"],
            "stopped": bool(row["stopped"]),
            "sources": sources if isinstance(sources, dict) else None,
            # A side chat's line (memory.side_chats): its owner's alone.
            "note": bool(row["note"]),
        })
    return out
