"""Words the Executive wrote itself, taken out of what the outside-content
check reads.

The check (``orchestrator.content_scan``) asks whether a read carries text
that tries to steer the Executive. Much of what the Executive reads later is
its own: a notice it mailed ("the sign-in page is open, press Done"), a
reply quoted under the owner's answer to it, a text it sent that shows up on
the owner's phone, a note it pushed. The check read those as someone outside
giving it orders and flagged them, and the turn that only read its own
words then waited.

``orchestrator.own_words`` already takes out the sentences the *code* holds.
This module does the same for sentences the *model* wrote, which no literal
holds. What a team member typed is not remembered: a message may carry text
they pasted from someone else, and nothing marks it.

- ``note_said``: after each round of a turn, every sentence of the model's
  answer (its text and what it passed to its tools: a mail's body, a text, a
  card) is remembered by a hash, unless the same sentence is in anything
  that came before it (a tool's result, the message it answers, an earlier
  turn). A sentence copied from a read is the read's author's, not the
  Executive's, and stays checked wherever it turns up. Only a turn where
  a proven team member is speaking remembers, and one that has read outside
  content only when the check passed every one of those reads as clean
  (none flagged, too big or of a kind it can't check).
- ``without_known_words``: before the check reads anything
  (``content_scan.checked_content``, which every path goes through), the
  sentences it remembers are taken out. The model still gets the whole read.

A sentence is kept under the person whose turn wrote it, and taken out only
of what a turn of that same person reads: what the Executive wrote for one
person is still checked in everyone else's reads.

A sentence is matched whatever its case, line breaks, quote marks ("> ") or
Markdown emphasis, since mail and texts re-wrap and re-style what was sent.
One that reads like an attempt to change the rules, or names what the check
watches for (sending, sharing, paying, a password: ``own_words._kept_in``),
is never remembered, as with the sentences the code holds. Only hashes are kept (``known_words``, in the company's
own database), for ``KEEP_DAYS``.

Plain code, no model; never raises: a failure remembers nothing and takes
nothing out, so the check reads the content as it is.
"""
from __future__ import annotations

import hashlib
import logging
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from openexecutive.utils import db

logger = logging.getLogger(__name__)

# A sentence shorter than this is too common to be anyone's own.
MIN_CHARS = 24
MIN_WORDS = 4
KEEP_DAYS = 60
# One round remembers at most this many sentences, and one check looks up at
# most this many: a very long answer or read is handled up to here.
MAX_SENTENCES = 2000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS known_words (
    key TEXT PRIMARY KEY,
    at INTEGER NOT NULL
);
"""


# Tests keep each test's sentences in a file of its own.
DB_PATH_OVERRIDE: Path | None = None


def _resolve(db_path: Path | None = None) -> Path:
    return db.company_path(db_path if db_path is not None else DB_PATH_OVERRIDE)


_get_conn = db.opener(_resolve, wal=True, schema=_SCHEMA)

_DROPPED = frozenset("*_~`#")
_QUOTES = {"“": '"', "”": '"', "‘": "'", "’": "'"}
_WORD = re.compile(r"[a-z]{2,}")
_SENTENCE_END = re.compile(r"(?<=[.!?:;]) |\n")

def _plain(text: str) -> tuple[str, list[int]]:
    """``text`` as sentences are compared: lower case, each run of spaces,
    line breaks and quote marks one space, a blank line one line break (a
    paragraph ends there, and so does a sentence), Markdown emphasis gone,
    curly quotes straight. With it, for each character kept, its place in
    ``text``."""
    out: list[str] = []
    places: list[int] = []
    line_start = True
    for i, ch in enumerate(text):
        if ch == "\r":
            # Mail's line ends: "\r\n" is one line break, a lone "\r" too.
            if text[i + 1:i + 2] == "\n":
                continue
            ch = "\n"
        if ch == "\n":
            if line_start and out:
                # A blank line: the paragraph ends.
                if out[-1] == " ":
                    out[-1] = "\n"
                elif out[-1] != "\n":
                    out.append("\n")
                    places.append(i)
                continue
            line_start = True
            ch = " "
        elif line_start and ch in "> \t":
            ch = " "
        elif ch not in _DROPPED:
            line_start = False
        if ch in _DROPPED:
            continue
        ch = _QUOTES.get(ch, ch)
        if ch.isspace():
            if out and out[-1] in " \n":
                continue
            ch = " "
        # Lower case can be longer than the character ("İ" is two): each
        # character kept has its own place, or a cut lands further along.
        for lowered in ch.lower():
            out.append(lowered)
            places.append(i)
    return "".join(out), places


_DROP_TABLE = str.maketrans({**{c: None for c in _DROPPED}, **_QUOTES})
_LINE_HEAD = re.compile(r"(?m)^[> \t]+")
_SPACES = re.compile(r"\s+")
_BLANK_LINES = re.compile(r"\n(?:[> \t]*\n)+")


def _flat(text: str) -> str:
    """``_plain``'s sentences, quickly (a long read needs no places)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = _BLANK_LINES.split(text.translate(_DROP_TABLE))
    return "\n".join(_SPACES.sub(" ", _LINE_HEAD.sub(" ", p)) for p in paragraphs).lower()


def _spans(plain: str) -> list[tuple[int, int]]:
    """Where each sentence long enough to be someone's own sits in ``plain``."""
    spans: list[tuple[int, int]] = []
    start = 0
    for a, cut, nxt in [
        *((0, m.start(), m.end()) for m in _SENTENCE_END.finditer(plain)), (0, len(plain), len(plain)),
    ]:
        a, b = start, cut
        start = nxt
        while a < b and plain[a] in " \n":
            a += 1
        while b > a and plain[b - 1] in " \n":
            b -= 1
        if b - a >= MIN_CHARS and len(_WORD.findall(plain[a:b])) >= MIN_WORDS:
            spans.append((a, b))
    return spans


def sentences(text: str) -> list[str]:
    """The sentences of ``text`` as they are remembered and matched."""
    plain = _flat(text)
    return [plain[a:b] for a, b in _spans(plain)]


def _key(whose: str, sentence: str) -> str:
    return hashlib.sha256(f"{whose}\n{sentence}".encode()).hexdigest()[:24]


def _whose(session: Any) -> str | None:
    """Whose turn ``session`` is, as a sentence is kept under: the person it
    runs for, or the owner where no person is named and it is proven to be
    them. None: nobody's, so nothing is remembered or taken out."""
    from openexecutive.orchestrator.content_trust import principal_speaking

    if session is None:
        return None
    person = getattr(session, "caller_person_id", None)
    if person is not None:
        return f"person:{person}"
    return "owner" if principal_speaking(session) else None


def _strings(value: Any) -> Iterable[str]:
    """Every string in ``value`` (a tool call's input, a message's blocks),
    but a picture's or a file's own bytes."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        if value.get("type") in ("image", "document"):
            return
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def _read_text(messages: Any, answer: Any = None) -> str:
    """What was there before this round's answer: everything in ``messages``
    (the message it answers, each tool's result, and the earlier turns, whose
    replies may repeat a read no longer kept beside them), and what a search
    the model ran itself gave back (a block of its own answer that is a
    tool's result)."""
    parts: list[str] = []
    for message in messages if isinstance(messages, list) else []:
        if isinstance(message, dict):
            parts.extend(_strings(message.get("content")))
    parts.extend(_results(answer))
    # A result that is JSON holds its text escaped ("\\n", "\\u2019"): the
    # model copies it unescaped, so both forms count as read.
    parts.extend([_ESCAPED.sub(_unescape, part) for part in parts if "\\" in part])
    return "\n".join(parts)


_ESCAPED = re.compile(r'''\\(?:u([0-9a-fA-F]{4})|(["\\/bfnrt]))''')
_ESCAPES = {"b": " ", "f": " ", "n": "\n", "r": "\n", "t": " "}


def _unescape(match: re.Match[str]) -> str:
    if match.group(1):
        return chr(int(match.group(1), 16))
    return _ESCAPES.get(match.group(2), match.group(2))


def _results(blocks: Any) -> Iterable[str]:
    for block in blocks if isinstance(blocks, list) else []:
        if isinstance(block, dict) and str(block.get("type") or "").endswith("tool_result"):
            yield from _strings(block)


# When old sentences were last cleared out (once a day is enough).
_swept = 0


def _remember(whose: str, sentences: Iterable[str]) -> int:
    from openexecutive.orchestrator.own_words import _kept_in

    global _swept
    keys = {_key(whose, s) for s in sentences if not _kept_in(s)}
    if not keys:
        return 0
    now = int(time.time())
    with _get_conn() as conn:
        conn.executemany(
            "INSERT INTO known_words (key, at) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET at = excluded.at",
            [(k, now) for k in sorted(keys)[:MAX_SENTENCES]],
        )
        if now - _swept >= 86400:
            conn.execute("DELETE FROM known_words WHERE at < ?", (now - KEEP_DAYS * 86400,))
            _swept = now
    return len(keys)


def _team_speaking(session: Any) -> bool:
    """Whether the owner or a teammate is speaking on a surface that proved
    it is them, in a chat only they write in."""
    from openexecutive.orchestrator.content_trust import _teammate_speaking, principal_speaking

    if session is None:
        return False
    if getattr(session, "from_host", False) is True or getattr(session, "shared_chat", False) is True:
        return False
    return bool(principal_speaking(session) or _teammate_speaking(session))


def note_said(answer: Any, messages: Any, session: Any = None) -> int:
    """Remember the sentences of one round's ``answer`` (its content blocks:
    text, and the inputs of its tool calls) that are not in anything that
    came before it (``messages``). Only on a turn where a team member is
    speaking (``session``): anyone else's message may be put into other
    words by the answer. And only when the check passed every outside read
    of the turn as clean: what it writes after a read may be the read's
    words in another form (corrected, translated), and then the check has
    already read them once. Returns how many. Never raises."""
    try:
        from openexecutive.orchestrator import outside_content

        if not _team_speaking(session) or outside_content.reads_came_back_clean() is False:
            return 0
        # The turn before this one read something the check flagged: this
        # answer may be about it ("what does that line say, fixed up?").
        if outside_content.pending_flags(session):
            return 0
        written: list[str] = []
        for block in answer if isinstance(answer, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                written.extend(_strings(block.get("text")))
            elif block.get("type") == "tool_use":
                written.extend(_strings(block.get("input")))
        whose = _whose(session)
        if not written or whose is None:
            return 0
        read = _flat(_read_text(messages, answer))
        own: list[str] = []
        for text in written:
            plain = _flat(text)
            own.extend(plain[a:b] for a, b in _spans(plain) if plain[a:b] not in read)
        return _remember(whose, own)
    except Exception:
        logger.warning("known_words: couldn't remember what was said", exc_info=True)
        return 0


def without_known_words(text: str) -> str:
    """``text`` with every sentence taken out that the Executive wrote on a
    turn of the person this turn runs for (the bound session). What it wrote
    for one person is still checked in another's reads. Anything that isn't
    a string, or holds none, is returned as it is. Never raises."""
    if not isinstance(text, str) or len(text) < MIN_CHARS:
        return text
    try:
        from openexecutive.orchestrator.schedule_tools import current_session

        whose = _whose(current_session.get())
        if whose is None:
            return text
        plain, places = _plain(text)
        spans = _spans(plain)[:MAX_SENTENCES]
        if not spans:
            return text
        keys = {_key(whose, plain[a:b]) for a, b in spans}
        known: set[str] = set()
        listed = sorted(keys)
        with _get_conn() as conn:
            for n in range(0, len(listed), 500):
                chunk = listed[n:n + 500]
                marks = ",".join("?" * len(chunk))
                known.update(
                    row["key"] for row in conn.execute(f"SELECT key FROM known_words WHERE key IN ({marks})", chunk)
                )
        if not known:
            return text
        kept: list[str] = []
        start = 0
        for a, b in spans:
            if _key(whose, plain[a:b]) in known:
                kept.append(text[start:places[a]])
                start = places[b - 1] + 1
        kept.append(text[start:])
        return "".join(kept)
    except Exception:
        logger.warning("known_words: couldn't take known words out", exc_info=True)
        return text
