"""Topics that group one person's chats on their Chats page.

A chat's topic is chosen by the model when the chat is named
(``utils.chat_topics``), and the owner can move a chat, rename, pin, merge or
ungroup a topic. What the owner does sticks: a chat they filed
(``topic_source = 'owner'``) is never retagged, and a topic they touched
(``kept``) is never merged away by the tidy.

Related topics share an ``area`` (one property, deal or client), which the
Chats page shows as one heading over them. The model sets it; an area the
owner renamed or ungrouped (``area_kept``) is left as they made it.

A focus area is a topic its owner made one (``focus``): a project or matter
they keep coming back to. It stays on their Chats page with no chat in it,
and it holds what the Executive should keep in mind there: the owner's own
notes, company documents and people they added. Every chat under it reads
that in the user turn (``focus_context``), never a cached block. It is the
owner's, as their topics are: nobody else sees or reads it.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openexecutive.memory.episodic import DB_PATH, _get_conn

# Longest topic name kept; the model is asked for two to four words.
MAX_TOPIC_CHARS = 40
# Topics shown to the model when it picks one: the ones used most recently.
PROMPT_TOPICS = 60
# Longest notes a focus area keeps.
MAX_NOTES_CHARS = 4000


# A reply that means "no topic", however the model words it: "none",
# "(none)", "Write none" (the prompt's own words echoed back), "No topic".
_NO_TOPIC = re.compile(
    r"^(?:(?:write|topic|area|answer)\s*:?\s*)?[(\[<]?\s*"
    r"(?:none|no topic|no area|n/a|-|other)"
    r"\s*[)\]>]?$",
    re.IGNORECASE,
)


def is_no_topic(name: str) -> bool:
    """True when ``name`` is the model saying no topic fits, not a topic."""
    return bool(_NO_TOPIC.match(name.strip()))


def clean_topic_name(raw: str | None) -> str | None:
    """One line, no quotes or end punctuation, capped. None when nothing is
    left, or the model said no topic fits."""
    if not raw:
        return None
    name = re.sub(r"\s+", " ", raw).strip().strip("\"'").rstrip(".!?,:;").strip()
    name = "".join(c for c in name if c.isprintable())[:MAX_TOPIC_CHARS].strip()
    if not name or is_no_topic(name):
        return None
    return name


def drop_no_topic_topics(conn: Any) -> int:
    """Remove topics the model saved from a "no topic" reply (such as
    "Write none"). Their chats go under no topic, as the model meant, and
    aren't asked about again; an area saved the same way is cleared. A topic
    or area the owner named or kept is left alone, whatever its name.
    Returns how many topics went. Runs at startup."""
    rows = conn.execute("SELECT id, name FROM chat_topics WHERE kept = 0").fetchall()
    ids = [int(r[0]) for r in rows if is_no_topic(str(r[1]))]
    for topic_id in ids:
        conn.execute(
            "UPDATE sessions SET topic_id = NULL, topic_source = 'auto' "
            "WHERE topic_id = ? AND COALESCE(topic_source, '') != 'owner'",
            (topic_id,),
        )
        owned = conn.execute("SELECT 1 FROM sessions WHERE topic_id = ? LIMIT 1", (topic_id,)).fetchone()
        if owned is None:
            conn.execute("DELETE FROM chat_topics WHERE id = ?", (topic_id,))
    areas = conn.execute(
        "SELECT DISTINCT area FROM chat_topics "
        "WHERE area IS NOT NULL AND area != '' AND area_kept = 0"
    ).fetchall()
    for (area,) in areas:
        if is_no_topic(str(area)):
            conn.execute("UPDATE chat_topics SET area = '' WHERE area = ? AND area_kept = 0", (area,))
    return len(ids)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def topic_names(owner: int, db_path: Path = DB_PATH) -> list[str]:
    """The owner's topic names for the prompt: their focus areas first, then
    the most recently used."""
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT t.name FROM chat_topics t
            LEFT JOIN sessions s ON s.topic_id = t.id
            WHERE t.owner_person_id = ?
            GROUP BY t.id
            ORDER BY t.focus DESC, MAX(COALESCE(s.updated_at, t.created_at)) DESC
            LIMIT ?
            """,
            (owner, PROMPT_TOPICS),
        ).fetchall()
    return [str(r["name"]) for r in rows]


def _topic_id(conn: Any, owner: int, name: str, kept: bool) -> tuple[int, bool]:
    # OR IGNORE: the backfill and a new chat's naming may make the same
    # topic at once; the second just finds the first's.
    made = conn.execute(
        "INSERT OR IGNORE INTO chat_topics (owner_person_id, name, kept, created_at) "
        "VALUES (?, ?, ?, ?)",
        (owner, name, 1 if kept else 0, _now()),
    ).rowcount > 0
    row = conn.execute(
        "SELECT id FROM chat_topics WHERE owner_person_id = ? AND name = ?",
        (owner, name),
    ).fetchone()
    if kept and not made:
        conn.execute("UPDATE chat_topics SET kept = 1 WHERE id = ?", (row["id"],))
    return int(row["id"]), made


def set_auto_topic(
    session_id: str,
    owner: int,
    name: str | None,
    db_path: Path = DB_PATH,
    *,
    only_untagged: bool = False,
) -> tuple[int | None, bool]:
    """File a chat under the model's topic (made if new; None = none fits).
    A chat the owner filed is left as it is, and with ``only_untagged`` so is
    any chat already filed. Returns the topic id and whether
    the topic was just made; (None, False) when nothing changed or none fits.
    One transaction, so a list running meanwhile never drops the new topic
    as empty."""
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT topic_source FROM sessions WHERE session_id = ? AND caller_person_id = ?",
            (session_id, owner),
        ).fetchone()
        if row is None or row["topic_source"] == "owner":
            return None, False
        # The backfill fills only chats still waiting: a new chat's own naming
        # may have filed it while the batch call ran.
        if only_untagged and row["topic_source"] is not None:
            return None, False
        topic_id, made = _topic_id(conn, owner, name, False) if name else (None, False)
        conn.execute(
            "UPDATE sessions SET topic_id = ?, topic_source = 'auto' WHERE session_id = ?",
            (topic_id, session_id),
        )
        return topic_id, made


def file_session(
    session_id: str,
    owner: int,
    *,
    topic_id: int | None = None,
    name: str | None = None,
    db_path: Path = DB_PATH,
) -> bool:
    """The owner puts their chat under one of their topics (by id, or by a
    name, made if new) or under none. Kept so. False when the topic id isn't
    theirs."""
    with _get_conn(db_path) as conn:
        if name:
            topic_id, _ = _topic_id(conn, owner, name, True)
        elif topic_id is not None:
            if conn.execute(
                "SELECT 1 FROM chat_topics WHERE id = ? AND owner_person_id = ?",
                (topic_id, owner),
            ).fetchone() is None:
                return False
            conn.execute("UPDATE chat_topics SET kept = 1 WHERE id = ?", (topic_id,))
        conn.execute(
            "UPDATE sessions SET topic_id = ?, topic_source = 'owner' WHERE session_id = ?",
            (topic_id, session_id),
        )
        return True


def topic_id_by_name(owner: int, name: str, db_path: Path = DB_PATH) -> int | None:
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT id FROM chat_topics WHERE owner_person_id = ? AND name = ?",
            (owner, name),
        ).fetchone()
    return int(row["id"]) if row is not None else None


def owned_topic(owner: int, topic_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT id, name, kept, pinned_at, focus FROM chat_topics WHERE id = ? AND owner_person_id = ?",
            (topic_id, owner),
        ).fetchone()
    return dict(row) if row is not None else None


def list_topics(owner: int, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    """The owner's topics that hold a chat, and their focus areas (which
    stay with none): pinned first, then by their newest chat. Topics left
    empty (their chats deleted or moved) go, unless they are focus areas."""
    with _get_conn(db_path) as conn:
        conn.execute(
            "DELETE FROM chat_topics WHERE owner_person_id = ? AND focus = 0 AND id NOT IN "
            "(SELECT topic_id FROM sessions WHERE topic_id IS NOT NULL)",
            (owner,),
        )
        for table in ("chat_topic_files", "chat_topic_people"):
            conn.execute(f"DELETE FROM {table} WHERE topic_id NOT IN (SELECT id FROM chat_topics)")
        rows = conn.execute(
            """
            SELECT t.id, t.name, t.kept, t.pinned_at, t.area, t.focus,
                   COUNT(s.session_id) AS chat_count,
                   COALESCE(MAX(s.updated_at), t.created_at) AS updated_at
            FROM chat_topics t
            LEFT JOIN sessions s ON s.topic_id = t.id AND s.caller_person_id = t.owner_person_id
            WHERE t.owner_person_id = ?
            GROUP BY t.id
            HAVING t.focus = 1 OR COUNT(s.session_id) > 0
            ORDER BY t.pinned_at IS NULL, t.pinned_at DESC, updated_at DESC
            """,
            (owner,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item: dict[str, Any] = {
            "id": int(r["id"]),
            "name": str(r["name"]),
            "kept": bool(r["kept"]),
            "chat_count": int(r["chat_count"]),
        }
        if r["focus"]:
            item["focus"] = True
        if r["pinned_at"]:
            item["pinned_at"] = r["pinned_at"]
        if r["area"]:
            item["area"] = str(r["area"])
        if r["updated_at"]:
            item["updated_at"] = str(r["updated_at"])
        out.append(item)
    return out


def rename_topic(owner: int, topic_id: int, name: str, db_path: Path = DB_PATH) -> int | None:
    """Rename the owner's topic. A name another of their topics has merges
    this one into it. Returns the topic the chats are under now, None when
    there is no such topic."""
    if owned_topic(owner, topic_id, db_path) is None:
        return None
    with _get_conn(db_path) as conn:
        other = conn.execute(
            "SELECT id FROM chat_topics WHERE owner_person_id = ? AND name = ? AND id != ?",
            (owner, name, topic_id),
        ).fetchone()
    if other is not None:
        merge_topics(owner, topic_id, int(other["id"]), db_path)
        with _get_conn(db_path) as conn:
            conn.execute("UPDATE chat_topics SET kept = 1 WHERE id = ?", (other["id"],))
        return int(other["id"])
    with _get_conn(db_path) as conn:
        conn.execute(
            "UPDATE chat_topics SET name = ?, kept = 1 WHERE id = ?", (name, topic_id)
        )
    return topic_id


def keep_topic(owner: int, topic_id: int, db_path: Path = DB_PATH) -> None:
    with _get_conn(db_path) as conn:
        conn.execute(
            "UPDATE chat_topics SET kept = 1 WHERE id = ? AND owner_person_id = ?",
            (topic_id, owner),
        )


def pin_topic(owner: int, topic_id: int, pinned: bool, db_path: Path = DB_PATH) -> bool:
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            "UPDATE chat_topics SET pinned_at = CASE WHEN ? THEN COALESCE(pinned_at, ?) END, "
            "kept = CASE WHEN ? THEN 1 ELSE kept END "
            "WHERE id = ? AND owner_person_id = ?",
            (1 if pinned else 0, _now(), 1 if pinned else 0, topic_id, owner),
        )
        return cur.rowcount > 0


def merge_topics(owner: int, source_id: int, into_id: int, db_path: Path = DB_PATH) -> bool:
    """Move every chat under ``source_id`` to ``into_id`` and drop the
    source. Both must be the owner's. A chat keeps who filed it."""
    if source_id == into_id:
        return owned_topic(owner, into_id, db_path) is not None
    if owned_topic(owner, source_id, db_path) is None or owned_topic(owner, into_id, db_path) is None:
        return False
    with _get_conn(db_path) as conn:
        conn.execute("UPDATE sessions SET topic_id = ? WHERE topic_id = ?", (into_id, source_id))
        _merge_focus(conn, source_id, into_id)
        conn.execute("DELETE FROM chat_topics WHERE id = ?", (source_id,))
    return True


def _merge_focus(conn: Any, source_id: int, into_id: int) -> None:
    """The topic merged into keeps both sets of notes, files and people, and
    a focus area merged into another topic keeps being one."""
    src = conn.execute("SELECT focus, notes FROM chat_topics WHERE id = ?", (source_id,)).fetchone()
    if src is not None:
        into = conn.execute("SELECT notes FROM chat_topics WHERE id = ?", (into_id,)).fetchone()
        notes = "\n\n".join(n for n in (str(into["notes"] or "").strip(), str(src["notes"] or "").strip()) if n)
        # Whole, not cut to MAX_NOTES_CHARS: the source row goes, so a cut
        # would lose its notes for good. The owner trims them on the page.
        conn.execute("UPDATE chat_topics SET notes = ? WHERE id = ?", (notes, into_id))
        if src["focus"]:
            conn.execute("UPDATE chat_topics SET focus = 1, kept = 1 WHERE id = ?", (into_id,))
    for table, column in (("chat_topic_files", "filename"), ("chat_topic_people", "person_id")):
        conn.execute(
            f"INSERT OR IGNORE INTO {table} (topic_id, {column}, added_at) "
            f"SELECT ?, {column}, added_at FROM {table} WHERE topic_id = ?",
            (into_id, source_id),
        )
        conn.execute(f"DELETE FROM {table} WHERE topic_id = ?", (source_id,))


def ungroup_topic(owner: int, topic_id: int, db_path: Path = DB_PATH) -> bool:
    """Drop the owner's topic; its chats go under no topic and stay there."""
    if owned_topic(owner, topic_id, db_path) is None:
        return False
    with _get_conn(db_path) as conn:
        conn.execute(
            "UPDATE sessions SET topic_id = NULL, topic_source = 'owner' WHERE topic_id = ?",
            (topic_id,),
        )
        conn.execute("DELETE FROM chat_topic_files WHERE topic_id = ?", (topic_id,))
        conn.execute("DELETE FROM chat_topic_people WHERE topic_id = ?", (topic_id,))
        conn.execute("DELETE FROM chat_topics WHERE id = ?", (topic_id,))
    return True


def private_to_owner(session_id: str, owner: int, db_path: Path = DB_PATH) -> bool:
    """Whether only the owner has written in this chat and it is shared with
    no one, so a prompt may carry the owner's topic names and its title may
    show them: anyone else could steer the call into echoing them. A line a
    host origin's page sent is someone else's."""
    with _get_conn(db_path) as conn:
        if conn.execute(
            "SELECT 1 FROM session_shares WHERE session_id = ? LIMIT 1", (session_id,)
        ).fetchone() is not None:
            return False
        other = conn.execute(
            "SELECT 1 FROM chat_messages WHERE session_id = ? AND role = 'user' "
            "AND ((sender_person_id IS NOT NULL AND sender_person_id != ?) "
            "OR sender_surface IS NOT NULL) LIMIT 1",
            (session_id, owner),
        ).fetchone() or conn.execute(
            # A host line taken back and sent again is saved as the owner's.
            "SELECT 1 FROM sessions WHERE session_id = ? AND host_wrote = 1", (session_id,)
        ).fetchone()
    return other is None


def has_untagged(owner: int, db_path: Path = DB_PATH) -> bool:
    """Whether any of the owner's chats with a message waits for a topic."""
    with _get_conn(db_path) as conn:
        row = conn.execute(
            """
            SELECT 1 FROM sessions s
            WHERE s.caller_person_id = ? AND s.topic_source IS NULL
              AND EXISTS (SELECT 1 FROM chat_messages m WHERE m.session_id = s.session_id)
            LIMIT 1
            """,
            (owner,),
        ).fetchone()
    return row is not None


def untagged_sessions(owner: int, db_path: Path = DB_PATH) -> list[dict[str, str]]:
    """The owner's chats no one has looked at for a topic yet, newest first,
    leaving out ones with no message (a chat-app /new not used yet)."""
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT s.session_id, s.title FROM sessions s
            WHERE s.caller_person_id = ? AND s.topic_source IS NULL
              AND EXISTS (SELECT 1 FROM chat_messages m WHERE m.session_id = s.session_id)
            ORDER BY s.updated_at DESC
            """,
            (owner,),
        ).fetchall()
    return [{"session_id": str(r["session_id"]), "title": str(r["title"])} for r in rows]


def topics_with_areas(owner: int, db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    """The owner's topics that hold a chat, with their area ('' = none,
    None = not looked at) and whether the owner set it, most recently used
    first, for the area prompts."""
    with _get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT t.id, t.name, t.area, t.area_kept FROM chat_topics t
            JOIN sessions s ON s.topic_id = t.id
            WHERE t.owner_person_id = ?
            GROUP BY t.id
            ORDER BY MAX(s.updated_at) DESC
            LIMIT ?
            """,
            (owner, PROMPT_TOPICS),
        ).fetchall()
    return [
        {"id": int(r["id"]), "name": str(r["name"]), "area": r["area"], "area_kept": bool(r["area_kept"])}
        for r in rows
    ]


def needs_areas(owner: int, db_path: Path = DB_PATH) -> bool:
    """Whether any topic holding a chat waits for its area to be looked at,
    once the owner has enough topics (three) for areas to mean anything."""
    topics = topics_with_areas(owner, db_path)
    return len(topics) >= 3 and any(t["area"] is None for t in topics)


def set_area(owner: int, topic_ids: list[int], area: str | None, db_path: Path = DB_PATH) -> int:
    """Put the owner's topics under ``area`` ('' when None: looked at, none).
    Topics whose area the owner set are left alone. Returns how many moved."""
    if not topic_ids:
        return 0
    marks = ",".join("?" for _ in topic_ids)
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            f"UPDATE chat_topics SET area = ? WHERE owner_person_id = ? AND area_kept = 0 AND id IN ({marks})",
            (area or "", owner, *topic_ids),
        )
        return int(cur.rowcount)


def rename_area(owner: int, area: str, name: str, db_path: Path = DB_PATH) -> int:
    """Rename one of the owner's areas (an existing one's name joins the
    two). Kept so. Returns how many topics it holds."""
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            "UPDATE chat_topics SET area = ?, area_kept = 1 WHERE owner_person_id = ? AND area = ?",
            (name, owner, area),
        )
        return int(cur.rowcount)


def ungroup_area(owner: int, area: str, db_path: Path = DB_PATH) -> int:
    """Drop one of the owner's areas: its topics stand on their own, and the
    model doesn't put them back under one. Returns how many it held."""
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            "UPDATE chat_topics SET area = '', area_kept = 1 WHERE owner_person_id = ? AND area = ?",
            (owner, area),
        )
        return int(cur.rowcount)


# -- Focus areas -------------------------------------------------------------


def make_focus_area(owner: int, name: str, notes: str = "", db_path: Path = DB_PATH) -> int:
    """Make the owner a focus area called ``name``: their topic of that name
    becomes one (its chats with it), or a new one is made. Returns its id.
    New notes go after any the topic already has, never in their place."""
    with _get_conn(db_path) as conn:
        topic_id, _ = _topic_id(conn, owner, name, True)
        conn.execute("UPDATE chat_topics SET focus = 1 WHERE id = ?", (topic_id,))
        if notes.strip():
            row = conn.execute("SELECT notes FROM chat_topics WHERE id = ?", (topic_id,)).fetchone()
            had = str(row["notes"] or "").strip() if row is not None else ""
            joined = "\n\n".join(n for n in (had, notes.strip()[:MAX_NOTES_CHARS]) if n)
            conn.execute("UPDATE chat_topics SET notes = ? WHERE id = ?", (joined, topic_id))
        return topic_id


def set_focus(owner: int, topic_id: int, focus: bool, db_path: Path = DB_PATH) -> bool:
    """Make one of the owner's topics a focus area, or a plain topic again.
    A plain topic keeps its notes, files and people while it holds a chat
    (making it a focus area again brings them back) but no chat reads them;
    one with no chat goes, with them, the next time topics are listed. False
    when the topic isn't theirs."""
    with _get_conn(db_path) as conn:
        cur = conn.execute(
            "UPDATE chat_topics SET focus = ?, kept = 1 WHERE id = ? AND owner_person_id = ?",
            (1 if focus else 0, topic_id, owner),
        )
        return cur.rowcount > 0


def set_notes(owner: int, topic_id: int, notes: str, db_path: Path = DB_PATH) -> bool:
    """Replace the notes. Longer than MAX_NOTES_CHARS is kept only when they
    already were (after a merge), so the owner can trim them over a few saves."""
    with _get_conn(db_path) as conn:
        row = conn.execute("SELECT notes FROM chat_topics WHERE id = ?", (topic_id,)).fetchone()
        limit = max(MAX_NOTES_CHARS, len(str(row["notes"] or ""))) if row is not None else MAX_NOTES_CHARS
        cur = conn.execute(
            "UPDATE chat_topics SET notes = ? WHERE id = ? AND owner_person_id = ?",
            (notes.strip()[:limit], topic_id, owner),
        )
        return cur.rowcount > 0


def _set_items(
    owner: int, topic_id: int, table: str, column: str, values: list[Any], db_path: Path
) -> bool:
    if owned_topic(owner, topic_id, db_path) is None:
        return False
    with _get_conn(db_path) as conn:
        keep = ",".join("?" for _ in values)
        if values:
            conn.execute(f"DELETE FROM {table} WHERE topic_id = ? AND {column} NOT IN ({keep})", (topic_id, *values))
        else:
            conn.execute(f"DELETE FROM {table} WHERE topic_id = ?", (topic_id,))
        for value in values:
            conn.execute(
                f"INSERT OR IGNORE INTO {table} (topic_id, {column}, added_at) VALUES (?, ?, ?)",
                (topic_id, value, _now()),
            )
    return True


def set_files(owner: int, topic_id: int, filenames: list[str], db_path: Path = DB_PATH) -> bool:
    """The company documents on one of the owner's focus areas, by name, in
    place of the ones it had. False when the topic isn't theirs."""
    return _set_items(owner, topic_id, "chat_topic_files", "filename", list(dict.fromkeys(filenames)), db_path)


def set_people(owner: int, topic_id: int, person_ids: list[int], db_path: Path = DB_PATH) -> bool:
    """The people on one of the owner's focus areas, in place of the ones it
    had. False when the topic isn't theirs."""
    return _set_items(owner, topic_id, "chat_topic_people", "person_id", list(dict.fromkeys(person_ids)), db_path)


def focus_area(owner: int, topic_id: int, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    """One of the owner's topics with its notes, files (names) and people
    (ids), oldest added first; None when it isn't theirs."""
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT id, name, focus, notes, pinned_at, created_at FROM chat_topics "
            "WHERE id = ? AND owner_person_id = ?",
            (topic_id, owner),
        ).fetchone()
        if row is None:
            return None
        files = [
            str(r["filename"])
            for r in conn.execute(
                "SELECT filename FROM chat_topic_files WHERE topic_id = ? ORDER BY added_at, filename",
                (topic_id,),
            )
        ]
        people = [
            int(r["person_id"])
            for r in conn.execute(
                "SELECT person_id FROM chat_topic_people WHERE topic_id = ? ORDER BY added_at, person_id",
                (topic_id,),
            )
        ]
        count = conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE topic_id = ? AND caller_person_id = ?",
            (topic_id, owner),
        ).fetchone()[0]
    return {
        "id": int(row["id"]),
        "name": str(row["name"]),
        "focus": bool(row["focus"]),
        "notes": str(row["notes"] or ""),
        "files": files,
        "people": people,
        "chat_count": int(count),
        "created_at": str(row["created_at"]),
    }


def session_focus_area(session_id: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    """The focus area a chat is under, with its owner (the chat's owner), or
    None when it is under none or under a plain topic."""
    with _get_conn(db_path) as conn:
        row = conn.execute(
            "SELECT s.caller_person_id, s.topic_id FROM sessions s "
            "JOIN chat_topics t ON t.id = s.topic_id "
            "WHERE s.session_id = ? AND t.focus = 1 AND t.owner_person_id = s.caller_person_id",
            (session_id,),
        ).fetchone()
    if row is None:
        return None
    owner = int(row["caller_person_id"])
    area = focus_area(owner, int(row["topic_id"]), db_path)
    if area is None:
        return None
    return {**area, "owner": owner}


def person_for(owner: int, person_id: int) -> Any:
    """A person on the owner's focus area, as the owner may see them: the
    team for anyone, contacts only for the principal, whose they are. None
    for anyone else, or no such person. Fields kept for the principal (who
    someone is to them, a person's private details) are left off for anyone
    else, as on People."""
    from openexecutive.people.models import as_seen_by
    from openexecutive.people.registry import get_person, get_principal

    principal = get_principal()
    is_principal = principal is not None and principal.id == owner
    person = get_person(person_id, include_contacts=is_principal)
    if person is None:
        return None
    return as_seen_by([person], viewer_id=owner, viewer_is_principal=is_principal)[0]


def _quoted(text: str) -> str:
    # No tag in the owner's words closes the block, whatever its case.
    return text.replace("<", "&lt;")


def _one_line(text: str) -> str:
    # A name, role or file name is one line: one that came from outside (an
    # email's display name) can't start a line of its own in the block.
    return _quoted(re.sub(r"\s+", " ", text).strip())


def focus_context(session_id: str, person_id: int | None, db_path: Path = DB_PATH) -> str:
    """The ``<focus_area>`` body a turn in this chat reads: the focus area's
    name, the owner's notes, its documents and its people; "" when the chat
    is in none of ``person_id``'s focus areas, or someone else has written
    in it or it is shared. The caller decides whether this conversation is
    the person's own (``orchestrator.executive._focus_area_block``)."""
    if person_id is None:
        return ""
    area = session_focus_area(session_id, db_path)
    if area is None or area["owner"] != person_id or not private_to_owner(session_id, person_id, db_path):
        return ""
    lines = [
        f"This chat is in the person's focus area \"{_one_line(area['name'])}\": "
        "a project or matter they set up so you keep its context in mind. "
        "Use what follows in every answer here, as their own standing notes."
    ]
    if area["notes"]:
        lines += ["", "Their notes:", _quoted(area["notes"])]
    if area["files"]:
        lines += ["", "Documents they added (read one with read_document, filename=<name>):"]
        lines += [f"- {_one_line(name)}" for name in area["files"]]
    if area["people"]:
        people = []
        for pid in area["people"]:
            person = person_for(area["owner"], pid)
            if person is None:
                continue
            bits = [person.full_name]
            for extra in (person.role, person.company, person.relationship):
                if extra:
                    bits.append(extra)
            if person.email:
                bits.append(person.email)
            people.append("- " + _one_line(", ".join(bits)))
        if people:
            lines += ["", "People involved:", *people]
    return "\n".join(lines)
