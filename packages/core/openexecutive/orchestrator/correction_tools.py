"""Chat tools that undo or settle something the person said is done or unwanted.

Before these existed a reply could only say "Done" to "remove it from the
brief", "cancel that reminder" or "I sent it": nothing recorded it, so the
brief kept the item and the follow-up still fired.

- ``leave_out_of_brief`` keeps an item out of the speaker's own brief and
  /today header (``briefing.brief_requests``) for two weeks: anyone on the
  team, on a surface that verified it is them, with their own words quoted.
- ``list_followups`` / ``cancel_followup`` / ``move_followup``: the pending
  follow-ups the speaker scheduled, from a conversation of their own (or
  this one, when nobody else reads it). Being in a shared thread, or being
  who a follow-up is for, is not enough. They also list, cancel and move
  what the speaker booked to go later (a text from their phone, a call),
  by its ``booking`` id (``orchestrator.booked``). Nothing else can be
  listed, cancelled or moved from here. Every turn also shows the
  speaker's pending ones (``pending_followups_block``), so one whose
  reason is already settled gets cancelled in that turn.
- ``mark_draft_sent``: the speaker's latest chat draft that still counts as
  waiting is marked sent, so the brief stops calling it waiting
  (``delegation.drafts``; the Gmail check marks the rest).

Every tool needs a verified speaker (``people_tools``), so an email, an
unattended run or an unrostered sender gets a refusal. The conversation review
(``memory.chat_review``) replays the person's own words through the same
handlers.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from openexecutive.memory.workspace_settings import COMPANY_TIME_HINT, company_time
from openexecutive.orchestrator.speaker import speaker as _speaker

logger = logging.getLogger(__name__)

FOLLOWUP_KIND = "ad_hoc"
_LIST_MAX = 20

LEAVE_OUT_OF_BRIEF_TOOL: dict[str, Any] = {
    "name": "leave_out_of_brief",
    "description": (
        "Keep something out of the morning brief and the Today header of the "
        "person you are talking to for the next two weeks, when they ask ('remove it "
        "from the brief', 'stop putting the Halcyon renewal in my brief'). "
        "item: what to leave out, in a few words a reader would recognise, "
        "e.g. 'the Halcyon renewal'. source_quote: their exact "
        "words from this message asking for it."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "item": {"type": "string", "description": "What to leave out, a few words."},
            "source_quote": {
                "type": "string",
                "description": "Their exact words from this message asking for it.",
            },
        },
        "required": ["item", "source_quote"],
    },
}

LIST_FOLLOWUPS_TOOL: dict[str, Any] = {
    "name": "list_followups",
    "description": (
        "List the pending follow-ups and reminders the person you are "
        "talking to scheduled, and the texts and calls they booked to go later: id (action_id, or "
        "booking for a booked text or call), when, who it goes to and what each says. Use it before "
        "cancel_followup or move_followup to find the id, and whenever they ask what's booked or "
        "whether something is booked twice."
    ),
    "input_schema": {"type": "object", "properties": {}},
}

CANCEL_FOLLOWUP_TOOL: dict[str, Any] = {
    "name": "cancel_followup",
    "description": (
        "Cancel a pending follow-up or reminder, or a text or call booked to go "
        "later, when the person says it is no longer needed. action_id (a "
        "follow-up) or booking (a booked text or call) from list_followups. "
        "Only what the person scheduled or booked themselves."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "action_id": {"type": "integer"},
            "booking": {"type": "string", "description": "A booked text or call's id, e.g. text-12."},
        },
    },
}

MOVE_FOLLOWUP_TOOL: dict[str, Any] = {
    "name": "move_followup",
    "description": (
        "Move a pending follow-up or reminder, or a text or call booked to go "
        "later, to a new time when the person asks. action_id (a follow-up) or "
        "booking (a booked text or call) from list_followups; run_at is in the future."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "action_id": {"type": "integer"},
            "booking": {"type": "string", "description": "A booked text or call's id, e.g. text-12."},
            "run_at": {"type": "string", "description": COMPANY_TIME_HINT},
        },
        "required": ["run_at"],
    },
}

MARK_DRAFT_SENT_TOOL: dict[str, Any] = {
    "name": "mark_draft_sent",
    "description": (
        "When the person says they sent (or deleted) the email draft you "
        "saved in their mailbox from chat, mark their latest waiting chat "
        "draft as done so the brief stops listing it as waiting."
    ),
    "input_schema": {"type": "object", "properties": {}},
}

CORRECTION_TOOLS: list[dict[str, Any]] = [
    CANCEL_FOLLOWUP_TOOL,
    LEAVE_OUT_OF_BRIEF_TOOL,
    LIST_FOLLOWUPS_TOOL,
    MARK_DRAFT_SENT_TOOL,
    MOVE_FOLLOWUP_TOOL,
]
CORRECTION_TOOL_NAMES = frozenset(t["name"] for t in CORRECTION_TOOLS)


def _session() -> Any:
    from openexecutive.orchestrator.schedule_tools import current_session

    return current_session.get()


def _audit(tool: str, ok: bool, summary: str, details: dict[str, Any]) -> None:
    from openexecutive.audit import log_event as audit_log

    session = _session()
    audit_log(
        "tool_invocation",
        summary,
        session_id=getattr(session, "session_id", None),
        actor="executive",
        details={"tool": tool, "ok": ok, **details},
    )


def _refused(detail: str) -> str:
    return json.dumps({"status": "refused", "detail": detail})


_NOT_VERIFIED = (
    "this request did not come from a conversation that confirms who is asking "
    "(the web app signed in, or their own Slack, Discord or Telegram)"
)


# --------------------------------------------------------------------------- #
# leave_out_of_brief
# --------------------------------------------------------------------------- #


async def handle_leave_out_of_brief(tool_input: dict[str, Any]) -> str:
    from openexecutive.briefing import brief_requests
    from openexecutive.orchestrator.fact_tools import _quote_error

    tool = "leave_out_of_brief"
    person = _speaker()
    if person is None:
        return _refused(_NOT_VERIFIED)
    item = brief_requests.clean_text(str(tool_input.get("item") or ""))
    quote = str(tool_input.get("source_quote") or "").strip()
    if not item:
        return json.dumps({"error": "item is required: what to leave out, in a few words"})
    error = _quote_error(quote, _session())
    if error:
        return json.dumps({"error": error})
    row = brief_requests.add(
        brief_requests.KIND_LEAVE_OUT, item, source_quote=quote, person_id=person.id,
        session_id=getattr(_session(), "session_id", None),
    )
    if row is None:
        return json.dumps({"status": "noop", "noop": True, "detail": "already left out, or the list is full"})
    _audit(tool, True, f"leave_out_of_brief #{row.id}", {"request_id": row.id})
    return json.dumps({
        "status": "left_out", "item": row.text, "until": row.expires_at[:10],
    })


# --------------------------------------------------------------------------- #
# follow-ups
# --------------------------------------------------------------------------- #


def _scheduled_by(action: Any, person: Any, session: Any) -> bool:
    """Whether ``person`` scheduled ``action``: from a conversation that is
    theirs (``sessions.caller_person_id``), or from this one when nobody else
    can read it. A shared Slack or Discord thread is one session for everyone
    in it, so being in it is not enough; nor is being who a follow-up is for."""
    from openexecutive.delegation.settings import private_conversation
    from openexecutive.memory.session_store import get_session_owner

    origin = action.originating_session_id
    if not origin:
        return False
    if origin == getattr(session, "session_id", None) and private_conversation(session):
        return True
    try:
        from openexecutive.memory.episodic import _resolve_db_path

        exists, owner = get_session_owner(str(origin), db_path=_resolve_db_path(None))
    except Exception:
        logger.warning("correction_tools: session owner lookup failed", exc_info=True)
        return False
    if not exists:
        return False
    # A conversation with no recorded owner is the principal's (the web chat
    # before sign-in named people, the CLI).
    return owner == person.id or (owner is None and bool(getattr(person, "is_principal", False)))


def _mine(action: Any, person: Any, session: Any) -> bool:
    """Whether ``action`` is a pending follow-up ``person`` scheduled."""
    if action is None or action.status != "pending" or action.kind != FOLLOWUP_KIND:
        return False
    if action.channel == "__internal__":
        return False
    return _scheduled_by(action, person, session)


_BLOCK_MAX = 10


def pending_followups_block(session: Any) -> str:
    """The body of the turn's ``<pending_followups>`` block: the follow-ups
    the verified speaker scheduled that haven't gone out, so a turn where the
    thing one waits for has already happened closes it then and there,
    instead of it firing later about something done. The texts and calls
    they booked to go later follow, so the turn knows what is booked. ""
    when there are none, the speaker isn't verified, or the lookup fails (it
    never blocks a turn).
    """
    from openexecutive.memory.episodic import list_scheduled_actions
    from openexecutive.memory.workspace_settings import get_user_timezone
    from openexecutive.orchestrator import booked

    try:
        person = _speaker(session)
        if person is None:
            return ""
        rows = [
            a for a in list_scheduled_actions(status="pending", limit=500, exclude_internal=True)
            if _mine(a, person, session)
        ][:_BLOCK_MAX]
        zone = get_user_timezone()
        lines = []
        for a in rows:
            again = (
                f" (repeats {a.repeat} until {_local(a.repeat_until, zone) if a.repeat_until else 'cancelled'})"
                if a.repeat else ""
            )
            lines.append(f"- #{a.id}, {_local(a.run_at, zone)}{again}: {' '.join(a.intent_text.split())[:200]}")
        bookings = _bookings(person)[:_BLOCK_MAX]
        booked_lines = [
            f"- {b.booking}, {_local(b.at, zone)}: {booked.plain(b.doing(), 90)}: {booked.plain(b.says, 160)}"
            for b in bookings
        ]
    except Exception:
        logger.warning("correction_tools: pending follow-ups lookup failed", exc_info=True)
        return ""
    parts = []
    if lines:
        parts.append(
            "Follow-ups they scheduled that haven't gone out yet. If this message "
            "shows one is already done or no longer needed (what it waits for has "
            "happened, or they just dealt with it), cancel it with cancel_followup "
            "and its id, and tell them in one line. Leave the others alone and "
            "don't mention them.\n" + "\n".join(lines)
        )
    if booked_lines:
        parts.append(
            "Texts and calls they booked to go later (their booking ids). When they "
            "ask about one, or to move or cancel one, use cancel_followup or "
            "move_followup with its booking. Otherwise don't mention them.\n"
            + "\n".join(booked_lines)
        )
    return "\n\n".join(parts)


def _local(iso: str, zone: Any) -> str:
    """``iso`` in the company's time, "Mon 01 Dec 09:00"; as given when it
    can't be read."""
    try:
        when = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return str(iso)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(zone).strftime("%a %d %b %H:%M")


def _bookings(person: Any) -> list[Any]:
    """What ``person`` booked to go later (``orchestrator.booked``). Never
    raises."""
    from openexecutive.orchestrator import booked

    pid = getattr(person, "id", None)
    if not isinstance(pid, int) or isinstance(pid, bool):
        return []
    try:
        return booked.mine(pid)
    except Exception:
        logger.warning("correction_tools: booked lookup failed", exc_info=True)
        return []


def _booking_out(b: Any) -> dict[str, Any]:
    from openexecutive.orchestrator import booked

    # Who a text goes to is its conversation's name, which its members set.
    return {"booking": b.booking, "kind": b.kind, "to": booked.plain(b.who, 80), "at": b.at,
            "says": booked.plain(b.says, 200)}


async def handle_list_followups(tool_input: dict[str, Any]) -> str:
    from openexecutive.memory.episodic import list_scheduled_actions

    person = _speaker()
    if person is None:
        return _refused(_NOT_VERIFIED)
    session = _session()
    rows = [
        a for a in list_scheduled_actions(status="pending", limit=500, exclude_internal=True)
        if _mine(a, person, session)
    ][:_LIST_MAX]
    bookings = await asyncio.to_thread(_bookings, person)
    return json.dumps({
        "followups": [
            {"action_id": a.id, "run_at": a.run_at, "says": " ".join(a.intent_text.split())[:200],
             **({"repeat": a.repeat} if a.repeat else {}),
             **({"until": a.repeat_until} if a.repeat and a.repeat_until else {})}
            for a in rows
        ],
        "booked": [_booking_out(b) for b in bookings[:_LIST_MAX]],
    })


def _booking_id(tool_input: dict[str, Any]) -> str:
    """The booked text's or call's id the tool was given, or ""."""
    return str(tool_input.get("booking") or "").strip()[:80]


async def _cancel_booking(tool: str, person: Any, booking: str) -> str:
    from openexecutive.orchestrator import booked

    cancelled = await booked.cancel(int(person.id), booking)
    if cancelled is None:
        return json.dumps({
            "status": "not_found", "booking": booking,
            "detail": "No booking with that id that hasn't gone. List them again with list_followups.",
        })
    _audit(tool, True, f"{tool} {booking}", {"booking": booking})
    return json.dumps({
        "status": "cancelled", "booking": booking, "kind": cancelled.kind, "to": cancelled.who,
        "at": cancelled.at, "summary": f"Cancelled: {cancelled.doing()}",
    })


async def _move_booking(tool: str, person: Any, booking: str, run_at: datetime) -> str:
    from openexecutive.orchestrator import booked

    ahead = booked.within(booking)
    if ahead is not None and run_at > datetime.now(UTC) + ahead:
        return json.dumps({"error": f"run_at is too far out: it can be booked up to {ahead.days} days ahead"})
    moved = await booked.move(int(person.id), booking, run_at)
    if moved is None:
        return json.dumps({
            "status": "not_found", "booking": booking,
            "detail": "No booking with that id that hasn't gone. List them again with list_followups.",
        })
    _audit(tool, True, f"{tool} {booking}", {"booking": booking, "run_at": moved.at})
    return json.dumps({
        "status": "moved", "booking": booking, "kind": moved.kind, "to": moved.who,
        "run_at": moved.at, "summary": f"Moved: {moved.doing()}",
    })


async def handle_cancel_followup(tool_input: dict[str, Any]) -> str:
    from openexecutive.memory.episodic import cancel_scheduled_action, get_scheduled_action

    tool = "cancel_followup"
    person = _speaker()
    if person is None:
        return _refused(_NOT_VERIFIED)
    booking = _booking_id(tool_input)
    if booking and person.id is not None:
        return await _cancel_booking(tool, person, booking)
    try:
        action_id = int(tool_input["action_id"])
    except (KeyError, TypeError, ValueError):
        return json.dumps({"error": "action_id or booking is required (from list_followups)"})
    action = get_scheduled_action(action_id)
    if action is None:
        return json.dumps({"status": "not_found", "action_id": action_id})
    if not _mine(action, person, _session()):
        _audit(tool, False, f"cancel_followup #{action_id} refused", {"action_id": action_id})
        return _refused("only a pending follow-up you scheduled")
    result = cancel_scheduled_action(action_id)
    if result != "cancelled":
        return json.dumps({"status": "not_found" if result == "not_found" else "not_open", "action_id": action_id})
    _audit(tool, True, f"cancel_followup #{action_id}", {"action_id": action_id})
    return json.dumps({"status": "cancelled", "action_id": action_id})


async def handle_move_followup(tool_input: dict[str, Any]) -> str:
    from openexecutive.config import get_settings
    from openexecutive.memory.episodic import _get_conn, _resolve_db_path, get_scheduled_action

    tool = "move_followup"
    person = _speaker()
    if person is None:
        return _refused(_NOT_VERIFIED)
    booking = _booking_id(tool_input)
    try:
        action_id = 0 if booking else int(tool_input["action_id"])
        parsed = company_time(tool_input["run_at"])
    except (KeyError, TypeError, ValueError):
        parsed = None
    if parsed is None:
        return json.dumps({
            "error": "action_id or booking (from list_followups) and run_at are required. run_at: " + COMPANY_TIME_HINT,
        })
    run_at = parsed.astimezone(UTC)
    now = datetime.now(UTC)
    if run_at <= now:
        return json.dumps({"error": "run_at must be in the future"})
    if booking and person.id is not None:
        return await _move_booking(tool, person, booking, run_at)
    if run_at > now + timedelta(days=get_settings().max_scheduled_horizon_days):
        return json.dumps({"error": "run_at is too far out"})
    action = get_scheduled_action(action_id)
    if action is None:
        return json.dumps({"status": "not_found", "action_id": action_id})
    if not _mine(action, person, _session()):
        _audit(tool, False, f"move_followup #{action_id} refused", {"action_id": action_id})
        return _refused("only a pending follow-up you scheduled")
    with _get_conn(_resolve_db_path(None)) as conn:
        # Their words up to this turn are what moved it: when it comes due,
        # only what they write after counts, never this turn's own message
        # (ScheduledAction.read_since, read_since_turn_in).
        session = _session()
        cur = conn.execute(
            "UPDATE scheduled_actions SET run_at = ?, read_since = ?, read_since_turn_in = ? "
            "WHERE id = ? AND status = 'pending'",
            (run_at.isoformat(), now.isoformat(), getattr(session, "session_id", None) or None, action_id),
        )
    if cur.rowcount == 0:
        return json.dumps({"status": "not_open", "action_id": action_id})
    _audit(tool, True, f"move_followup #{action_id}", {"action_id": action_id, "run_at": run_at.isoformat()})
    return json.dumps({"status": "moved", "action_id": action_id, "run_at": run_at.isoformat()})


# --------------------------------------------------------------------------- #
# mark_draft_sent
# --------------------------------------------------------------------------- #


async def handle_mark_draft_sent(tool_input: dict[str, Any]) -> str:
    from openexecutive.delegation import drafts

    tool = "mark_draft_sent"
    person = _speaker()
    if person is None or person.id is None:
        return _refused(_NOT_VERIFIED)
    now = datetime.now(UTC)
    row_id = drafts.latest_waiting(int(person.id), now - drafts.SETTLE_WINDOW)
    if row_id is None:
        return json.dumps({"status": "noop", "noop": True, "detail": "no chat draft is waiting"})
    drafts.mark_gone(row_id, now)
    _audit(tool, True, "mark_draft_sent", {"person_id": person.id})
    return json.dumps({"status": "marked_sent"})


CORRECTION_TOOL_HANDLERS: dict[str, Any] = {
    "cancel_followup": handle_cancel_followup,
    "leave_out_of_brief": handle_leave_out_of_brief,
    "list_followups": handle_list_followups,
    "mark_draft_sent": handle_mark_draft_sent,
    "move_followup": handle_move_followup,
}
