"""What a person has booked to go later: a text from their phone, and any
other step an install books for a later time (each kind registers here).

The Executive lists, moves and cancels these through ``list_followups``,
``move_followup`` and ``cancel_followup`` (``correction_tools``), Home's
What I'm doing shows them with a Stop (``api/routes/today.py``), and taking
back a chat turn (an edit, Try again) cancels what that turn booked that
hasn't gone (``take_back``), so the edited message books it once.

Each booking is one person's own: every function takes whose it is, and
another person's answers as not there (privacy hides, it never stops work).
Nothing here decides whether a step runs or waits: booking it already went
through Approvals; moving or cancelling one's own booking is the person's
own correction, like moving a follow-up.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Booking:
    """One thing booked to go later. ``booking`` is its id for the tools and
    Home ("text-12"); ``at`` and ``created_at`` are ISO, UTC."""

    booking: str
    kind: str
    who: str
    at: str
    says: str
    created_at: str
    # The chat that booked it, or None.
    session_id: str | None = None

    def doing(self) -> str:
        """What it is, as a row's title: "Text to Dana", "Call to Bright
        Dental" (a label, so a reader's own name in it reads "you")."""
        noun = {"text": "Text", "call": "Call"}.get(self.kind, "Message")
        return f"{noun} to {self.who}".strip()


@dataclass(frozen=True)
class Kind:
    """A kind of booking an install offers. ``prefix`` starts each id
    ("text" -> "text-12"). ``mine`` lists one person's that haven't gone,
    off the event loop. ``move`` and ``cancel`` run on the loop and answer
    None when the booking isn't theirs, wasn't booked or has gone."""

    prefix: str
    mine: Callable[[int], list[Booking]]
    move: Callable[[int, str, datetime], Awaitable[Booking | None]]
    cancel: Callable[[int, str], Awaitable[Booking | None]]
    # How far ahead one can be booked, or None for no limit of its own.
    within: timedelta | None = None


_KINDS: dict[str, Kind] = {}


def register(kind: Kind) -> None:
    """Offer a kind of booking (once, at import)."""
    _KINDS[kind.prefix] = kind


def _split(booking: str) -> tuple[Kind | None, str]:
    prefix, _, raw = str(booking or "").strip().partition("-")
    return _KINDS.get(prefix), raw


def mine(person_id: int | None) -> list[Booking]:
    """Everything ``person_id`` booked that hasn't gone, soonest first. Off
    the event loop. Never raises."""
    if person_id is None:
        return []
    out: list[Booking] = []
    for kind in list(_KINDS.values()):
        try:
            out.extend(kind.mine(person_id))
        except Exception:
            logger.warning("booked: couldn't list %s bookings", kind.prefix, exc_info=True)
    return sorted(out, key=lambda b: (b.at, b.booking))


def find(person_id: int | None, booking: str) -> Booking | None:
    """One of ``person_id``'s bookings that hasn't gone, by id. Off the loop."""
    wanted = str(booking or "").strip()
    return next((b for b in mine(person_id) if b.booking == wanted), None)


def within(booking: str) -> timedelta | None:
    kind, _ = _split(booking)
    return kind.within if kind is not None else None


async def move(person_id: int, booking: str, at: datetime) -> Booking | None:
    """Move one of the person's bookings to ``at``. None when it isn't
    theirs or has gone."""
    kind, raw = _split(booking)
    if kind is None or not raw:
        return None
    return await kind.move(person_id, raw, at.astimezone(UTC))


async def cancel(person_id: int, booking: str) -> Booking | None:
    """Cancel one of the person's bookings: it never goes. Returns what was
    cancelled, or None when it isn't theirs or has gone."""
    kind, raw = _split(booking)
    if kind is None or not raw:
        return None
    return await kind.cancel(person_id, raw)


def _moment(iso: str) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


async def take_back(
    person_id: int, session_id: str, since: datetime | None, until: datetime | None = None,
) -> list[Booking]:
    """A chat turn was taken back (the person edited their message, or asked
    again): cancel what ``person_id`` booked from chat ``session_id`` between
    ``since`` (the turn's start; None for the whole chat) and ``until`` (its
    reply; None: up to now) that hasn't gone, so the turn that replaces it
    books it once. Never raises."""
    try:
        found = await asyncio.to_thread(mine, person_id)
    except Exception:
        logger.warning("booked: couldn't read bookings to take back", exc_info=True)
        return []
    taken: list[Booking] = []
    for b in found:
        made = _moment(b.created_at)
        if (
            b.session_id != session_id or made is None
            or (since is not None and made < since) or (until is not None and made > until)
        ):
            continue
        try:
            done = await cancel(person_id, b.booking)
        except Exception:
            logger.warning("booked: couldn't take back %s", b.booking, exc_info=True)
            continue
        if done is not None:
            taken.append(done)
    return taken


# --------------------------------------------------------------------------- #
# Texts booked to go from the person's phone (delegation.texts)
# --------------------------------------------------------------------------- #


def _text(send: Any, known: dict[str, str] | None = None) -> Booking:
    """``send`` as a booking. ``known`` keeps who each number is across one
    listing, so People is read once per number, not once per text."""
    from openexecutive.delegation import texts

    key = f"{send.conversation_id or ''}|{send.to_number or ''}"
    if known is None or key not in known:
        who = texts.send_who(send)
        if known is not None:
            known[key] = who
    else:
        who = known[key]
    return Booking(
        booking=f"text-{send.id}",
        kind="text",
        who=who,
        at=str(send.send_at or ""),
        says=" ".join(str(send.text or "").split())[:200],
        created_at=str(send.created_at or ""),
        session_id=send.tell_session or None,
    )


def _texts_mine(person_id: int) -> list[Booking]:
    from openexecutive.delegation import texts

    if not texts.available():
        return []
    known: dict[str, str] = {}
    return [_text(s, known) for s in texts.booked(person_id)]


def _send_id(raw: str) -> int | None:
    try:
        return int(raw)
    except ValueError:
        return None


async def _texts_move(person_id: int, raw: str, at: datetime) -> Booking | None:
    from openexecutive.delegation import texts

    send_id = _send_id(raw)
    if send_id is None:
        return None
    moved = await asyncio.to_thread(texts.move_send, person_id, send_id, at)
    if moved is None:
        return None
    # On the loop: its looks for being overdue are timed there.
    texts.moved(person_id, moved)
    return await asyncio.to_thread(_text, moved)


async def _texts_cancel(person_id: int, raw: str) -> Booking | None:
    from openexecutive.delegation import texts

    send_id = _send_id(raw)
    if send_id is None:
        return None
    send = await asyncio.to_thread(texts.get_send, send_id)
    if send is None or send.person_id != person_id:
        return None
    before = await asyncio.to_thread(_text, send)
    if not await asyncio.to_thread(texts.cancel_send, person_id, send_id):
        return None
    texts.forget_looks(send_id)
    return before


def plain(text: str, limit: int = 80) -> str:
    """``text`` safe to put in a turn's context: one line, no angle brackets
    (a conversation's name is whatever its members called it), cut at
    ``limit``."""
    flat = " ".join(str(text or "").replace("<", "(").replace(">", ")").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _register_texts() -> None:
    from openexecutive.orchestrator.text_tools import BOOK_WITHIN

    register(Kind(prefix="text", mine=_texts_mine, move=_texts_move, cancel=_texts_cancel, within=BOOK_WITHIN))


_register_texts()
