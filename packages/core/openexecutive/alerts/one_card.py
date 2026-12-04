"""One card per topic: the one check every card goes through.

``alerts.store.insert_alert`` calls :func:`place` for every card it writes.
The cards that take part are the ones a turn makes for someone to read: a
held step's Approve card, a card a turn raised (``create_alert``, through
the alerts pipeline), and a message passed on to one person. Cards a
feature writes with buttons of their own (a meeting's, a sign-in
hand-over, a phishing warning, a document) keep to themselves, and so does
a card whose approval carries out its own text (needs 'ok'). The check
notes what the card is about, then joins it with an open card on the same
topic:

* the same reader (who the card is for, and whether it is private), and
* one of: written on the same turn; about the same mail thread with the
  same person, unless the model said it is another matter (passed-on
  messages: the same chat, :func:`chat_conversation`, which only other
  passed-on messages share); or the model said it is the same matter
  (``create_alert``'s ``joins_card``).

How two cards on one topic become one:

* An Approve card wins: a card that only tells or asks joins it, its text
  added last ("Then: ..."), so one approval answers the whole topic. What
  approving does is still only the held step.
* Two Approve cards stay two (each is its own yes), except a newer mail send
  to the same people on the same thread, which replaces the one waiting:
  the older decision closes and its card goes.
* Two other cards: the newer joins the older. A newer one that asks
  something is the matter as it stands now: its title, plan and question
  lead, the older text above its own ("Then: ...").
* The card that stays takes the graver severity of the two, and a card that
  joined is never sent on its own (``dispatcher.dispatch_all``).

The same person on a different matter (another turn, another thread, or the
model said so) keeps a card of its own. A reply ("Re: ...") from the same
person to a subject they wrote before is the same thread, even where the
mailbox filed it as a new one (:func:`note_mail`).

What the check reads about the turn comes from the turn itself (the audit
turn id, the session's sender or speaker, the mail thread). Never raises: a
second card is the worst case.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import sqlite3
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_OPEN = ("unread", "read")


def _open(alias: str = "a", *, shown: bool = False) -> str:
    """SQL for an open card: unread or read. ``shown``: and not put away
    (``archived_at``), so its reader still sees it. Only a card they see is
    one to join; one put away is still replaced, so its step never waits on."""
    col = f"{alias}." if alias else ""
    statuses = ",".join(f"'{s}'" for s in _OPEN)
    hidden = f" AND {col}archived_at IS NULL" if shown else ""
    return f"{col}status IN ({statuses}){hidden}"
# Where a held step's Approve card comes from (``decision_ledger``).
_APPROVE_SOURCE = "decision_scheduling"
_THEN = "\n\nThen: "

_CREATE = """
CREATE TABLE IF NOT EXISTS card_topics (
    alert_id INTEGER PRIMARY KEY,
    reader TEXT NOT NULL,
    person TEXT NOT NULL DEFAULT '',
    turn TEXT NOT NULL DEFAULT '',
    thread TEXT NOT NULL DEFAULT '',
    step TEXT NOT NULL DEFAULT '',
    decision_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_card_topics_reader ON card_topics(reader, created_at);
CREATE TABLE IF NOT EXISTS mail_conversations (
    thread_id TEXT PRIMARY KEY,
    sender TEXT NOT NULL,
    subject TEXT NOT NULL,
    conversation TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mail_conversations_sender ON mail_conversations(sender, subject);
"""

# What the code writing a card knows that the turn doesn't: the thread a held
# mail send is on, the step it holds, and the card the model said it joins.
_given: ContextVar[dict[str, Any] | None] = ContextVar("one_card_given", default=None)


@contextlib.contextmanager
def about(
    *, thread: str = "", step: str = "", joins: int | None = None, raised: bool = False,
    own_words: bool = False, label: str = "", person: str = "",
) -> Iterator[None]:
    """Cards written inside the block take part in the check: a held step's
    Approve card (about ``thread``, holding ``step``), or a card a turn
    raised (``raised``; ``joins`` is the open card the model said it is the
    same matter as, 0 when it said it is another one). An ``own_words`` card
    (a teammate's message) joins only by its conversation, never by turn, so
    its words never mix with a card the Executive wrote on the same turn.
    ``label`` is the "Raised by <name>." its text opens with, said once when
    it joins a card that opens with the same. ``person`` is who the card is
    about when no turn says so (an email watch's card for one mail thread:
    ``mail_person``)."""
    token = _given.set({
        "thread": thread, "step": step, "joins": joins, "raised": raised, "own_words": own_words,
        "label": label, "person": person,
    })
    try:
        yield
    finally:
        _given.reset(token)


@dataclass(frozen=True)
class _Card:
    id: int
    source: str
    status: str
    headline: str
    body: str
    needs: str
    reader: str
    decision_id: int | None
    step: str
    thread: str
    person: str
    turn: str
    created_at: str
    # The workflow run that passed it on (:func:`in_run`), "" otherwise.
    run: str = ""

    @property
    def approve(self) -> bool:
        return self.decision_id is not None


# --------------------------------------------------------------------------- #
# What the turn says the card is about
# --------------------------------------------------------------------------- #


def _session() -> Any:
    try:
        from openexecutive.orchestrator.schedule_tools import current_session

        return current_session.get()
    except Exception:  # noqa: BLE001 - no turn
        return None


def person_key(session: Any = None) -> str:
    """Who the turn is with: the mail's real sender, the person speaking, the
    department at work, or the teammate an unattended run is for. Empty when
    the turn is no one's (a scheduled job)."""
    session = session if session is not None else _session()
    if session is None:
        return ""
    sender = str(getattr(session, "email_from", "") or "").strip().lower()
    if getattr(session, "origin_channel", "") == "email" and sender:
        return mail_person(sender)
    speaker = getattr(session, "caller_person_id", None)
    if isinstance(speaker, int) and not isinstance(speaker, bool):
        return f"person:{speaker}"
    try:
        from openexecutive.tenancy import department_work

        slug = department_work.active()
    except Exception:  # noqa: BLE001 - departments at work are optional
        slug = None
    if slug:
        return f"department:{slug}"
    runner = getattr(session, "run_for_person_id", None)
    if isinstance(runner, int) and not isinstance(runner, bool):
        return f"person:{runner}"
    return ""


def mail_person(sender: str) -> str:
    """Who a turn on mail from ``sender`` is with (``person_key``)."""
    sender = str(sender or "").strip().lower()
    return f"mail:{sender}" if sender else ""


def mail_thread(thread_id: str) -> str:
    """The topic of one mail thread."""
    thread_id = str(thread_id or "").strip()
    return f"mail:{thread_id}" if thread_id else ""


def _subject_key(subject: str) -> str:
    return " ".join(_RE_PREFIX.sub("", str(subject or "")).split()).lower()


# A reply, not a forward: a forward carries someone else's mail.
_REPLY = re.compile(r"^\s*(re|aw)\s*:", re.IGNORECASE)
# How long a mail thread is remembered for joining a follow-up to it.
_CONVERSATION_DAYS = 90


def _earlier(conn: sqlite3.Connection, thread_id: str, sender: str, subject: str) -> str:
    """The conversation a new thread ``thread_id`` from ``sender`` would join:
    their latest one on this subject, when ``subject`` is a reply."""
    key = _subject_key(subject)
    if not key or not _REPLY.match(str(subject or "")):
        return ""
    if conn.execute("SELECT 1 FROM mail_conversations WHERE thread_id = ?", (thread_id,)).fetchone():
        return ""
    row = conn.execute(
        "SELECT conversation FROM mail_conversations WHERE sender = ? AND subject = ? "
        "ORDER BY created_at DESC LIMIT 1",
        (sender, key),
    ).fetchone()
    return str(row["conversation"]) if row is not None else ""


def continues(thread_id: str, sender: str, subject: str, *, db_path: Path | None = None) -> bool:
    """Whether mail on the new thread ``thread_id`` would join an earlier
    conversation of ``sender``'s (:func:`note_mail`): the caller proves the
    sender first, since anyone can write a From: line. Never raises."""
    thread_id, sender = str(thread_id or "").strip(), str(sender or "").strip().lower()
    if not thread_id or not sender:
        return False
    try:
        from openexecutive.alerts import store

        with contextlib.closing(_conn(store._resolve_db_path(db_path))) as conn:
            return bool(_earlier(conn, thread_id, sender, subject))
    except Exception:  # noqa: BLE001
        logger.debug("one_card: couldn't look for an earlier conversation", exc_info=True)
        return False


def note_mail(
    thread_id: str, sender: str, subject: str, *, proven: bool = False, db_path: Path | None = None,
) -> None:
    """Note which conversation the mail thread ``thread_id`` belongs to. A
    reply (``Re:``) from ``sender`` to a subject they wrote before belongs to
    that earlier conversation, whatever thread the mailbox filed it in, when
    the mailbox ``proven`` the sender (a forged From: line starts its own);
    any other mail starts its own (two new mails that share a subject are
    two asks). Never raises."""
    thread_id = str(thread_id or "").strip()
    sender = str(sender or "").strip().lower()
    if not thread_id or not sender:
        return
    try:
        from openexecutive.alerts import store

        path = store._resolve_db_path(db_path)
        with contextlib.closing(_conn(path)) as conn, conn:
            if conn.execute("SELECT 1 FROM mail_conversations WHERE thread_id = ?", (thread_id,)).fetchone():
                return
            conversation = (_earlier(conn, thread_id, sender, subject) if proven else "") or thread_id
            conn.execute(
                "DELETE FROM mail_conversations WHERE created_at < ?",
                ((datetime.now(UTC) - timedelta(days=_CONVERSATION_DAYS)).isoformat(),),
            )
            conn.execute(
                "INSERT OR IGNORE INTO mail_conversations (thread_id, sender, subject, conversation, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (thread_id, sender, _subject_key(subject), conversation, _now()),
            )
    except Exception:  # noqa: BLE001 - a second card is the worst case
        logger.warning("one_card: couldn't note mail thread %s", thread_id, exc_info=True)


def _conversation(conn: sqlite3.Connection, thread: str) -> str:
    """``thread`` as the conversation it belongs to (:func:`note_mail`)."""
    if not thread.startswith("mail:"):
        return thread
    row = conn.execute(
        "SELECT conversation FROM mail_conversations WHERE thread_id = ?", (thread[len("mail:"):],)
    ).fetchone()
    return mail_thread(str(row["conversation"])) if row is not None else thread


def _turn_thread(session: Any) -> str:
    if session is None or getattr(session, "origin_channel", "") != "email":
        return ""
    return mail_thread(str(getattr(session, "email_thread_id", "") or ""))


# The conversation keys of passed-on messages (:func:`chat_conversation`).
_MESSAGE = "message:"
_OWN_MESSAGE = "message:own:"
_WORKFLOW = "workflow:"


# The workflow whose run's own message is being delivered after the run
# (``scheduler.runner``, ``workflows.resumer``), outside its steps.
_delivering_for: ContextVar[str] = ContextVar("one_card_delivering_for", default="")


@contextlib.contextmanager
def delivering_for(workflow: str) -> Iterator[None]:
    """Messages passed on in the block are ``workflow``'s, as its steps' are:
    the message a run sends when it ends joins the card its last run left."""
    token = _delivering_for.set(workflow)
    try:
        yield
    finally:
        _delivering_for.reset(token)


# The workflow run whose cards are being written (``scheduler.runner``,
# ``workflows.resumer``): only a later run restates a card.
_run: ContextVar[str] = ContextVar("one_card_workflow_run", default="")


@contextlib.contextmanager
def in_run(run_id: str) -> Iterator[None]:
    """Cards written in the block come from workflow run ``run_id``. A run
    another run started (``run_workflow`` from a step) stays part of the
    outer run, as its messages share the outer workflow's conversation
    (:func:`chat_conversation`): two messages of one run never restate."""
    token = _run.set(_run.get() or str(run_id or ""))
    try:
        yield
    finally:
        _run.reset(token)


def _running_workflow() -> str:
    """The outermost workflow this task is a step of, or whose run's message
    is being delivered; "" off a workflow."""
    if _delivering_for.get():
        return _delivering_for.get()
    try:
        from openexecutive.workflows.chat_tools import running

        chain, _creator = running()
    except Exception:  # noqa: BLE001
        return ""
    return chain[0] if chain else ""


def _from_a_workflow(card: _Card) -> bool:
    return card.thread.startswith((_MESSAGE + _WORKFLOW, _OWN_MESSAGE + _WORKFLOW))


_WORD = re.compile(r"[a-z0-9]+")
# A later run is on the same matter only when its headline says nearly
# the same thing: of the words left once the workflow's own name, a lead-in
# both headlines share before a colon ("Kissimmee house Vrbo check:") and
# filler are set aside, most must be shared, at least two. A wrong match
# would write over or quietly add to another matter, so a looser one ("Your
# Vrbo inbox check for the Kissimmee house couldn't run") stays its own card.
_SAME_SUBJECT = 0.6
_SAME_SUBJECT_WORDS = 2
_FILLER = frozenset({
    "about", "after", "again", "also", "been", "before", "from", "have", "here", "hour", "into", "just",
    "more", "once", "only", "over", "some", "still", "than", "that", "their", "then", "there", "they",
    "this", "today", "tonight", "were", "what", "when", "which", "will", "with", "would", "your",
})
# A date tells two matters apart ("Dec 23-26" / "Jan 2-5", "2026-12-23");
# other numbers change from run to run on one matter ("at 3 PM", "blocked 4
# times", "4/5 attempts"), so "12/23" is not read as a date either.
_DATE = re.compile(
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?"
    r"|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?\s+\d{1,2}(?:\s*[-\u2013]\s*\d{1,2})?"
    r"|\b\d{4}-\d{2}-\d{2}\b"
)
_NUMBER = re.compile(r"\d+")


# Short as they are, these turn a headline around ("not completed"), so
# they always count; "n't" is read as "not".
_NEGATIONS = frozenset({"no", "not", "never", "none", "nor", "off", "cannot", "without"})
_NT = re.compile(r"n[\'\u2019]t\b")


# A number names a thing ("Room 12", "order 88", "Unit 4B", "Invoice 1042"),
# except where it is a time, a count or a share, which change run to run
# ("at 3 PM", "10:30", "blocked 4 times", "4/5 attempts", "3rd try", "80%");
# a date is weighed on its own (:func:`_dates`).
_NOT_A_NAME = re.compile(
    r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b|\b\d{1,2}:\d{2}\b|\b\d+\s*/\s*\d+\b|\b\d+\s*%"
    r"|\b\d+(?:st|nd|rd|th)\b"
    r"|\b\d+\s+(?:x|times?|attempts?|tries|try|retries|errors?|failures?|seconds?|secs?|minutes?|mins?"
    r"|hours?|hrs?|days?|weeks?|months?|years?|runs?|checks?)\b"
)


def _subject_words(text: str, workflow: set[str]) -> set[str]:
    text = _NOT_A_NAME.sub(" ", _DATE.sub(" ", _NT.sub(" not", text.lower())))
    return {
        w for w in _WORD.findall(text)
        if w in _NEGATIONS or any(c.isdigit() for c in w) or (len(w) > 3 and w not in _FILLER and w not in workflow)
    }


_CAPITALISED = re.compile(r"[A-Z][a-z]+")


def _marks(text: str, words: set[str]) -> set[str]:
    """The words of ``words`` that name one matter: those with a digit
    ("Invoice 1042") and, unless the headline capitalises most of its words
    anyway, those capitalised in it ("Acme", "Kissimmee")."""
    capitalised = {w.lower() for w in _CAPITALISED.findall(text)} & words
    if 2 * len(capitalised) > len(words):
        capitalised = set()
    return capitalised | {w for w in words if any(c.isdigit() for c in w)}


def _dates(text: str) -> set[str]:
    """Each date as its month and days ("dec 23-26" -> "dec 23 26"), so
    Dec 23 and Jan 23 differ."""
    dates = set()
    for date in _DATE.findall(text.lower()):
        month = re.match(r"[a-z]{3}", date)
        dates.add(" ".join(([month.group()] if month else []) + _NUMBER.findall(date)))
    return dates


def _same_subject(card: _Card, other: _Card) -> bool:
    # One person's own words are theirs alone: another teammate's run of a
    # shared workflow never joins or writes over them, however alike.
    if card.thread.startswith(_OWN_MESSAGE) and card.person != other.person:
        return False
    return _same_headline(card.headline, other.headline, thread=card.thread)


def _same_headline(headline: str, other_headline: str, *, thread: str = "") -> bool:
    if _WORD.findall(headline.lower()) == _WORD.findall(other_headline.lower()):
        return bool(headline.strip())
    workflow = set(_WORD.findall(thread.partition(_WORKFLOW)[2].lower()))
    mine, theirs = _subject_words(headline, workflow), _subject_words(other_headline, workflow)
    lead, colon, rest = headline.partition(":")
    other_lead, other_colon, other_rest = other_headline.partition(":")
    if colon and other_colon and _WORD.findall(lead.lower()) == _WORD.findall(other_lead.lower()):
        after, other_after = _subject_words(rest, workflow), _subject_words(other_rest, workflow)
        # Unless that leaves too little to tell anything by.
        if min(len(after), len(other_after)) >= _SAME_SUBJECT_WORDS:
            mine, theirs = after, other_after
    if min(len(mine), len(theirs)) < _SAME_SUBJECT_WORDS:
        # A short headline ("Vrbo check: blocked") matches only its like.
        same = bool(mine) and mine == theirs
    else:
        shared = len(mine & theirs)
        same = shared >= _SAME_SUBJECT_WORDS and shared / max(len(mine), len(theirs)) >= _SAME_SUBJECT
    if not same:
        return False
    # Each naming something the other doesn't ("Invoice 1042" / "Invoice
    # 1043", "Acme tenant" / "Beta tenant") is two matters, however much
    # else they share. One only adding a name may be the same matter told
    # more fully, so the ratio above decides that.
    mine, theirs = _subject_words(headline, workflow), _subject_words(other_headline, workflow)
    if _marks(headline, mine) - theirs and _marks(other_headline, theirs) - mine:
        return False
    my_dates, their_dates = _dates(headline), _dates(other_headline)
    return not (my_dates and their_dates and my_dates != their_dates)


def chat_conversation(session: Any = None, *, own_words: bool = False) -> str:
    """The conversation a message passed on from this turn belongs to: the
    chat (or mail thread's session) it was said in. Messages one person
    passes on from one chat to the same reader are one card while it is
    open. Its own key, never a mail thread's, so by conversation a passed-on
    message joins only another passed-on message, never a card raised on a
    mail thread. (The Executive's own message still joins a card from its
    own turn, as every card it raises does; an Approve card stays the one
    that wins, and approving it still carries out only its held step.) A
    teammate's own messages
    (``own_words``) have a key apart from the Executive's, so the two never
    mix even in a chat both wrote in. A workflow's messages are one
    conversation across its runs. Empty off a turn."""
    prefix = _OWN_MESSAGE if own_words else _MESSAGE
    workflow = _running_workflow()
    if workflow:
        # Every run of a workflow is a new session, so its runs are one
        # conversation by the workflow: an hourly check's message joins the
        # card its last run left open, instead of a new card each hour.
        return f"{prefix}{_WORKFLOW}{workflow}"
    session = session if session is not None else _session()
    if session is None:
        return ""
    session_id = str(getattr(session, "session_id", "") or "").strip()
    if not session_id:
        return ""
    return f"{prefix}{session_id}"


def _turn_id() -> str:
    try:
        from openexecutive.audit.context import get_active_turn_id

        return str(get_active_turn_id() or "")
    except Exception:  # noqa: BLE001
        return ""


def _decision_of(tags: list[str]) -> int | None:
    from openexecutive.memory.decision_ledger import DECISION_INSTANCE_TAG_PREFIX

    for tag in tags:
        if tag.startswith(DECISION_INSTANCE_TAG_PREFIX):
            with contextlib.suppress(ValueError):
                return int(tag[len(DECISION_INSTANCE_TAG_PREFIX):])
    return None


def _reader(routed_to: Any, tags: list[str], *, raised_by: Any = None, team_raised: bool = False) -> str:
    """Who reads the card: one person, or the team; whether it is the
    principal's alone; and, for a card a team member raised, who raised it,
    as they read it too (``models.visible_alert``), so it joins only another
    of theirs: never a card the rest of the team sees, nor one another
    teammate raised. Unrouted, its departments are whom it is for
    (``models._team_card_reader``), so they are part of the key too. Cards
    for different readers never join."""
    from openexecutive.alerts.models import PRIVATE_ALERT_TAG

    routed = isinstance(routed_to, int) and not isinstance(routed_to, bool)
    reader = f"{routed_to if routed else 'team'}{':private' if PRIVATE_ALERT_TAG in tags else ''}"
    if not team_raised:
        return reader
    reader = f"{reader}:raised:{raised_by}"
    departments = sorted({t.split(":", 1)[1] for t in tags if t.startswith("department:")})
    return f"{reader}:departments:{','.join(departments)}" if departments and not routed else reader


def _card_reader(row: Any, tags: list[str]) -> str:
    """The reader key of card ``row``."""
    from openexecutive.alerts.models import TEAM_RAISED_SOURCE

    return _reader(
        row.routed_to_person_id, tags, raised_by=row.owner_person_id, team_raised=row.source == TEAM_RAISED_SOURCE,
    )


def reader_for(
    person_id: int | None, *, private: bool, raised_by: int | None = None, team_raised: bool = False,
    department: str | None = None,
) -> str:
    """The reader key of a card for ``person_id`` (None: the team), the
    same as the card's own once it is written (``_card_reader``):
    ``department`` is the routing hint the pipeline turns into its tag."""
    from openexecutive.alerts.models import PRIVATE_ALERT_TAG
    from openexecutive.alerts.pipeline import _with_department_tag

    tags = _with_department_tag([PRIVATE_ALERT_TAG] if private else [], department)
    return _reader(person_id, tags, raised_by=raised_by, team_raised=team_raised)


# --------------------------------------------------------------------------- #
# The check
# --------------------------------------------------------------------------- #


def _conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(_CREATE)
    # Added later: the workflow run a card came from (:func:`in_run`), and
    # whether a later run's card said nothing the card didn't (:func:`quiet`).
    columns = {str(r["name"]) for r in conn.execute("PRAGMA table_info(card_topics)").fetchall()}
    for column, kind in (("run", "TEXT NOT NULL DEFAULT ''"), ("nothing_new", "INTEGER NOT NULL DEFAULT 0")):
        if column not in columns:
            with contextlib.suppress(sqlite3.OperationalError):  # another connection added it first
                conn.execute(f"ALTER TABLE card_topics ADD COLUMN {column} {kind}")
    return conn


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _card(row: sqlite3.Row) -> _Card:
    return _Card(
        id=int(row["id"]), source=str(row["source"]), status=str(row["status"]),
        headline=str(row["headline"] or ""), body=str(row["body"] or ""), needs=str(row["needs"] or ""),
        reader=str(row["reader"]), decision_id=row["decision_id"], step=str(row["step"] or ""),
        thread=str(row["thread"] or ""), person=str(row["person"] or ""), turn=str(row["turn"] or ""),
        created_at=str(row["created_at"]), run=str(row["run"] or ""),
    )


_SELECT = (
    "SELECT a.id, a.source, a.status, a.headline, a.body, a.needs, t.reader, t.decision_id, t.step, "
    "t.thread, t.person, t.turn, t.run, t.created_at FROM alerts a JOIN card_topics t ON t.alert_id = a.id "
)


def _with_then(existing: str, joined: str) -> str:
    from openexecutive.alerts.store import _with_follow_up

    return _with_follow_up(existing, joined)


def _said(card: _Card, survivor_body: str = "") -> str:
    """What a joining card adds to the one it joins: its headline, and its
    text when that says more. A "Raised by" label the card it joins already
    opens with isn't said twice."""
    body = " ".join(card.body.split())
    head = " ".join(card.headline.split())
    # Who raised it, as its text opens (``alerts.pipeline``): given whole,
    # since a name can hold a period ("Dr. Smith").
    label = " ".join(str((_given.get() or {}).get("label") or "").split())
    if label and body.startswith(label) and survivor_body.startswith(label):
        body = body[len(label):].strip()
    if not body or body.startswith(head[:60]):
        return body or head
    return f"{head}: {body}"


def _join(conn: sqlite3.Connection, card: _Card, into: _Card) -> None:
    """``card`` joins ``into``: its text is added last on ``into``, and it
    closes pointing at it."""
    from openexecutive.alerts.models import SEVERITY_RANK

    asks = ("answer", "choice")
    if (
        not into.approve and _from_a_workflow(card) and card.thread == into.thread
        and not (card.turn and card.turn == into.turn)
        # A later run: both runs known and different. A run's steps have no
        # turn, so this is what keeps two messages of one run apart.
        and bool(card.run) and bool(into.run) and card.run != into.run
        and _same_subject(card, into)
        and not (into.needs in asks and card.needs not in asks)
        # Only what its reader has seen is written over, and never what
        # they have answered, changed or approved there: that stays theirs.
        and into.status == "read"
        and not _acted_on(conn, into.id)
    ):
        # Only a later run on the same matter restates, whatever matched the
        # two cards: two messages from one turn are two things to say, and a question still waiting is never written over
        # by a later FYI. Both join as "Then: ..." below.
        _restate(conn, card, into)
        return
    survivor = conn.execute("SELECT body, needs, severity FROM alerts WHERE id = ?", (into.id,)).fetchone()
    joining = conn.execute("SELECT severity FROM alerts WHERE id = ?", (card.id,)).fetchone()
    body = _with_then(str(survivor["body"] or ""), _said(card, str(survivor["body"] or "")))
    # A graver card (a fraud warning) makes the card it joins as grave.
    severity = max(
        (str(survivor["severity"]), str(joining["severity"])), key=lambda sev: SEVERITY_RANK.get(sev, 0),
    )
    # An unopened card was told about when it came or was last restated,
    # by this run or an earlier one (a run's step message, then its
    # end-of-run message); saying it again need not tell them again.
    if into.status == "unread" and card.run and into.run:
        _note_nothing_new(conn, card, into)
    # Text the reader hasn't seen makes an opened card new again. Holding
    # more than its own step, its button no longer names just one.
    conn.execute(
        "UPDATE alerts SET body = ?, severity = ?, action_label = '', "
        "occurrence_count = COALESCE(occurrence_count, 1) + 1, "
        "last_seen_at = ?, status = CASE WHEN status = 'read' THEN 'unread' ELSE status END WHERE id = ?",
        (body, severity, _now(), into.id),
    )
    # Two cards from one turn are often two asks, not a newer version of
    # one: there the card that stays keeps its own title and plan, and takes
    # the question only when it asks none itself.
    same_turn = bool(card.turn) and card.turn == into.turn
    if not into.approve and card.needs in ("answer", "choice") and same_turn:
        if str(survivor["needs"] or "") not in ("answer", "choice"):
            ask = conn.execute("SELECT needs, question, choices FROM alerts WHERE id = ?", (card.id,)).fetchone()
            conn.execute(
                "UPDATE alerts SET needs = ?, question = ?, choices = ? WHERE id = ?",
                (ask["needs"], ask["question"], ask["choices"], into.id),
            )
    elif not into.approve and card.needs in ("answer", "choice"):
        # The joining card is newer and asks something: the matter as it
        # stands now. Its title, plan and question lead, and what came
        # before stays above "Then:" (a contact's new times sat under their
        # old ones, and the card asked about the old ones).
        newer = conn.execute(
            "SELECT headline, suggested_action, needs, question, choices FROM alerts WHERE id = ?", (card.id,),
        ).fetchone()
        conn.execute(
            "UPDATE alerts SET headline = COALESCE(NULLIF(?, ''), headline), "
            "suggested_action = COALESCE(NULLIF(?, ''), suggested_action), needs = ?, question = ?, choices = ? "
            "WHERE id = ?",
            (newer["headline"], newer["suggested_action"], newer["needs"], newer["question"], newer["choices"],
             into.id),
        )
    _close(conn, card.id, into.id)


def _acted_on(conn: sqlite3.Connection, alert_id: int) -> bool:
    """Whether the reader did something on the card: replied to it, changed
    its plan (``alerts.replan``) or approved it. A later run then joins as
    "Then:" rather than writing over what they worked from."""
    for table in ("alert_card_turns", "alert_plan_changes", "alert_approvals"):
        try:
            if conn.execute(f"SELECT 1 FROM {table} WHERE alert_id = ? LIMIT 1", (alert_id,)).fetchone():
                return True
        except sqlite3.OperationalError:  # no card has any yet
            continue
    return False


def _restate(conn: sqlite3.Connection, card: _Card, into: _Card) -> None:
    """A workflow's newer run on the same matter, on a card its reader has
    already opened, says how things stand now: its words take the place of
    the card's, everything on it included, rather than adding a "Then:" for
    every run (an hourly check blocked all night stays one short card).
    Only what they have seen is written over; on a card they haven't opened
    the run joins as "Then:" (``_join``). The graver severity stays. The
    card shows as new again on Home without telling them again
    (``alerts.pipeline``, :func:`quiet`)."""
    from openexecutive.alerts.models import SEVERITY_RANK

    _note_nothing_new(conn, card, into)
    newer = conn.execute(
        "SELECT headline, body, severity, needs, question, choices, suggested_action, action_label "
        "FROM alerts WHERE id = ?",
        (card.id,),
    ).fetchone()
    older = conn.execute("SELECT severity FROM alerts WHERE id = ?", (into.id,)).fetchone()
    body = str(newer["body"] or "")
    # The graver of the two stays, as when any card joins another.
    severity = max(
        (str(older["severity"]), str(newer["severity"])), key=lambda sev: SEVERITY_RANK.get(sev, 0),
    )
    conn.execute(
        "UPDATE alerts SET headline = ?, body = ?, severity = ?, needs = ?, question = ?, choices = ?, "
        "suggested_action = ?, "
        "action_label = ?, occurrence_count = COALESCE(occurrence_count, 1) + 1, last_seen_at = ?, "
        "status = CASE WHEN status = 'read' THEN 'unread' ELSE status END WHERE id = ?",
        (newer["headline"], body, severity, newer["needs"], newer["question"],
         newer["choices"], newer["suggested_action"] or "",
         # Its own step's button words, as it holds only that step.
         (newer["action_label"] or "") if newer["suggested_action"] else "", _now(), into.id),
    )
    # The line and answers written for the older run's words no longer fit:
    # they are written again for the newer ones (``alerts.card_talk``).
    with contextlib.suppress(sqlite3.OperationalError):  # no card has any yet
        conn.execute("DELETE FROM alert_card_options WHERE alert_id = ?", (into.id,))
    # The card now holds this run's words: only a run after it writes over
    # them, not this one after a pause (``wait_for_human``).
    conn.execute("UPDATE card_topics SET run = ? WHERE alert_id = ?", (card.run, into.id))
    _close(conn, card.id, into.id)


def _note_nothing_new(conn: sqlite3.Connection, card: _Card, into: _Card) -> None:
    """Notes on ``card`` that it says nothing ``into`` didn't: every word
    of its headline (filler and short counts aside) is already in the card's,
    and it is no graver.
    "Still blocked by a bot page" after "Blocked by a bot page" is nothing
    new; "Backup failed" after "Backup completed" is (:func:`quiet`)."""
    from openexecutive.alerts.models import SEVERITY_RANK

    rows = {
        int(r["id"]): str(r["severity"] or "")
        for r in conn.execute("SELECT id, severity FROM alerts WHERE id IN (?, ?)", (card.id, into.id)).fetchall()
    }
    # Graver than the card was is news, whatever the words.
    if SEVERITY_RANK.get(rows.get(card.id, ""), 0) > SEVERITY_RANK.get(rows.get(into.id, ""), 0):
        return
    workflow = set(_WORD.findall(into.thread.partition(_WORKFLOW)[2].lower()))
    # A number of four digits or more ("Invoice 1043") is a word like any
    # other; shorter counts ("blocked 4 times") are never subject words.
    said = _subject_words(card.headline, workflow)
    had = _subject_words(into.headline, workflow)
    # A headline with no words to go by ("All OK") may be the news itself,
    # and one that drops a "not" ("confirmed" after "not confirmed") is.
    if said and said <= had and not (had & _NEGATIONS) - said:
        conn.execute("UPDATE card_topics SET nothing_new = 1 WHERE alert_id = ?", (card.id,))


def quiet(joined: Any, survivor: Any, *, db_path: Path | None = None) -> bool:
    """Whether ``joined``, a workflow's later run on the same matter, shows
    on the card an earlier run made (``survivor``) without telling the
    person again: it restated the card they had seen (:func:`_restate`), or
    joined as "Then:" a card they haven't opened since they were told about
    it, and either way said nothing the card hadn't (:func:`_note_nothing_new`).
    A run that asks something, says something new, or adds to a card they
    had opened, is told. Never raises."""
    from openexecutive.alerts import store

    if str(getattr(joined, "needs", "") or "") in ("answer", "choice"):
        return False
    try:
        with contextlib.closing(_conn(store._resolve_db_path(db_path))) as conn:
            rows = {
                int(r["alert_id"]): r for r in conn.execute(
                    "SELECT alert_id, thread, run, nothing_new FROM card_topics WHERE alert_id IN (?, ?)",
                    (joined.id, survivor.id),
                ).fetchall()
            }
    except Exception:  # noqa: BLE001
        return False
    mine, theirs = rows.get(int(joined.id)), rows.get(int(survivor.id))
    if mine is None or theirs is None:
        return False
    thread, run, earlier = str(mine["thread"]), str(mine["run"] or ""), str(theirs["run"] or "")
    if not (
        thread.startswith((_MESSAGE + _WORKFLOW, _OWN_MESSAGE + _WORKFLOW))
        and thread == str(theirs["thread"]) and bool(run)
    ):
        return False
    if not mine["nothing_new"]:
        # New words ("failed" after "completed") are news: they are told.
        return False
    # Either it restated a card they had seen, or it was added as "Then:" to
    # one they haven't opened since they were told about it (by an earlier
    # run, or by this run's own earlier message): saying it again (overnight,
    # hourly) waits there without telling them again.
    return bool(earlier)


def _close(conn: sqlite3.Connection, card_id: int, into_id: int) -> None:
    conn.execute(
        "UPDATE alerts SET superseded_by_alert_id = ?, status = 'dismissed' WHERE id = ?",
        (into_id, card_id),
    )


def _replace(older: _Card, newer: _Card, path: Path) -> None:
    """A newer held step replaces ``older`` on the same thread: its decision
    closes (only while it still waits) and its card goes with it. Runs after
    the check's own write, since the decision is in the same database."""
    from openexecutive.alerts.models import SEVERITY_RANK
    from openexecutive.memory.decision_ledger import STATUS_CLOSED_EXTERNALLY, mark_resolved

    if older.decision_id is None or not mark_resolved(older.decision_id, STATUS_CLOSED_EXTERNALLY, db_path=path):
        return
    with contextlib.closing(_conn(path)) as conn, conn:
        # Opened already or not, its Approve would point at a closed decision.
        conn.execute(
            f"UPDATE alerts SET superseded_by_alert_id = ?, status = 'dismissed' WHERE id = ? AND {_open('')}",
            (newer.id, older.id),
        )
        # What had joined the older card moves to the newer one with it.
        old = conn.execute("SELECT body, severity FROM alerts WHERE id = ?", (older.id,)).fetchone()
        new = conn.execute("SELECT body, severity FROM alerts WHERE id = ?", (newer.id,)).fetchone()
        if old is not None and new is not None and _THEN in str(old["body"]):
            severity = max(
                (str(new["severity"]), str(old["severity"])), key=lambda sev: SEVERITY_RANK.get(sev, 0),
            )
            body = str(new["body"])
            for follow_up in str(old["body"]).split(_THEN)[1:]:
                if follow_up not in body.split(_THEN)[1:]:
                    body = _with_then(body, follow_up)
            conn.execute("UPDATE alerts SET body = ?, severity = ? WHERE id = ?", (body, severity, newer.id))
        conn.execute("UPDATE alerts SET superseded_by_alert_id = ? WHERE superseded_by_alert_id = ?", (newer.id, older.id))
    try:
        from openexecutive.audit import log_event

        log_event(
            "department_action_replaced",
            f"A newer step on the same thread replaced decision {older.decision_id}",
            actor="executive",
            details={"decision_id": older.decision_id, "replaced_by": newer.decision_id},
            private=True,
        )
    except Exception:  # noqa: BLE001 - audit only
        logger.debug("one_card: audit row failed", exc_info=True)


def _same_topic(card: _Card, other: _Card, joins: int | None) -> bool:
    if card.turn and card.turn == other.turn:
        return True
    if joins == 0:
        # The model said this is another matter: the thread doesn't join it.
        return False
    if _from_a_workflow(card) and card.thread == other.thread:
        # A workflow's conversation spans all its runs, whoever started them:
        # what the card is about says it is the same matter. Another matter
        # from the same workflow (the lease came back, the site was blocked)
        # keeps a card of its own, even for the same person.
        if card.thread.startswith(_OWN_MESSAGE) and card.person != other.person:
            return False
        return _same_subject(card, other) or (joins is not None and joins == other.id)
    if card.thread and card.thread == other.thread and card.person and card.person == other.person:
        return True
    return joins is not None and joins == other.id


# Cards whose Approve carries out what their own text says ('ok'): another
# card's words would change what approving does, so they keep to themselves.
_OWN_ACTION = "ok"


def place(alert_id: int, *, db_path: Path | None = None) -> int:
    """Note what card ``alert_id`` is about and join it with an open card on
    the same topic (see the module doc). Returns the id of the card that
    stands for it now. Never raises."""
    try:
        return _place(alert_id, db_path)
    except Exception:  # noqa: BLE001 - a second card is the worst case
        logger.warning("one_card: couldn't place card %s", alert_id, exc_info=True)
        return alert_id


def _place(alert_id: int, db_path: Path | None) -> int:
    from openexecutive.alerts import store

    path = store._resolve_db_path(db_path)
    row = store.get_alert(alert_id, db_path=path)
    if row is None:
        return alert_id
    given = _given.get() or {}
    tags = list(row.topic_tags or [])
    # Only a held step's Approve card and a card a turn raised (a passed-on
    # message included) take part: cards a feature writes (a meeting's, a
    # sign-in hand-over, a phishing warning) keep their own buttons and readers.
    if not (given.get("raised") or (row.source == _APPROVE_SOURCE and _decision_of(tags) is not None)):
        return alert_id
    if row.needs == _OWN_ACTION:
        return alert_id
    session = _session()
    joins = given.get("joins")
    joins = joins if isinstance(joins, int) and not isinstance(joins, bool) and joins >= 0 else None
    replaced: list[_Card] = []
    with contextlib.closing(_conn(path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT OR REPLACE INTO card_topics "
            "(alert_id, reader, person, turn, thread, step, decision_id, created_at, run) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                alert_id, _card_reader(row, tags), str(given.get("person") or "") or person_key(session),
                "" if given.get("own_words") else _turn_id(),
                _conversation(conn, str(given.get("thread") or "") or _turn_thread(session)),
                str(given.get("step") or ""),
                _decision_of(tags), _now(), _run.get(),
            ),
        )
        mine = conn.execute(_SELECT + "WHERE a.id = ?", (alert_id,)).fetchone()
        if mine is None or str(mine["status"]) not in _OPEN:
            return alert_id
        card = _card(mine)
        if not (card.turn or card.thread or joins):
            return alert_id
        own_action = {
            int(r["id"]) for r in conn.execute(
                f"SELECT id FROM alerts WHERE needs = ? AND {_open('')}",
                (_OWN_ACTION,),
            ).fetchall()
        }
        others = [
            other for other in (
                _card(r) for r in conn.execute(
                    _SELECT + f"WHERE t.reader = ? AND a.id != ? AND {_open()} ORDER BY t.created_at, a.id",
                    (card.reader, alert_id),
                ).fetchall()
            )
            if other.id not in own_action
        ]
        ids = [o.id for o in others]
        put_away = {
            int(r["id"]) for r in conn.execute(
                f"SELECT id FROM alerts WHERE archived_at IS NOT NULL AND id IN ({','.join('?' * len(ids))})",
                ids,
            ).fetchall()
        } if ids else set()
        if card.approve and card.thread:
            # A newer send to the same people on the same thread, asked on a
            # turn with the same person, replaces the one waiting.
            replaced = [
                o for o in others
                if o.approve and (o.thread, o.step, o.person) == (card.thread, card.step, card.person)
            ]
        same = [o for o in others if o not in replaced and o.id not in put_away and _same_topic(card, o, joins)]
        into = card
        if card.approve:
            for other in same:
                if not other.approve:
                    _join(conn, other, card)
        elif same:
            approves = [o for o in same if o.approve]
            into = (approves or same)[-1 if approves else 0]
            _join(conn, card, into)
            logger.info("one_card: card %d joined card %d", alert_id, into.id)
    for older in replaced:
        _replace(older, card, path)
    return into.id


def approve_waiting(thread: str, *, reader: str, step: str, db_path: Path | None = None) -> bool:
    """Whether an Approve card holding ``step`` on ``thread`` still waits for
    ``reader``: what a newer one on that thread would replace. Never raises:
    an error is no."""
    if not thread:
        return False
    try:
        from openexecutive.alerts import store

        path = store._resolve_db_path(db_path)
        if not path.exists():
            return False
        with contextlib.closing(_conn(path)) as conn:
            row = conn.execute(
                _SELECT + f"WHERE t.reader = ? AND t.thread = ? AND t.step = ? AND t.decision_id IS NOT NULL "
                f"AND {_open()} LIMIT 1",
                (reader, _conversation(conn, thread), step),
            ).fetchone()
        return row is not None
    except Exception:  # noqa: BLE001
        logger.debug("one_card: couldn't look for a waiting card", exc_info=True)
        return False


def open_cards_from(
    person: str, *, turn: str, reader: str, db_path: Path | None = None,
) -> list[tuple[int, str, str]]:
    """``(id, headline, question)`` of the open cards for ``reader`` that a
    turn with ``person`` raised before this turn, oldest first: what the
    model is asked about before another card from them (``create_alert``'s
    ``joins_card``). Only the reader's own: no other person's, and nothing
    private unless the new card is."""
    if not person:
        return []
    try:
        from openexecutive.alerts import store

        path = store._resolve_db_path(db_path)
        if not path.exists():
            return []
        with contextlib.closing(_conn(path)) as conn:
            rows = conn.execute(
                "SELECT a.id, a.headline, a.question FROM alerts a JOIN card_topics t ON t.alert_id = a.id "
                f"WHERE t.person = ? AND t.reader = ? AND t.turn != ? AND a.needs != ? "
                # A teammate's own message joins nothing the Executive wrote.
                f"AND t.thread NOT LIKE '{_OWN_MESSAGE}%' "
                f"AND {_open(shown=True)} ORDER BY t.created_at, a.id LIMIT 10",
                (person, reader, turn, _OWN_ACTION),
            ).fetchall()
        return [(int(r["id"]), str(r["headline"] or ""), str(r["question"] or "")) for r in rows]
    except Exception:  # noqa: BLE001
        logger.debug("one_card: couldn't list the open cards", exc_info=True)
        return []


_RE_PREFIX = re.compile(r"^\s*((re|fwd?|aw)\s*:\s*)+", re.IGNORECASE)


# Mail sends: a newer one to the same people on the same thread replaces the
# one still waiting.
MAIL_SENDS = frozenset({"google_workspace__send_gmail_message", "ms365__send_mail"})


def held_topic(tool: str, steps: list[Any], *, mcp: bool) -> tuple[str, str]:
    """``about()``'s ``(thread, step)`` for a held step: a single mail send is
    about its thread, and its step names the tool and who it goes to, so
    only a newer send to the same people replaces it. Anything else is
    about no thread."""
    if not mcp or tool not in MAIL_SENDS or len(steps) != 1 or not isinstance(steps[0], dict):
        return "", tool
    to = steps[0].get("to")
    addresses = to if isinstance(to, list) else [to] if isinstance(to, str) else []
    recipients = ",".join(sorted({str(a).strip().lower() for a in addresses if str(a).strip()}))
    return step_thread(steps[0]), f"{tool}|{recipients}"


def step_thread(tool_input: Any) -> str:
    """The thread a held mail send is on: its thread id, or for a reply
    (Re:) with none, its recipients and subject. Two new mails that share a
    subject are two asks, so they have none."""
    if not isinstance(tool_input, dict):
        return ""
    thread = mail_thread(str(tool_input.get("thread_id") or ""))
    if thread:
        return thread
    raw = str(tool_input.get("subject") or "")
    to = tool_input.get("to")
    addresses = to if isinstance(to, list) else [to] if isinstance(to, str) else []
    recipients = ",".join(sorted({str(a).strip().lower() for a in addresses if str(a).strip()}))
    subject = _RE_PREFIX.sub("", raw).strip().lower()
    if not recipients or not subject or not _RE_PREFIX.match(raw):
        return ""
    return "re:" + json.dumps([recipients, subject])
