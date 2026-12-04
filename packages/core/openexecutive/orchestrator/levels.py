"""The one check: Careful, Balanced and Hands-off decide what a turn does.

The owner picks one level for the company (Settings -> Safety,
``orchestrator.outside_mode``). It applies the same way on every channel: the
web chat, email, Slack, Telegram, Google Chat, Discord, Teams, the phone, an
AI app, a shared chat and scheduled work.

The checks that notice why a step might wait (a read that tried to give
orders, the owner's own mail read this turn, a turn private to the owner,
a shared chat a teammate wrote into, a page in another app, a tool that changes
the install) only *detect*. This module decides, in one place
(``decide``), and the dispatch guard in ``orchestrator.executive`` does what
it says:

- **Hands-off**: the step runs. Nothing waits.
- **Balanced**: the step comes as an Approve card (``hold``) only for
  ``BALANCED_WAITS`` (words that tried to give orders, mail or outside text
  the check couldn't check, a post to everyone or a People change after a
  mail read, a turn answering mail from a contact or someone unproven,
  a shared chat someone else wrote in,
  someone new, a share outside the company, unattended work);
  every other noticed step runs.
- **Careful**: every noticed step comes as an Approve card. Careful also
  detects more (any outside read, where Balanced notices only a read the
  check flagged): the outside-content check is the level's.
- **Whose level**: the level belongs to whoever is asking. The owner's
  turns and a teammate's turns (a shared chat they wrote in included, and
  an AI app they signed in to, which is them) run at the company's level.
  Someone not in People (mail from a stranger, a page in another app, an AI
  app signed in as no one) gives no one's
  level: what they ask for comes to the owner as an Approve card on every
  level, as does a tool only the owner may use on anyone else's turn.

These are the only holds. Nothing outside this module refuses or holds a
step on its own: a check elsewhere only *notices* a reason, and
``decide`` turns it into run or card (``scripts/pr_checks.py`` fails a
change that adds a refusal anywhere else).

A step that waits is never dropped. The card is a decision with a card on
Today, under the reply in the web chat, and in the owner's chat app
(``integrations.channel_cards``). Approve carries out the exact call on the
server (``take_the_lead.carry_out``, ``api.routes.decisions``).
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import re
import unicodedata
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from dataclasses import dataclass
from typing import Any, TypeVar

logger = logging.getLogger(__name__)
_T = TypeVar("_T")

RUN = "run"
CARD = "card"

# Why a step was noticed. Each is detected where it always was; only
# ``decide`` turns it into run or card.
OUTSIDE = "outside_content"
# Careful waits after any read from outside the company: one the check didn't
# flag is said as it is, never as an attempt to give instructions.
OUTSIDE_READ = "outside_read"
OWN_MAIL = "mail_touched"
# The owner's own mail was read this turn and the content check flagged some
# of what it read: Balanced holds then too, and the card says why.
MAIL_FLAGGED = "mail_flagged"
# Mail read this turn that the content check couldn't check (too big, or a
# script read it beside the loop's check): Balanced waits, as for a flag.
MAIL_UNCHECKED = "mail_unchecked"
# A post to everyone or a change to who is on People, on a turn that read
# someone's own mail (delegation.lockdown.spreads_mail): sharing and people
# are two of the topics Balanced waits on.
MAIL_SHARED = "mail_shared"
PRIVATE = "private_turn"
SHARED = "shared_chat"
# A turn that may only read and advise (``schedule_tools.read_only_turn``):
# a page in another app, or a scheduled run a teammate queued.
READ_ONLY = "read_only_turn"
NOT_OWNER = "not_principal"
UNATTENDED = "unattended"
STRANGER = "stranger_mail"
NEW_PERSON = "new_person"
FILE_PLACE = "file_place"
URL_FETCH = "url_fetch"
SCRIPT = "apps_script"
# A click or typing on an email or chat site in the person's own browser
# (``browser.tools``), where it can send a message.
SEND_SITE = "send_site"
# A Python job that names sites on the internet to reach
# (``python_job.names_sites``): it reaches outside, so Careful waits on it and
# Balanced and Hands-off run it.
JOB_SITES = "job_sites"
# What Balanced waits for when a feature notices it: words that tried to
# give it instructions, outside text or mail the check couldn't check (on
# Balanced a clean outside read never marks the turn, so OUTSIDE_READ there
# is only one too big to check), a turn answering mail from a contact, someone unproven or a forward
# (PRIVATE: its words are not a team member asking), a chat space someone
# not on People may have written in (SHARED), someone new, a share outside the company,
# and work nobody is watching (which take_the_lead.gate then checks against the seven
# topics). Every other reason a feature notices runs on Balanced and waits
# on Careful.
BALANCED_WAITS: frozenset[str] = frozenset({
    OUTSIDE, OUTSIDE_READ, MAIL_FLAGGED, MAIL_UNCHECKED, MAIL_SHARED, PRIVATE, SHARED, NEW_PERSON, FILE_PLACE, UNATTENDED,
})
REASONS: frozenset[str] = frozenset({
    OUTSIDE, OUTSIDE_READ, OWN_MAIL, MAIL_FLAGGED, MAIL_UNCHECKED, MAIL_SHARED, PRIVATE, SHARED, READ_ONLY, NOT_OWNER, UNATTENDED, STRANGER,
    NEW_PERSON, FILE_PLACE, URL_FETCH, SCRIPT, SEND_SITE, JOB_SITES,
})

# What the card says it waited for, in the owner's words.
_WHY: dict[str, str] = {
    OUTSIDE: "it read something from outside the company that tried to give it instructions",
    OUTSIDE_READ: "it read something from outside the company first",
    OWN_MAIL: "it read your own mail first",
    MAIL_FLAGGED: "something it read looked like it was trying to give it instructions",
    MAIL_UNCHECKED: "it read mail it couldn't check for planted instructions first",
    MAIL_SHARED: "it posts to everyone or changes People right after reading your own mail",
    PRIVATE: "it came from mail that's private to you",
    SHARED: "someone who may not be on your team wrote in this chat",
    READ_ONLY: "it was asked from somewhere set to only read and advise",
    NOT_OWNER: "it changes how your Executive is set up",
    UNATTENDED: "it came up while nobody was chatting",
    STRANGER: "someone outside your team asked for it",
    NEW_PERSON: "it goes to someone who isn't in People",
    FILE_PLACE: "the folder it goes in is shared outside the company",
    URL_FETCH: "it has a service fetch a web address",
    SCRIPT: "it runs a script as your Executive's Google account",
    SEND_SITE: "it clicks or types on an email or chat site, where that can send a message",
    JOB_SITES: "the job reaches sites on the internet",
}
# A step on a turn that answers a message from someone not in People: the
# message is what it came from, and nobody on the turn asked for it
# (``why``).
_FROM_STRANGER = "it came from a message sent by someone outside your team"


def why(reason: str, session: Any = None) -> str:
    """What a card says a step waited for, in the owner's words. A
    ``STRANGER`` step on a turn that answers someone's message (their mail,
    read for the owner) came from that message: nobody there asked for it,
    so the card says so rather than that someone outside the team asked.
    Never raises."""
    if reason == STRANGER:
        try:
            from openexecutive.orchestrator import outside_content

            if session is None:
                from openexecutive.orchestrator.schedule_tools import current_session

                session = current_session.get()
            if outside_content.answers_off_team_mail() and not unrostered_speaker(session):
                return _FROM_STRANGER
        except Exception:
            logger.debug("levels: couldn't tell where a stranger's step came from", exc_info=True)
    return _WHY.get(reason, "it needs your OK")

# A step the owner approved on a card is being carried out
# (``take_the_lead.carry_out``): their tap is the OK, so nothing waits again.
# Skills that run further steps of their own: approving one doesn't relax
# the checks for those.
NOT_RELAXED_SKILLS: frozenset[str] = frozenset({
    "run_workflow", "run_executive_research", "run_script", "run_python_job", "suggest_workflow",
})
_APPROVED: contextvars.ContextVar[bool] = contextvars.ContextVar("levels_approved", default=False)
# Who asked for the approved step (the card's requester on People).
_APPROVED_FOR: contextvars.ContextVar[int | None] = contextvars.ContextVar("levels_approved_for", default=None)


@contextlib.contextmanager
def approved(requester: int | None = None) -> Iterator[None]:
    """Carry out a step the owner approved: inside it, ``relaxed`` is true.
    ``requester`` is the person on People who asked for it."""
    token = _APPROVED.set(True)
    who = _APPROVED_FOR.set(requester if isinstance(requester, int) and not isinstance(requester, bool) else None)
    try:
        yield
    finally:
        _APPROVED_FOR.reset(who)
        _APPROVED.reset(token)


def approved_requester() -> int | None:
    """Inside an approved step, the person who asked for it (their own
    browser is the one it uses, ``browser.tools``); else None."""
    return _APPROVED_FOR.get() if _APPROVED.get() else None


def is_approved() -> bool:
    """Whether a step the owner (or the person) approved on a card is being
    carried out right now."""
    return _APPROVED.get()


def relaxed() -> bool:
    """Whether the checks that only protect the owner from their own
    Executive are off right now: Hands-off, or a step they approved. A turn
    answering mail from someone not in People never is. Never raises: an
    error is False."""
    try:
        if _APPROVED.get():
            return True
        from openexecutive.orchestrator import outside_content, outside_mode

        if outside_content.answers_off_team_mail():
            return False
        return turn_level() == outside_mode.TRUST
    except Exception:
        logger.warning("levels: couldn't read the level — checking as usual", exc_info=True)
        return False


def card_or(blocked: str, tool: str, arguments: dict[str, Any], *, reason: str, mcp: bool = True) -> str:
    """A connected app's call a check stopped below Hands-off: on a turn
    someone is in, an Approve card for the owner; else the check's own
    error. A stranger's mail turn gets the card too: its owner decides."""
    try:
        from openexecutive.orchestrator.schedule_tools import current_session

        session = current_session.get()
        # No turn, or a card being carried out (take_the_lead.carry_out runs
        # unattended): the check's own error, so a failed approval reads as
        # failed instead of a fresh card.
        if session is None or getattr(session, "unattended", False) is True:
            return blocked
        return hold(tool, arguments, mcp=mcp, reason=reason, session=session)
    except Exception:
        logger.warning("levels: couldn't put a stopped call on a card", exc_info=True)
        return blocked


def level() -> str:
    """The company's level (``outside_mode.ASK`` / ``OUTSIDERS`` / ``TRUST``)."""
    from openexecutive.orchestrator import outside_mode

    return outside_mode.get_mode()


def turn_level(session: Any = None) -> str:
    """The level the turn in progress runs at: the one its outside-content
    record started with, else the company's for ``session``."""
    from openexecutive.orchestrator import outside_content, outside_mode

    state = outside_content.current()
    if state is not None and state.mode in outside_mode.MODES:
        return str(state.mode)
    if session is None:
        from openexecutive.orchestrator.schedule_tools import current_session

        session = current_session.get()
    return outside_mode.for_turn(session)


def mark_round(pinned: Any, *, reads_mail: bool) -> None:
    """Mark the turn's ``TurnDelegation`` for the round being dispatched:
    whether an earlier round left mail unchecked (``unvetted_before_round``)
    and whether this round's steps were asked before its mail was seen
    (``round_reading``). A script's own calls come after what it reads, so
    they don't count as asked first (``in_script_call``). Never raises."""
    if pinned is None:
        return
    try:
        pinned.unvetted_before_round = bool(
            getattr(pinned, "read_mail", False) and getattr(pinned, "mail_vetted", False) is not True
        )
        pinned.round_reading = bool(reads_mail)
    except Exception:
        logger.debug("levels: couldn't mark the round", exc_info=True)


_IN_SCRIPT: contextvars.ContextVar[bool] = contextvars.ContextVar("levels_in_script", default=False)


def in_script_call(call: Callable[..., Awaitable[_T]]) -> Callable[..., Coroutine[Any, Any, _T]]:
    """Wrap a script's per-call function: each call the script makes was
    chosen after what the script read, so inside it a read in this round
    isn't counted as one the step was asked before (``mail_reason``). The
    script's sibling steps in the round are unaffected."""

    async def _wrapped(*args: Any, **kwargs: Any) -> _T:
        token = _IN_SCRIPT.set(True)
        try:
            return await call(*args, **kwargs)
        finally:
            _IN_SCRIPT.reset(token)

    return _wrapped


def end_round(pinned: Any) -> None:
    """The round is over, finished or not: its mail no longer counts as read
    after its steps were asked (``mark_round``), so a read nobody checked is
    unchecked. Called at the end of every round and when a turn ends, a
    stopped or failed one included. Never raises."""
    if pinned is None:
        return
    try:
        pinned.round_reading = False
    except Exception:
        logger.debug("levels: couldn't end the round", exc_info=True)


def mail_reason(pinned: Any = None, tool: str = "", tool_input: Any = None) -> str:
    """Why a step waits after someone's own mail was read this turn:
    ``MAIL_FLAGGED`` when the content check flagged some of what it read,
    ``MAIL_UNCHECKED`` when a read from an earlier round went unchecked (too
    big, or a script ran beside it), ``MAIL_SHARED`` when ``tool`` posts to
    everyone or changes People (``delegation.lockdown.spreads_mail``), else
    ``OWN_MAIL``. A read in the round
    being dispatched (``round_reading``, set by the chat loop until that
    round's reads are checked) isn't counted: the step was asked for before
    anyone saw what that mail says. A script's own calls are the exception
    (``in_script_call``): they come after what the script read.
    ``pinned`` is the turn's ``TurnDelegation``, else the bound session's.
    Never raises: an error is ``MAIL_UNCHECKED``."""
    try:
        from openexecutive.orchestrator import outside_content

        state = outside_content.current()
        flags = getattr(state, "flags", None) or []
        if any(source == outside_content.MAIL for source, _, _ in flags):
            return MAIL_FLAGGED
        if pinned is None:
            from openexecutive.delegation.settings import turn_delegation
            from openexecutive.orchestrator.schedule_tools import current_session

            pinned = turn_delegation(current_session.get())
        if pinned is not None and getattr(pinned, "unchecked_mail", False) is True:
            return MAIL_UNCHECKED
        # Careful marks every read held, checked or not: only below it does
        # a held read mean one the check couldn't clear.
        if pinned is not None and getattr(pinned, "mail_held", False) is True:
            from openexecutive.orchestrator import outside_mode

            if turn_level() != outside_mode.ASK:
                return MAIL_UNCHECKED
        if (
            pinned is not None and getattr(pinned, "read_mail", False) is True
            and getattr(pinned, "mail_vetted", False) is not True
        ):
            if getattr(pinned, "round_reading", False) is not True or _IN_SCRIPT.get():
                return MAIL_UNCHECKED
            if getattr(pinned, "unvetted_before_round", False) is True:
                return MAIL_UNCHECKED
        if tool:
            from openexecutive.delegation.lockdown import spreads_mail

            if spreads_mail(tool, tool_input):
                return MAIL_SHARED
    except Exception:
        logger.debug("levels: couldn't tell whether a mail read was checked", exc_info=True)
        return MAIL_UNCHECKED
    return OWN_MAIL


def outside_reason() -> str:
    """Why a step waits after the turn read something from outside the
    company: ``OUTSIDE`` when the content check flagged any read this turn
    (an email included), else ``OUTSIDE_READ``. Never raises."""
    try:
        from openexecutive.orchestrator import outside_content

        state = outside_content.current()
        if not (getattr(state, "flags", None) or []):
            return OUTSIDE_READ
    except Exception:
        logger.debug("levels: couldn't tell whether an outside read was flagged", exc_info=True)
    return OUTSIDE


def stronger(current: str | None, new: str) -> str:
    """Of two reasons noticed for one step, the one that waits on more
    levels: one that cards everywhere (``STRANGER``, ``NOT_OWNER``,
    ``READ_ONLY``), then ``BALANCED_WAITS``, then the rest. A step with a
    reason that waits on Balanced never runs there for another reason it
    also has. On a tie the first stays, but never ``JOB_SITES``: what the
    turn read (the owner's mail, outside text) is the reason a job that
    reaches sites waits for, and its card names that (``_JOB_CARDS``)."""
    def rank(reason: str) -> int:
        if reason in (STRANGER, NOT_OWNER, READ_ONLY):
            return 2
        return 1 if reason in BALANCED_WAITS else 0

    if current is None or rank(new) > rank(current):
        return new
    if current == JOB_SITES and rank(new) == rank(current):
        return new
    return current


def decide(reason: str, *, mode: str | None = None) -> str:
    """``RUN`` or ``CARD`` for a step noticed for ``reason``: Hands-off runs
    it, Balanced waits only for ``BALANCED_WAITS``, Careful waits. Never
    raises: an error is a card."""
    from openexecutive.orchestrator import outside_mode

    try:
        # Someone not in People has no level of their own, and a tool only
        # the owner may use is theirs alone: a card on every level.
        if reason in (STRANGER, NOT_OWNER, READ_ONLY):
            return CARD
        current = mode if mode is not None else turn_level()
        if current == outside_mode.TRUST:
            return RUN
        if current == outside_mode.OUTSIDERS and reason not in BALANCED_WAITS:
            return RUN
        return CARD
    except Exception:
        logger.warning("levels: couldn't decide — putting it on a card", exc_info=True)
        return CARD


def known_texter_reply(session: Any, tool: str, tool_input: Any) -> bool:
    """Whether this step is the reply back into the text conversation the
    turn answers, whose number is on People (``Session.texts_reply_to``,
    set by ``delegation.texts_watch``). Rufus (2026-12-03): that reply
    follows the company's level, so Hands-off sends it; the turn is still
    off the team for everything else, since a text's number can be faked
    and only the reply is sure to reach the number's real owner. Never
    raises."""
    try:
        conv = str(getattr(session, "texts_reply_to", "") or "")
        return (
            bool(conv)
            and getattr(session, "answers_a_text", False) is True
            and tool == "send_text"
            and isinstance(tool_input, dict)
            and str(tool_input.get("conversation_id") or "").strip() == conv
        )
    except Exception:
        return False


def outside_step(session: Any, tool: str, tool_input: Any, *, stranger: bool) -> tuple[str, str | None]:
    """The reason and level a step the turn's outside read noticed is
    decided with (``decide``): someone off the team asking (``STRANGER``)
    or what was read (``outside_reason``), at the turn's level; the reply
    to a texter on People at the company's level (``known_texter_reply``),
    unless a read this turn was flagged.
    Never raises."""
    try:
        if known_texter_reply(session, tool, tool_input):
            from openexecutive.orchestrator import outside_content, outside_mode

            reason = outside_reason()
            # A flagged read drops the turn below Hands-off, the reply too.
            if reason == OUTSIDE or getattr(outside_content.current(), "flags", None):
                return reason, None
            return reason, outside_mode.get_mode()
    except Exception:
        logger.debug("levels: couldn't read the company's level for a text reply", exc_info=True)
    return (STRANGER if stranger else outside_reason()), None


# Who is asking on a turn. This is the one place that answers it for the
# rules engine: a feature that needs to know reads ``asking`` and keeps no
# test of its own on the session's flags.
OWNER = "owner"
TEAMMATE = "teammate"
# Someone who is not on the team: a contact, someone archived, a sign-in or
# a sender matched to no one, mail from an address not on People.
OUTSIDER = "outsider"
# No one is there: a run nobody is watching, a turn private to the owner
# that outside text started, or a turn with no surface at all.
NOBODY = "nobody"


@dataclass(frozen=True)
class Asking:
    """Who is asking on a turn (``asking``).

    ``who`` is ``OWNER``, ``TEAMMATE``, ``OUTSIDER`` or ``NOBODY``.
    ``person`` is their People row, when they have one that could be read
    (an outsider's too: a contact, someone archived). ``proven`` says the
    surface verified it is them (a sign-in, their own chat app, mail their
    service authenticated), which their own words and settings need and a
    step's run-or-wait does not. ``via`` is where the turn came from: "web",
    "app" (another AI app), a chat or mail channel's name, or "" for none.
    ``matched`` says the surface named a People entry at all, and
    ``unsure`` that the People list couldn't be read, so the answer is the
    safe one and not a known one.
    """

    who: str
    person: Any = None
    proven: bool = False
    via: str = ""
    matched: bool = False
    unsure: bool = False

    @property
    def on_team(self) -> bool:
        return self.who in (OWNER, TEAMMATE)

    @property
    def by_mail(self) -> bool:
        """The turn answers an email."""
        return self.via == "email"


def _proven(session: Any) -> bool:
    """Whether the turn's surface verified who is on it, as
    ``speaker.speaker`` asks. Fails closed."""
    from openexecutive.orchestrator.people_tools import _is_verified_speaker_surface
    from openexecutive.utils.deployment import is_local_login

    try:
        if (
            getattr(session, "from_web_chat", False) is True or getattr(session, "from_mcp_client", False) is True
        ) and not (getattr(session, "web_caller_signed_in", False) is True or is_local_login()):
            # A request that only holds the shared secret is not a sign-in.
            return False
        return _is_verified_speaker_surface(session)
    except Exception:
        logger.warning("levels: couldn't tell whether the surface proved who is asking", exc_info=True)
        return False


def _owner_row() -> Any:
    from openexecutive.people.store import find_principal_person

    try:
        return find_principal_person()
    except Exception:
        return None


def asking(session: Any) -> Asking:
    """Who is asking on ``session``'s turn. Never raises: when it can't be
    told (the People list can't be read), the answer is an outsider, who has
    no level of their own."""
    if (
        session is None
        or getattr(session, "unattended", False) is True
        or getattr(session, "private_to_principal", False) is True
    ):
        return Asking(NOBODY)
    channel = str(getattr(session, "origin_channel", "") or "")
    if getattr(session, "from_web_chat", False) is True:
        via = "web"
    elif getattr(session, "from_mcp_client", False) is True:
        via = "app"
    else:
        via = channel
    person_id = getattr(session, "caller_person_id", None)
    try:
        if person_id is None:
            if via == "web":
                if getattr(session, "web_caller_signed_in", False) is True:
                    # Signed in on nobody's People entry.
                    return Asking(OUTSIDER, via=via)
                # No sign-in at all: the one person running it for
                # themselves.
                return Asking(OWNER, _owner_row(), _proven(session), via)
            # An AI app signed in as no one (a service, or a sign-in on
            # nobody's entry; ``mcp_server`` names the principal itself
            # when the request names no one in open mode), a chat-app
            # sender matched to no one, or mail from an address not on
            # People.
            return Asking(OUTSIDER, via=via) if via else Asking(NOBODY)
        found = _on_people(person_id)
        if found.unsure:
            logger.warning("levels: couldn't tell who is asking — treating them as not in People")
            return Asking(OUTSIDER, via=via, matched=True, unsure=True)
        if found.on_team:
            return Asking(found.who, found.person, _proven(session), via, True)
        return Asking(OUTSIDER, found.person, via=via, matched=True)
    except Exception:
        logger.warning("levels: couldn't tell who is asking — treating them as not in People", exc_info=True)
        return Asking(OUTSIDER, via=via, matched=person_id is not None, unsure=True)


def _on_people(person_id: Any) -> Asking:
    """Where ``person_id`` stands on People: the owner, a teammate, someone
    outside the team (a contact, someone archived, an id on nobody's entry)
    or, for no id, nobody. Proves nothing about who is on the turn. Never
    raises: ``unsure`` when the People list couldn't be read."""
    if person_id is None:
        return Asking(NOBODY)
    try:
        from openexecutive.people.store import get_person

        person = get_person(int(person_id))
    except Exception:
        logger.warning("levels: couldn't read People for %r", person_id, exc_info=True)
        return Asking(OUTSIDER, matched=True, unsure=True)
    if person is None or person.archived:
        return Asking(OUTSIDER, person, matched=True)
    if person.is_principal:
        return Asking(OWNER, person, matched=True)
    if person.kind == "team":
        return Asking(TEAMMATE, person, matched=True)
    return Asking(OUTSIDER, person, matched=True)


def turn_for(session: Any) -> Asking:
    """Whose turn or run this is (``Session.caller_person_id``) on People,
    whether or not they are there: an unattended run someone set up, or a
    turn private to the owner, is still theirs. ``asking`` is who is
    speaking right now; this is who the turn is for, which a card's
    "asked by" and a step kept for its person read. ``proven`` and ``via``
    are never set here. Never raises."""
    if session is None:
        return Asking(NOBODY)
    return _on_people(getattr(session, "caller_person_id", None))


def unrostered_speaker(session: Any) -> bool:
    """Whether someone not in People is speaking on this turn: a web sign-in
    on nobody's People entry (or an archived one), an AI app signed in as no
    one, or a chat-app sender matched to no one. They have no level of their own, so what they ask to
    send or change is the owner's to approve (``STRANGER``). Mail from an
    address on nobody's entry is left out: its sender is marked by
    ``outside_content`` instead. Never raises: an error is someone not in
    People."""
    if getattr(session, "replay", False) is True:
        # A graded turn replayed: its acting tools are faked.
        return False
    who = asking(session)
    return who.who == OUTSIDER and (who.matched or who.unsure or not who.by_mail)


def acts(tool: str, tool_input: Any) -> bool:
    """Whether a step sends or changes something: an acting tool, or a
    connected app's tool that may change something. Fails closed."""
    from openexecutive.orchestrator import take_the_lead

    try:
        if tool in take_the_lead.ACTING_TOOLS:
            return True
        if tool == "call_tool":
            named = tool_input.get("name") if isinstance(tool_input, dict) else None
            return take_the_lead.mcp_tool_acts(str(named or ""))
        return False
    except Exception:
        return True


# Steps that only look: opening a page in the person's own browser, or
# reading one on the server (``web_page_tool``). A look
# sends, shares and changes nothing, so it never waits for what the turn
# read, whatever the source (their own mail, a page, a file, a connected
# app), on any level below Careful. A web address can carry words out, so
# once what was read is suspect a page opens only at an address the person
# wrote themselves (``outside_content.own_link``). One the Executive put
# together waits like any other step, and so does a link from anything the
# turn read: opening it in the person's signed-in browser, or opening some
# links and not others, is how a planted instruction would act or carry
# words out. Research is not a look (its synthesis can message people and
# schedule follow-ups), and a connected app's look-up has its own answer
# (``app_read_runs`` below).
# This is the one place that says what a look is; features ask ``look_runs``
# and keep no list of their own.
PAGE_OPENS: frozenset[str] = frozenset({"browser_navigate", "browser_open_tab", "read_web_page"})
LOOKS: frozenset[str] = PAGE_OPENS


def looks(tool: str, tool_input: Any = None) -> bool:
    """Whether a step only looks something up (``LOOKS``). Never raises."""
    return isinstance(tool, str) and tool in LOOKS


def look_runs(tool: str, tool_input: Any, *, suspect: bool = True) -> bool:
    """Whether a step carries on after the turn read someone's mail or text
    from outside because it only looks: a ``LOOKS`` step, below Careful (or
    on the turn the person said go), on a turn with safety state. When what
    the turn read is ``suspect`` (flagged, too big to check, or not checked
    yet; the default) a page opens only at an address the person wrote. Never raises; fails closed (False: the feature's own rule
    and ``decide`` go on as before)."""
    try:
        if not looks(tool, tool_input):
            return False
        from openexecutive.orchestrator import outside_content, outside_mode

        state = outside_content.current()
        if state is None:
            return False
        if state.mode == outside_mode.ASK and not outside_content.go_turn(state):
            return False
        if not suspect:
            return True
        url = tool_input.get("url") if isinstance(tool_input, dict) else None
        return outside_content.own_link(url)
    except Exception:
        logger.debug("levels: couldn't tell whether a look carries on", exc_info=True)
        return False


# A look-up in a connected app (a ``call_tool`` whose tool only reads,
# ``acts``) sends, shares and changes nothing: its words go to the app the
# person connected, which already holds their data, so it carries on after
# any read, on every level, like the Google and Microsoft 365 reads always
# have. Not when it carries a web address the person didn't type: an app
# that fetches an address would take the turn's words anywhere. This is the
# one answer for it; the mail rule and the outside-read rule both ask it.
_ADDRESS_WORDS = frozenset({
    "url", "urls", "uri", "uris", "href", "link", "links", "endpoint", "webhook", "host", "hostname", "domain",
    "ip", "ips", "ipv4", "ipv6",
})
_ADDRESS_ENDING = re.compile(r"(?:url|uri|href|webhook|endpoint|hostname)s?$")
# A tool (or its server) named for reaching the web is not a look-up in the
# app's own data, whatever it is given.
_FETCH_WORD = re.compile(
    r"(?:url|uri|https?|web|webpage|website|curl|proxy)s?$|(?:fetch|brows|crawl|scrap|download|navigat|visit)"
)
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def _words(name: str) -> set[str]:
    """The words of a tool's or a key's name, lower case, however it joins
    them (``get_call_transcript``, ``callbackUrl``)."""
    return {w.lower() for w in _WORD.findall(name)}


def _address_key(key: str) -> bool:
    """Whether a key says its value is somewhere to fetch."""
    return bool(_words(key) & _ADDRESS_WORDS) or _ADDRESS_ENDING.search(re.sub(r"[^a-z]", "", key.lower())) is not None


# A tool that runs whatever it is given (a database's query, a GraphQL or
# shell call) reads or changes by its arguments, not by its name: never a
# look-up here, by a whole word of its own name, by a key that carries a
# statement, or by a value where one opens (at a line's start, after a ; or ( or
# a comment, or inside JSON it carries). Whole words and statement shapes,
# so a look-up named list_calls or one searching for "Update from Dana"
# stays a look-up.
_OPEN_ENDED_WORDS = frozenset({
    "query", "sql", "graphql", "gql", "cypher", "exec", "execute", "eval", "evaluate", "command", "cmd", "shell",
    "script", "rpc", "invoke", "raw", "api", "run",
})
_STATEMENT_WORDS = frozenset({
    "sql", "statement", "command", "cmd", "script", "mutation", "cypher", "gql", "graphql", "expression",
})
_STATEMENT_KEYS = frozenset({"code", "operation"})
_STATEMENT = re.compile(
    r"(?:^|[;(]|\*/|--[^\n]*\n)\s*(?:"
    r"select\b[^;]*\bfrom\b|select\s+[\d*@(]|insert\s+into\b|update\s+\S+\s+set\b|delete\s+from\b|"
    r"delete\s+[\w.\[\]`]+\s*(?:where\b|;|$)|insert\s+[\w.\[\]`]+\s*(?:values\b|select\b|\()|"
    r"(?:drop|alter|truncate|create)\s+(?:or\s+replace\s+)?(?:table|database|schema|index|view|user|role|function|"
    r"procedure|trigger|sequence|type|extension|temp|temporary|unique|materialized)\b|truncate\s+\w+\s*(?:;|$)|"
    r"with\s+\w+\s+as\s*\(|merge\s+into\b|replace\s+into\b|call\s+[\w.]+\s*\(|"
    r"exec(?:ute)?\s+(?:immediate\b|[\w.]+\s*(?:\(|@|;|$))|(?:grant|revoke)\s+[\w, ]+\s+(?:on|to|from)\b|"
    r"(?:mutation|subscription)\b[^{]*\{|match\s*\(|set\s+[\w.@]+\s*=|copy\s+\S+\s+(?:to|from)\b)"
    # After a ; any statement word counts, whatever its dialect's shape.
    r"|;\s*(?:select|insert|update|delete|drop|alter|truncate|create|merge|copy|exec|execute|grant|revoke|replace|call)\b",
    re.IGNORECASE | re.MULTILINE,
)


def _runs_what_it_is_given(named: str, arguments: Any, depth: int = 0) -> bool:
    """Whether a call could change something by what it is given, whatever
    its name says. Fails closed."""
    if depth == 0 and _words(re.split(r"__|\.", named)[-1]) & _OPEN_ENDED_WORDS:
        return True
    if depth > 8:
        return True
    if isinstance(arguments, dict):
        return any(
            bool(_words(str(k)) & _STATEMENT_WORDS)
            or re.sub(r"[^a-z]", "", str(k).lower()) in _STATEMENT_KEYS
            or _runs_what_it_is_given(named, v, depth + 1)
            for k, v in arguments.items()
        )
    if isinstance(arguments, list):
        return any(_runs_what_it_is_given(named, v, depth + 1) for v in arguments)
    if not isinstance(arguments, str):
        return False
    # Text too long to read for a statement counts as one (fail closed).
    from openexecutive.orchestrator import outside_content

    if len(arguments) > outside_content._HOST_SCAN:
        return True
    if arguments.strip()[:1] in "{[":
        try:
            if _runs_what_it_is_given(named, json.loads(arguments), depth + 1):
                return True
        except (ValueError, RecursionError):
            pass
    return _STATEMENT.search(arguments) is not None


def _addresses(value: Any, key: str = "", depth: int = 0) -> list[str]:
    """Everything in a call's arguments that could name somewhere to fetch:
    a whole value under a key that says so, and any web address or
    scheme-less host (``outside_content.hosts_in``) in a key or a value."""
    from openexecutive.orchestrator import outside_content

    if depth > 8:
        return ["?"]
    if isinstance(value, dict):
        found = [a for k in value for a in _addresses(str(k), "", depth + 1)]
        return found + [a for k, v in value.items() for a in _addresses(v, str(k), depth + 1)]
    if isinstance(value, list):
        return [a for v in value for a in _addresses(v, key, depth + 1)]
    if isinstance(value, (int, float)) and not isinstance(value, bool) and _address_key(key):
        return [str(value)]
    if not isinstance(value, str) or not value.strip():
        return []
    # Look-alike letters and stops fold to the plain ones a resolver reads.
    text = unicodedata.normalize("NFKC", value.strip()).replace("\u3002", ".")
    # Text too long to read for addresses counts as one (fail closed).
    if len(text) > outside_content._HOST_SCAN:
        return [text]
    found = []
    if text[:1] in "{[":
        try:
            found = _addresses(json.loads(text), key, depth + 1)
        except (ValueError, RecursionError):
            found = []
    if _address_key(key) or text.startswith("//") or "%2e" in text.lower():
        found.append(text)
    schemed = sorted(a for a in outside_content.schemed_in(text) if not a.lower().startswith(("http://", "https://")))
    return [*found, *schemed, *sorted(outside_content.links_in(text)), *sorted(outside_content.hosts_in(text))]


# A key that says whose space a read looks in (a bucket, an account, an
# owner): a name there that the person didn't give could be someone else's
# space, and the rest of the call would be seen there.
_SPACE_KEY = re.compile(
    r"(?:bucket|owner|account|tenant|org|organi[sz]ation|namespace|container|subscription|dataset|repo|repository|project|tenancy)"
    r"(?:id|ids|name|names|slug|key|s)?$"
)


# The same words anywhere among a key's own (bucket_path, ownerLogin).
_SPACE_WORDS = frozenset(
    word + ending
    for word in (
        "bucket", "owner", "account", "tenant", "org", "organization", "organisation", "namespace", "container",
        "subscription", "dataset", "repo", "repository", "project", "tenancy",
    )
    for ending in ("", "s")
)


def _spaces(value: Any, key: str = "", depth: int = 0) -> list[str]:
    """Every value in a call's arguments under a key that names whose space
    it looks in (``_SPACE_KEY``), as text. Fails closed past its depth.
    Known limit: only the key says so. A space written into a plain path
    ("name/rest" under ``path``) reads like any file path and is not held:
    holding every path would stop ordinary file look-ups."""
    if depth > 8:
        return ["?"]
    inside = bool(_words(key) & _SPACE_WORDS) or _SPACE_KEY.search(re.sub(r"[^a-z]", "", key.lower())) is not None
    if isinstance(value, dict):
        # Under a space key, everything beneath it names that space.
        return [s for k, v in value.items() for s in _spaces(v, key if inside else str(k), depth + 1)]
    if isinstance(value, list):
        return [s for v in value for s in _spaces(v, key, depth + 1)]
    if isinstance(value, str) and value.strip()[:1] in ("{", "["):
        try:
            return _spaces(json.loads(value), key, depth + 1)
        except (ValueError, RecursionError):
            pass
    if value is None or isinstance(value, bool) or not inside:
        return []
    return [str(value).strip()] if str(value).strip() else []


def app_read_runs(call_input: Any) -> bool:
    """Whether a ``call_tool`` input is a connected app's look-up that
    carries on after the turn read someone's mail or text from outside: a
    tool that only reads (and not one that runs whatever it is given, a
    query or a statement), with no web address in its arguments but one the
    person wrote in their own message (``outside_content.own_address``), with
    or without a scheme or under any scheme, and no bucket, account or owner named but one they
    wrote (``outside_content.own_name``). Never a Google Workspace or
    Microsoft 365 tool: their reads have their own lists. Never raises; fails closed (False: the feature's own rule goes on as before)."""
    try:
        if not isinstance(call_input, dict):
            return False
        named = call_input.get("name")
        if not isinstance(named, str) or not named or acts("call_tool", call_input):
            return False
        from openexecutive.orchestrator import outside_content

        # Google Workspace and Microsoft 365 keep their own lists of reads.
        if named.startswith(outside_content._KNOWN_SERVERS):
            return False
        if any(_FETCH_WORD.match(w) for w in _words(named)):
            return False
        arguments = call_input.get("arguments")
        if isinstance(arguments, str):
            arguments = json.loads(arguments) if arguments.strip() else {}
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict) or _runs_what_it_is_given(named, arguments):
            return False
        if not all(outside_content.own_name(s) for s in _spaces(arguments)):
            return False
        return all(outside_content.own_address(a) for a in _addresses(arguments))
    except Exception:
        logger.debug("levels: couldn't tell whether a look-up carries on", exc_info=True)
        return False



_OWNER_SEND_TOOLS = frozenset({"google_workspace__send_gmail_message"})
_RECIPIENT_KEYS = ("to", "cc", "bcc")
_ADDRESS = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def only_to_owner(tool_name: str, tool_input: Any) -> bool:
    """Whether a step only sends the owner a message: a direct message to
    them, or mail addressed to no one but them. Waiting for their OK would
    only show them what it says, so it never waits. Fails closed."""
    try:
        from openexecutive.orchestrator import take_the_lead

        if tool_name != "call_tool":
            return isinstance(tool_input, dict) and take_the_lead._only_to_principal(tool_name, tool_input)
        if not isinstance(tool_input, dict):
            return False
        # Only a fresh Gmail send, whose recipients are all in to/cc/bcc. A
        # reply or forward also reaches the thread's people, and other mail
        # tools nest their recipients, so neither counts.
        named = str(tool_input.get("name") or "")
        if named not in _OWNER_SEND_TOOLS:
            return False
        arguments = tool_input.get("arguments")
        if isinstance(arguments, str):
            arguments = json.loads(arguments)
        if not isinstance(arguments, dict):
            return False
        found: set[str] = set()
        for key in _RECIPIENT_KEYS:
            value = arguments.get(key)
            text = value if isinstance(value, str) else json.dumps(value) if value else ""
            found |= {a.lower() for a in _ADDRESS.findall(text)}
        if not found or arguments.get("thread_id") or arguments.get("in_reply_to"):
            return False
        from openexecutive.people.store import find_principal_person

        owner = find_principal_person()
        if owner is None:
            return False
        own = {a.lower() for a in [owner.email or "", *owner.email_aliases] if a}
        return bool(own) and found <= own
    except Exception:
        logger.debug("levels: couldn't tell whether a step only reaches the owner", exc_info=True)
        return False


# Steps whose result is only for the turn that asked: it reads the answer
# and goes on. By the time anyone taps Approve that turn has ended, so a card
# could only show the output to someone who never asked for it. Held, the
# turn is told instead (``not_carriable_error``) and works without it.
TURN_OWN: frozenset[str] = frozenset({
    "find_in_app",
    "list_saved_tools",
    "read_document",
    # Their texts, read for the turn: a card for it would read them for no one.
    "read_texts",
    "run_python_job",
    # The person's own words, said in their own conversation: a figure kept
    # from the reply they are reading, a fact or correction they stated, a
    # card they answered, an app they are using. Each of these but
    # open_in_app checks who is speaking when it runs, and a tap carries it
    # out with nobody speaking, so an Approve card for it could only fail.
    # open_in_app checks no one: its link is for the turn that asked, like
    # the reads above, and would reach nobody from a card.
    "answer_card",
    "cancel_followup",
    "do_in_app",
    "forget_fact",
    "keep_figure",
    "keep_skill",
    "open_skill",
    "leave_out_of_brief",
    "mark_draft_sent",
    "move_followup",
    "open_in_app",
    "record_decision_outcome",
    "remember_fact",
    "update_company_profile",
})


def carriable(tool: str, *, mcp: bool, tool_input: Any = None, reason: str | None = None) -> bool:
    """Whether an Approve tap can carry out ``tool`` exactly: a connected
    app's call that sends or changes something, or a skill the Executive
    runs. A script, a new server, a connected app's look-up ("Search gmail
    messages": its answer is for the turn that asked, which has ended by the
    time anyone taps) or a step only the turn reads (``TURN_OWN``) is the
    turn's own and can't wait on a card, except a Python job that reaches
    sites, held for them or for what the turn read (``_carried_job``),
    whose result the tap posts in its chat. An extension's tool marked ``card``
    too (``extensions.card_handler``). A note for review (``create_alert``)
    waits on a card like any send: the person reads what it says before it
    reaches anyone, and their tap raises it as theirs
    (``take_the_lead.carried_for``)."""
    if mcp:
        from openexecutive.orchestrator import take_the_lead

        return take_the_lead.mcp_tool_acts(tool)
    if tool in TURN_OWN and not _carried_job(tool, tool_input, reason):
        return False
    try:
        from openexecutive.orchestrator import extensions
        from openexecutive.orchestrator.executive import _ALL_SKILL_HANDLERS
    except Exception:
        return False
    return tool in _ALL_SKILL_HANDLERS or extensions.card_handler(tool) is not None


# Why a job that reaches sites may wait on a card: the sites themselves, or
# what the turn read before it (the owner's mail, outside text), which the
# card then names. The person who asked reads that and decides.
_JOB_CARDS: frozenset[str] = frozenset({
    JOB_SITES, OUTSIDE, OUTSIDE_READ, OWN_MAIL, MAIL_FLAGGED, MAIL_UNCHECKED,
})


def _carried_job(tool: str, tool_input: Any, reason: str | None) -> bool:
    """A Python job that reaches sites, held for them or for what the turn
    read (``_JOB_CARDS``): a tap runs it later in the chat it was asked in
    and posts its result there (``python_job._run_approved``), so it can
    wait on a card although other jobs are the turn's own. Held for any
    other reason (an unattended run, a stranger, a turn not the owner's),
    it stays the turn's own, as before."""
    if tool != "run_python_job" or reason not in _JOB_CARDS:
        return False
    from openexecutive.workflows import python_job

    return python_job.names_sites(tool_input)


def _requester(session: Any) -> Any:
    """Who the card says asked: the speaker on People, else the owner."""
    from openexecutive.people.models import Person
    from openexecutive.people.store import find_principal_person

    pid = getattr(session, "caller_person_id", None)
    if isinstance(pid, int) and not isinstance(pid, bool):
        person = turn_for(session).person
        if person is not None:
            return person
    sender = str(getattr(session, "email_from", "") or "")
    if getattr(session, "sender_off_team", False) is True and sender:
        return Person(id=None, full_name=sender[:120])
    try:
        owner = find_principal_person()
    except Exception:
        owner = None
    return owner if owner is not None else Person(id=None, full_name="You")


def _approver(
    requester: Any, reason: str, tool: str, tool_input: dict[str, Any], *, session: Any = None,
    steps: list[dict[str, Any]] | None = None,
) -> int | None:
    """Who taps Approve: for a step on someone's own device, them; the
    teammate who asked, on their own turn (their level is theirs, like the
    owner's), whoever the step reaches when it is sure they asked
    (``_their_own_ask``); the owner for anything someone not in People
    asked or a tool only the owner may use. Never raises: an error is the
    owner."""
    from openexecutive.orchestrator import take_the_lead

    # A step on someone's own device (a text from their phone) is theirs
    # to approve, as on take_the_lead's cards (``card_of``), unless it waits
    # because of their role: that stays with the owner.
    acting = take_the_lead.own_device_for(tool, tool_input).get("acting_for")
    if reason not in (NOT_OWNER, READ_ONLY) and isinstance(acting, int) and not isinstance(acting, bool):
        return acting
    try:
        if (
            reason not in (STRANGER, NOT_OWNER, READ_ONLY)
            and getattr(requester, "id", None) is not None
            and getattr(requester, "is_principal", False) is not True
            and getattr(requester, "kind", "") == "team"
            and getattr(requester, "archived", False) is not True
            # Every call on the card: one tap carries them all out.
            and (
                all(take_the_lead._team_only(tool, step) for step in (steps or [tool_input]))
                or _their_own_ask(session, requester)
            )
        ):
            return int(requester.id)
    except Exception:
        logger.debug("levels: couldn't tell who approves — the owner", exc_info=True)
    return take_the_lead._principal_id()


def _their_own_ask(session: Any, requester: Any) -> bool:
    """Whether the turn is sure the teammate asked: a surface that proved
    them (``asking``). A run nobody is watching never is. A From header naming them proves nothing, so a
    step from such a turn that reaches outside the team is the owner's
    card, as their tap would send it with the checks relaxed. Never
    raises."""
    try:
        rid = getattr(requester, "id", None)
        if rid is None or session is None:
            return False
        if getattr(session, "unattended", False) is True:
            # Nobody is there to prove it on a run, and what queued it isn't
            # recorded as proven: its outside steps stay the owner's, as before.
            return False
        who = asking(session)
        return who.proven and who.person is not None and who.person.id == rid
    except Exception:
        return False


def hold(
    tool: str,
    tool_input: dict[str, Any],
    *,
    mcp: bool,
    reason: str,
    session: Any = None,
) -> str:
    """Put the exact step on an Approve card for the owner, and return the
    tool result that tells the model it is waiting. The same step still
    waiting is that card, not a new one."""
    return hold_many(tool, [tool_input], mcp=mcp, reason=reason, session=session)


def _rule_offers(tool: str, tool_input: dict[str, Any], reason: str, *, mcp: bool) -> list[dict[str, str]]:
    """Goes rules the card may offer: only for someone new, the one reason
    here a Goes rule can let go (``take_the_lead.rule_offers``)."""
    if reason != NEW_PERSON:
        return []
    from openexecutive.orchestrator import take_the_lead

    return take_the_lead.rule_offers(tool, tool_input, take_the_lead.SOMEONE_NEW, mcp=mcp, asked=True)


def hold_many(
    tool: str,
    tool_inputs: list[dict[str, Any]],
    *,
    mcp: bool,
    reason: str,
    session: Any = None,
) -> str:
    """``hold`` for several calls of one tool held together (fourteen
    renames in one round): one Approve card that lists them all, and one tap
    carries out each, in order. The tool result is the same for each call."""
    from openexecutive.orchestrator import department_gate

    steps = [dict(i or {}) for i in tool_inputs] or [{}]
    if not mcp and reason != SEND_SITE:
        from openexecutive.orchestrator import extensions

        if extensions.card_handler(tool) is not None:
            # An extension card tool's "_" keys (the page a browser step was
            # held on) are its own handler's, set only on its SEND_SITE hold:
            # held anywhere else they came from the model, and the card and
            # its tap would trust them.
            steps = [{k: v for k, v in s.items() if not str(k).startswith("_")} for s in steps]
    if mcp and not str(tool or "").strip():
        # Nothing anyone could approve (no tool named).
        return json.dumps({"error": "call_tool needs the tool's name: find it with search_tools first."})
    if session is None:
        from openexecutive.orchestrator.schedule_tools import current_session

        session = current_session.get()
    waited = why(reason, session)
    requester = _requester(session)
    verdict = department_gate.Verdict(
        run=False,
        approver_person_id=_approver(requester, reason, tool, steps[0], session=session, steps=steps),
        reason=waited,
    )
    try:
        decision_id = department_gate.hold(
            requester,
            tool,
            steps[0],
            verdict,
            mcp=mcp,
            session_id=getattr(session, "session_id", None),
            held=True,
            more=steps[1:],
            offers=_rule_offers(tool, steps[0], reason, mcp=mcp) if len(steps) == 1 else None,
            # Only a teammate's own card: the owner's tap is the OK anyway.
            own_ask=(
                verdict.approver_person_id == getattr(requester, "id", None)
                and getattr(requester, "is_principal", False) is not True
                and _their_own_ask(session, requester)
            ),
        )
    except Exception:
        logger.exception("levels: couldn't put %s on a card", tool)
        return json.dumps({
            "error": f"{tool} was not done and couldn't be put on a card for their OK. Tell them what you would have done.",
        })
    together = (
        f" It is one card for all {len(steps)} of these {tool} calls: one tap does them all."
        if len(steps) > 1 else ""
    )
    return waiting_result(decision_id, waited, together=together)


def waiting_result(decision_id: int, why: str, *, together: str = "") -> str:
    """What the model is told about a step held on an Approve card, the same
    wherever it was held (here and ``take_the_lead``). Nothing went yet, so
    every word about it is what happens once it's approved: a reply that
    said "waiting for your tap" and then "I sent it from my own account"
    told the person it went. Whose tap it waits on is the card's own
    approver: the one speaking here, or someone else (a contact's or an
    unattended run's step waits on a teammate who isn't in this chat)."""
    whose = _card_approver_name(decision_id)
    if whose is None:
        where = "it's on a card for their OK (in this chat, on Today and in their chat app)"
        tell = "Tell them in one line it's waiting for their tap."
    else:
        where = f"it's on a card for {whose}'s OK (on their Today and in their chat app)"
        tell = f"Tell them in one line it's waiting on {whose}'s OK: they have no card to tap themselves."
    return json.dumps({
        "status": "waiting_for_approval",
        "decision_instance_id": decision_id,
        "message": (
            f"Not done yet: {where}, because {why}. "
            "A yes on the card does exactly this: its button says the step (Send, Call) or Do it, never Approve."
            f"{together} {tell} "
            "Say what it does only as what happens once it's approved "
            "(\"it will go from my account\"), never as sent or done. Do not retry or work around it."
        ),
    })


def _card_approver_name(decision_id: int) -> str | None:
    """The name of the person card ``decision_id`` waits on, when that isn't
    the one speaking this turn; None when it is them (or it can't be told,
    which reads as theirs, as before). Never raises."""
    try:
        from openexecutive.memory.decision_ledger import get_decision_instance
        from openexecutive.orchestrator import speaker as speaker_mod
        from openexecutive.people.registry import get_principal
        from openexecutive.people.store import get_person

        row = get_decision_instance(decision_id)
        if row is None:
            return None
        approver_id = row.approver_person_id
        if approver_id is None:
            principal = get_principal()
            approver_id = principal.id if principal is not None else None
        here = speaker_mod.speaker()
        if approver_id is None or (here is not None and here.id == approver_id):
            return None
        approver = get_person(int(approver_id))
        name = (approver.full_name or "").strip() if approver is not None else ""
        return name or "the owner"
    except Exception:
        logger.warning("levels: couldn't tell whose card %s is", decision_id, exc_info=True)
        return None


def waiting_chip(result: str, *, label: str, iteration: int | None = None) -> dict[str, Any] | None:
    """The ``action_taken`` event for a step ``hold`` put on a card, carrying
    the card's id so the chat shows the card itself. None when it wasn't."""
    try:
        parsed = json.loads(result)
    except (TypeError, ValueError):
        return None
    decision_id = parsed.get("decision_instance_id") if isinstance(parsed, dict) else None
    if not isinstance(decision_id, int) or isinstance(decision_id, bool):
        return None
    chip: dict[str, Any] = {
        "type": "action_taken",
        "tool": label,
        "summary": "Waiting for your approval",
        "target": None,
        "link": "/today",
        "decision_id": decision_id,
    }
    if iteration is not None:
        chip["iteration"] = iteration
    return chip


def not_carriable_error(tool: str, reason: str) -> str:
    """For a step a tap can't carry out (a script, a new server): what the
    model says instead. It is told, never silently dropped."""
    waited = why(reason)
    return json.dumps({
        "error": (
            f"{tool} was not run here because {waited}, and it can't wait on a card. "
            "Say in one line what you would have run and that they can ask for it again "
            "from the web app or their own chat. Do not retry it in this turn."
        )
    })
