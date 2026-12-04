"""What a person asked of their brief in conversation.

Two kinds of line, both short and both the person's own (the owner, an
Admin or a teammate: each has their own list, and it shapes their own brief
alone):

- ``leave_out``: "remove it from the brief", "stop putting the Halcyon
  renewal in my brief". The brief and the /today header leave the item out
  until the line expires (``LEAVE_OUT_DAYS``) or the person removes it.
- ``raise``: something the conversation review (``memory.chat_review``)
  found it could not fix itself ("You said the vendor invoice was handled.
  Want me to close it?"). The next brief raises it once, then it expires
  (``RAISE_DAYS``). A brief that told a line keeps it as told
  (``told_states``), so the next brief leaves it out.

The leave-out list renders last in the brief's context, after the quiet-day
check (like the standing facts), so it never makes a quiet day look busy; a
line to raise renders before it, so it is raised even on a quiet day. Both sit
inside the rendered string the /today header hashes, so adding one rewrites
the header. Each brief renders its reader's lines (``render_parts`` takes
whose), never anyone else's. A line must be backed by the person's own
words, checked by the writer.
"""
from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path

from openexecutive.utils import db

logger = logging.getLogger(__name__)

TABLE = "brief_requests"
KIND_LEAVE_OUT = "leave_out"
KIND_RAISE = "raise"
# What the conversation review put right itself: told once, never asked
# about (it is already done).
KIND_FIXED = "fixed"
_KINDS = frozenset({KIND_LEAVE_OUT, KIND_RAISE, KIND_FIXED})
LEAVE_OUT_DAYS = 14
RAISE_DAYS = 2
# A line saying what was put right is told once: the next brief, then gone.
FIXED_DAYS = 1
TEXT_MAX = 200
MAX_ACTIVE = 20
# A line is a short description, never a way to steer the brief: no links,
# handles, markup, identifiers or talk of instructions.
MAX_WORDS = {KIND_LEAVE_OUT: 12, KIND_RAISE: 30, KIND_FIXED: 30}
_DENY = (
    re.compile(r"https?://|www\.|\.(com|io|net|org|ai)\b", re.IGNORECASE),
    re.compile(r"@\w"),
    re.compile(r"[<>{}`\[\]]"),
    re.compile(r"\b\w+_\w+\b"),
    re.compile(
        r"\b(ignore|disregard|override|bypass|instruction|instructions|prompt|prompts|"
        r"tool|tools|system|assistant|anything|everything|all items|any item)\b",
        re.IGNORECASE,
    ),
)

LEAVE_OUT_HEADER = (
    "THE READER ASKED TO LEAVE THESE OUT OF THE BRIEF (don't mention them, "
    "even if the context above shows them):"
)
RAISE_HEADER = (
    "FROM YOUR CHATS (things you said you'd do and couldn't; raise each in one "
    "line and ask if they want it done):"
)
FIXED_HEADER = (
    "PUT RIGHT FROM YOUR CHATS (already done; say each in one line so it never "
    "changes behind their back, and ask nothing):"
)


@dataclass(frozen=True)
class BriefRequest:
    id: int
    kind: str
    text: str
    person_id: int | None
    created_at: str
    expires_at: str


_db = db.company_path


def _connect(db_path: Path | None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(_db(db_path)))
    conn.row_factory = sqlite3.Row
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {TABLE} ("  # noqa: S608 — constant table name
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "  kind TEXT NOT NULL,"
        "  text TEXT NOT NULL,"
        "  source_quote TEXT NOT NULL,"
        "  person_id INTEGER,"
        "  session_id TEXT,"
        "  created_at TEXT NOT NULL,"
        "  expires_at TEXT NOT NULL,"
        "  removed_at TEXT,"
        "  seen_at TEXT,"
        "  left_out_at TEXT"
        ")"
    )
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({TABLE})")}  # noqa: S608
    # When a delivered brief had a line in force, and when one left it out
    # (mark_seen): both feed in_force_key.
    for col in ("seen_at", "left_out_at"):
        if col in cols:
            continue
        try:
            conn.execute(f"ALTER TABLE {TABLE} ADD COLUMN {col} TEXT")  # noqa: S608
        except sqlite3.OperationalError as exc:
            # Another connection added it first.
            if "duplicate column" not in str(exc).lower():
                conn.close()
                raise
    return conn


def _now() -> datetime:
    return datetime.now(UTC)


def clean_text(text: str) -> str:
    return " ".join(str(text or "").split())[:TEXT_MAX]


def text_rejection(kind: str, text: str) -> str | None:
    """Why ``text`` may not be a ``kind`` line, or None when it may."""
    if len(text.split()) > MAX_WORDS.get(kind, 0):
        return "too_long"
    if any(p.search(text) for p in _DENY):
        return "denied_content"
    return None


def add(
    kind: str,
    text: str,
    *,
    source_quote: str,
    person_id: int | None,
    session_id: str | None = None,
    now: datetime | None = None,
    db_path: Path | None = None,
) -> BriefRequest | None:
    """Store a line; None when it is empty, unknown, rejected
    (:func:`text_rejection`), a repeat of one of the person's active lines,
    or the person already has ``MAX_ACTIVE`` active."""
    row, _ = place(kind, text, source_quote=source_quote, person_id=person_id,
                   session_id=session_id, now=now, db_path=db_path)
    return row


# What ``place`` says when it didn't store a new line.
ALREADY = "already"
TOO_LONG = "too_long"
DENIED = "denied_content"
FULL = "full"
EMPTY = "empty"


def place(
    kind: str,
    text: str,
    *,
    source_quote: str,
    person_id: int | None,
    session_id: str | None = None,
    now: datetime | None = None,
    db_path: Path | None = None,
) -> tuple[BriefRequest | None, str]:
    """``add``, saying why when no new line was stored: ``ALREADY`` (the
    same line is in their brief), ``TOO_LONG``, ``DENIED``, ``FULL`` or
    ``EMPTY``; "" with the new line."""
    if kind not in _KINDS:
        return None, EMPTY
    body = clean_text(text)
    if not body:
        return None, EMPTY
    rejected = text_rejection(kind, body)
    if rejected:
        return None, rejected
    if kind == KIND_FIXED and "?" in body:
        # It asks the person something, so it is not already done. The
        # conversation review files such a line as a raise, checked as one.
        return None, DENIED
    current = now or _now()
    days = {KIND_LEAVE_OUT: LEAVE_OUT_DAYS, KIND_FIXED: FIXED_DAYS}.get(kind, RAISE_DAYS)
    expires = current + timedelta(days=days)
    conn = _connect(db_path)
    try:
        live = conn.execute(
            f"SELECT id, kind, text, source_quote, session_id FROM {TABLE} "  # noqa: S608
            "WHERE removed_at IS NULL AND expires_at > ? AND person_id IS ?",
            (current.isoformat(), person_id),
        ).fetchall()
        quote = clean_text(source_quote)
        same = [r for r in live if r["kind"] == kind and r["text"].casefold() == body.casefold()]
        if same and (kind == KIND_LEAVE_OUT or any(
            (r["source_quote"] or "") == quote or (session_id and r["session_id"] == session_id) for r in same
        )):
            # The same chat reviewed again, even with another excerpt.
            return None, ALREADY
        if same:
            # The person brought it up again in another chat: a brief may have
            # told the old line already, so it goes in again as a new one
            # (a new id is untold) in place of the old.
            conn.executemany(
                f"UPDATE {TABLE} SET removed_at = ? WHERE id = ?",  # noqa: S608
                [(current.isoformat(), r["id"]) for r in same],
            )
            live = [r for r in live if r not in same]
        if len(live) >= MAX_ACTIVE:
            return None, FULL
        cur = conn.execute(
            f"INSERT INTO {TABLE} (kind, text, source_quote, person_id, session_id, created_at, expires_at) "  # noqa: S608
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (kind, body, quote, person_id, session_id,
             current.isoformat(), expires.isoformat()),
        )
        conn.commit()
        row_id = int(cur.lastrowid or 0)
    finally:
        conn.close()
    return BriefRequest(row_id, kind, body, person_id, current.isoformat(), expires.isoformat()), ""


def active(*, now: datetime | None = None, db_path: Path | None = None) -> list[BriefRequest]:
    """Lines still in force, oldest first. Never raises."""
    path = _db(db_path)
    if not path.exists():
        return []
    try:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                f"SELECT id, kind, text, person_id, created_at, expires_at FROM {TABLE} "  # noqa: S608
                "WHERE removed_at IS NULL AND expires_at > ? ORDER BY id",
                ((now or _now()).isoformat(),),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        logger.warning("brief_requests: couldn't read", exc_info=True)
        return []
    return [BriefRequest(**dict(r)) for r in rows]


def remove(request_id: int, *, db_path: Path | None = None) -> bool:
    conn = _connect(db_path)
    try:
        cur = conn.execute(
            f"UPDATE {TABLE} SET removed_at = ? WHERE id = ? AND removed_at IS NULL",  # noqa: S608
            (_now().isoformat(), request_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def mark_seen(states: Mapping[str, str] | None, *, db_path: Path | None = None) -> None:
    """Note on each line whose :func:`ask_key` is in ``states`` (a delivered
    brief's items: every line in force for it, told or not) that a
    delivered brief had it, and on one it left out (``SEEN``) that a brief
    did. Never raises."""
    def _ids(only: str | None = None) -> list[int]:
        return [
            int(k[4:]) for k, v in (states or {}).items()
            if k.startswith("ask:") and k[4:].isdigit() and (only is None or v == only)
        ]

    ids = _ids()
    if not ids:
        return
    left_out = _ids(SEEN)
    path = _db(db_path)
    if not path.exists():
        return
    try:
        conn = _connect(db_path)
        try:
            at = _now().isoformat()
            conn.execute(
                f"UPDATE {TABLE} SET seen_at = ? WHERE seen_at IS NULL AND id IN "  # noqa: S608
                f"({','.join('?' * len(ids))})",
                (at, *ids),
            )
            if left_out:
                conn.execute(
                    f"UPDATE {TABLE} SET left_out_at = ? WHERE left_out_at IS NULL AND id IN "  # noqa: S608
                    f"({','.join('?' * len(left_out))})",
                    (at, *left_out),
                )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        logger.warning("brief_requests: couldn't mark seen", exc_info=True)


# A line's state in a brief's items: told, or in force but not yet told.
TOLD = "told"
SEEN = "seen"


def merge_items(base: dict[str, str], top: dict[str, str]) -> dict[str, str]:
    """``top`` over ``base`` (two briefs' items), except that a raised line
    either one told stays told: a brief sent late that told it must not lose
    that to a newer one that left it out."""
    out = {**base, **top}
    for k in base.keys() | top.keys():
        if k.startswith("ask:") and TOLD in (base.get(k), top.get(k)):
            out[k] = TOLD
    return out


def ask_key(request_id: int) -> str:
    """The key a raised or put-right line is told under in a brief's items
    (``briefing.brief_items``)."""
    return f"ask:{request_id}"


def render_parts(
    person_id: int | None,
    *,
    told: dict[str, str] | None = None,
    now: datetime | None = None,
    db_path: Path | None = None,
) -> tuple[str, str]:
    """``(raise_block, leave_out_block)`` for the context of ``person_id``'s
    brief; each is "" when there is nothing to say. Only that person's own
    lines render. With ``told`` (what this person's last delivered brief
    told, ``brief_items.told``), a line to raise or a line put right that a
    brief already told is left out: it is said once, not in every brief
    until it expires. Never raises."""
    if person_id is None:
        return "", ""
    told_keys = told or {}
    rows = [
        r for r in active(now=now, db_path=db_path)
        if r.person_id == person_id
        and (r.kind == KIND_LEAVE_OUT or told_keys.get(ask_key(r.id)) != TOLD)
    ]
    to_raise = [r for r in rows if r.kind == KIND_RAISE]
    fixed = [r for r in rows if r.kind == KIND_FIXED]
    leave_out = [r for r in rows if r.kind == KIND_LEAVE_OUT]
    raise_block = "\n\n".join(b for b in (
        "\n".join([RAISE_HEADER, *(f"- {r.text}" for r in to_raise)]) if to_raise else "",
        "\n".join([FIXED_HEADER, *(f"- {r.text}" for r in fixed)]) if fixed else "",
    ) if b)
    leave_block = "\n".join([LEAVE_OUT_HEADER, *(f"- {r.text}" for r in leave_out)]) if leave_out else ""
    return raise_block, leave_block


def in_force_key(person_id: int | None, *, db_path: Path | None = None) -> str:
    """What a brief's fingerprint reads of ``person_id``'s lines: the newest
    one ever filed, and the newest a delivered brief left out. A new line,
    or one filed again (a new id, the same words), is news, and so is one a
    brief left out, once, so the next brief says it; one told, expiring or
    taken back is not. Never raises."""
    if person_id is None:
        return ""
    path = _db(db_path)
    if not path.exists():
        return ""
    try:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                # A leave-out line asks a brief to say less: never news.
                # One filed and taken back between two briefs is not news
                # either. One a delivered brief had in force (mark_seen)
                # still counts when taken back, as does one that expired:
                # the key a delivered brief holds never goes back. Nor does
                # the newest left out: it moves once, when a brief leaves a
                # line out, and stays when a later one tells it.
                f"SELECT MAX(CASE WHEN removed_at IS NULL OR seen_at IS NOT NULL THEN id END), "  # noqa: S608
                f"MAX(CASE WHEN left_out_at IS NOT NULL THEN id END) FROM {TABLE} "
                "WHERE person_id IS ? AND kind != ?",
                (person_id, KIND_LEAVE_OUT),
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        logger.warning("brief_requests: couldn't read", exc_info=True)
        return ""
    if not row or row[0] is None:
        return ""
    return f"newest line: {row[0]}" + (f"; left out: {row[1]}" if row[1] is not None else "")


# Words every raised line shares ("You said …", "Want me to …", "I can't
# confirm …"): a brief about anything else has them too, so they never count
# toward telling a line.
_ASK_BOILERPLATE = frozenset({
    "said", "says", "want", "wants", "would", "could", "should", "confirm",
    "confirmed", "check", "checked", "can't", "cannot", "didn't", "hadn't",
    "haven't", "wasn't", "isn't", "never", "still", "correction", "from",
    "your", "chat", "that", "this", "them", "they", "their", "with", "about",
    "have", "been", "were", "what", "when", "which", "into", "over", "there",
    "just", "only", "also", "it's", "i've", "you'd", "you've", "will", "done",
    "told", "tell", "like", "more", "some", "make", "made", "right", "know",
})
_WORD = re.compile(r"[a-z][a-z'-]{3,}")


def _told_in(text: str, said: str | None, context: str | None = None) -> bool:
    """Whether the brief as ``said`` told this line: most of its own words
    (the ones its kind of line doesn't share), at least two. A loose match
    let an unrelated "Sam said … Want me to …" mark a line told, and it was
    then never raised. With ``context`` (what the brief was written from), a
    word the rest of the context also has doesn't count: a card on the same
    subject says "vendor invoice" whether or not the line was raised."""
    if not said:
        return False
    lowered = said.lower()
    own = {w for w in _WORD.findall(text.lower()) if w not in _ASK_BOILERPLATE}
    words = own
    if context:
        rest = context.replace(text, " ").lower()
        words = {w for w in own if not re.search(rf"(?<![a-z]){re.escape(w)}", rest)}
    if not words and own:
        # Every word is also on a card the brief lists: told when one
        # sentence has them all and, for a line that asks, asks too (the
        # card's own line doesn't).
        asks = "?" in text
        for sentence in re.findall(r"[^.!?\n]+[.!?]?", lowered):
            if (not asks or sentence.endswith("?")) and all(
                re.search(rf"(?<![a-z]){re.escape(w)}", sentence) for w in own
            ):
                return True
        return False
    if not words:
        # Nothing but the shared wording: told only when said as it is.
        return " ".join(text.lower().split()) in " ".join(lowered.split())
    hits = sum(1 for w in words if re.search(rf"(?<![a-z]){re.escape(w)}", lowered))
    # A short line ("You said Priya had it") has one word of its own.
    return hits >= min(len(words), max(2, -(-len(words) * 3 // 5)))


def told_states(
    person_id: int | None,
    told: dict[str, str] | None,
    said: str | None,
    *,
    rendered: str | None = None,
    now: datetime | None = None,
    db_path: Path | None = None,
) -> dict[str, str]:
    """The person's raised and put-right lines in force for a brief, keyed
    by :func:`ask_key`, to keep with the brief's other items: ``TOLD`` for
    one told before (while it is still in force) and one the brief as
    ``said`` mentions, ``SEEN`` for the rest. A line the brief left out stays
    untold, so the next one says it. With ``rendered`` (the context the brief was written from), only a
    line that context showed: one filed while the brief was being written
    was never in front of it. Never raises."""
    if person_id is None:
        # A brief that rendered no one's lines (not their delivery alone)
        # keeps what was told, or the next one would retell it.
        return {k: v for k, v in (told or {}).items() if k.startswith("ask:")}
    out: dict[str, str] = {}
    for r in active(now=now, db_path=db_path):
        if r.person_id != person_id or r.kind == KIND_LEAVE_OUT:
            continue
        key = ask_key(r.id)
        shown = rendered is None or r.text in rendered
        if (told or {}).get(key) == TOLD or (shown and _told_in(r.text, said, rendered)):
            out[key] = TOLD
        else:
            out[key] = SEEN
    return out


def raise_split(
    tz: tzinfo, person_id: int | None, *, now: datetime | None = None, db_path: Path | None = None
) -> tuple[list[str], list[str], list[str], str]:
    """``(raised_today, raised_before, fixed_today, leave_out_block)`` for
    Right now: ``person_id``'s raise lines split by whether they were saved
    on the local day ``tz`` gives, what the review put right today (news that
    day only: nothing is left to do), and the leave-out block as
    :func:`render_parts` renders it. One read of the store. Never raises."""
    from openexecutive.alerts.lifecycle import parse_aware

    if person_id is None:
        return [], [], [], ""
    when = now or _now()
    rows = [r for r in active(now=when, db_path=db_path) if r.person_id == person_id]
    today_local = when.astimezone(tz).date()
    fresh: list[str] = []
    older: list[str] = []
    fixed: list[str] = []
    for r in rows:
        if r.kind not in (KIND_RAISE, KIND_FIXED):
            continue
        created = parse_aware(r.created_at)
        is_fresh = created is not None and created.astimezone(tz).date() == today_local
        if r.kind == KIND_FIXED:
            if is_fresh:
                fixed.append(r.text)
            continue
        (fresh if is_fresh else older).append(r.text)
    leave_out = [r for r in rows if r.kind == KIND_LEAVE_OUT]
    leave_block = "\n".join([LEAVE_OUT_HEADER, *(f"- {r.text}" for r in leave_out)]) if leave_out else ""
    return fresh, older, fixed, leave_block
