from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from types import SimpleNamespace
from typing import Any, Literal, NamedTuple

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from openexecutive.api import caller as api_caller
from openexecutive.api import chat_live
from openexecutive.api.models import (
    AddChatMessageRequest,
    BackgroundChatRequest,
    BackgroundChatResponse,
    ChatRequest,
    PageContext,
    StopChatRequest,
)
from openexecutive.audit import log_event as audit_log
from openexecutive.audit import principal_turn_rows, rows_for_person
from openexecutive.integrations.attachments import build_attachment_output
from openexecutive.memory import turns_in_flight
from openexecutive.orchestrator import outside_content
from openexecutive.orchestrator.action_chips import drop_replaced
from openexecutive.orchestrator.answer_sources import TurnSources
from openexecutive.orchestrator.debug_events import DebugCollector
from openexecutive.orchestrator.turn_inbox import TurnInbox
from openexecutive.orchestrator.turn_timeline import TurnTimeline, for_reader
from openexecutive.workflows import turn_files
from openexecutive.workflows.turn_files import bind as bind_turn_files

# Per-file size cap. Mirrors `_DEFAULT_MAX_BYTES` in
# `openexecutive/integrations/attachments.py` so the web chat behaves the same
# as Discord / Telegram uploads.
_MAX_BYTES_PER_FILE = 20 * 1024 * 1024
# Per-turn file count cap. Beyond a handful the user is bulk-ingesting and
# should hit POST /documents instead.
_MAX_FILES_PER_TURN = 5

router = APIRouter()
logger = logging.getLogger(__name__)

# Saved as the reply when a chat turn fails partway: the person's message
# stays in the chat, and the next turn knows this one failed.
FAILED_TURN_NOTE = (
    "Something went wrong on my side and this answer stopped before I finished. "
    "Ask again and I'll pick it up from here."
)
# Shown when even that couldn't be saved: nothing of the turn is kept.
FAILED_TURN_UNSAVED = "Something went wrong and your message wasn't saved. Please send it again."

_sessions: dict[str, Any] = {}

_TITLE_MAX_LEN = 60


# Session ids are client-supplied (a JSON field on /chat, a form field on
# /chat/upload) and are now bound as the audit session for the WHOLE turn, so
# they reach every audit and usage row the turn produces — and the route's own
# log lines. An unconstrained value is therefore a log-injection vector (a
# newline forges a log record) and makes mis-attribution trivially easy.
# Same charset as api.routes.audit._SESSION_ID_RE, which already had to
# defend the read side against integration-derived ids; it is wide enough for
# every real form ("slack:thread:C1:1700000000.001", "email:x@host", uuid4,
# "telegram:123~2" for a later conversation of a chat app, memory.conversation_ids).
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_:@\-\.\+/=~]{1,256}$")


def _clean_session_id(session_id: str | None) -> str | None:
    """Drop a client-supplied session id that isn't a plausible id.

    Dropped rather than rejected: a malformed id is indistinguishable from a
    stale client, and minting a fresh session keeps the turn working while
    denying the attacker a chosen audit key.
    """
    if session_id is None:
        return None
    if not _SESSION_ID_RE.match(session_id):
        logger.warning(
            "chat.session_id_rejected len=%d", len(session_id),
        )
        return None
    return session_id


# Client-minted turn ids address an in-flight turn from POST /chat/stop. The
# charset is deliberately NARROWER than _SESSION_ID_RE: this value reaches log
# lines (same log-injection argument as above) and nothing here needs the
# integration-shaped ids a session id has to carry — a uuid4 is the only
# expected shape.
# `\Z`, not `$`: `$` also matches before a trailing newline, so `re.match`
# would accept "aaaaaaaa\n" and register an id with a newline in it.
_CLIENT_TURN_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}\Z")

# Upper bound on the live-turn registry. Entries are popped in _sse_body's
# `finally`, so this only matters if a turn dies somewhere that bypasses it;
# the cap keeps such a leak from growing without limit.
_STOP_REGISTRY_MAX = 512

# Headroom on top of the whole-turn deadline before a registry entry is
# considered stranded. Covers the pre-stream context fetch and the post-stream
# persistence, neither of which counts against the turn deadline.
_STOP_TTL_GRACE_S = 120.0


class _StopEntry(NamedTuple):
    event: asyncio.Event
    # Who may stop this turn. NOT the raw `caller_person_id`: that resolves to
    # None for a signed-in user who isn't on the People roster yet, for a fresh
    # install with no principal, and on any transient DB error during lookup —
    # so comparing person ids directly would make every such caller the owner
    # of every other such caller's turn. See `_stop_owner_key`.
    owner: str
    turn_id: str
    # Monotonic registration time, used to reclaim entries stranded by a path
    # that never reaches `_sse_body`'s `finally`.
    started_at: float
    # Messages the owner sends while this turn runs (POST /chat/add), folded
    # into the turn at its next step. See `orchestrator.turn_inbox`.
    inbox: TurnInbox | None = None


# client_turn_id -> stop switch for every currently-streaming chat turn. Same
# shape as `_active_cancellations` in api/routes/evals.py — structurally the
# identical mechanism (id -> event registry, a POST that flips it, a terminal
# SSE event, the streamer popping the entry in its `finally`).
#
# The vocabulary differs on purpose and the split is worth knowing about when
# grepping: evals "cancels" a RUN the user started and may not be watching, and
# says `canceled`; chat "stops" a reply that is being written in front of the
# user, and says `stopped`, because that is the word on the button. If you are
# looking for every stoppable-async pattern in this codebase, grep both.
#
# Single-process only — exactly like `_sessions` above. A second
# uvicorn worker would break in-flight session continuity before it broke this.
_active_stops: dict[str, _StopEntry] = {}


def _clean_client_turn_id(client_turn_id: str | None) -> str | None:
    """Drop a client-supplied turn id that isn't a plausible id.

    Dropped rather than rejected, following `_clean_session_id`: a malformed id
    only means this turn cannot be stopped, which is never a reason to fail the
    turn itself.
    """
    if client_turn_id is None:
        return None
    if not _CLIENT_TURN_ID_RE.match(client_turn_id):
        logger.warning("chat.client_turn_id_rejected len=%d", len(client_turn_id))
        return None
    return client_turn_id


# Strong references to detached rename tasks, so GC cannot cancel one
# mid-flight. Mirrors `memory.episodic._background_tasks`.
_rename_tasks: set[asyncio.Task[None]] = set()


def _rename_session_in_background(
    session_id: str, message: str, full_response: str, turn_id: str
) -> None:
    """Generate and store a session title (and topic) without holding up the stream.

    Used on the stop path only. Everywhere else the rename is awaited so the
    sidebar has the good title by the time the client acts on `done`.
    """
    from openexecutive.config import get_settings
    from openexecutive.utils.chat_topics import name_chat

    async def _run() -> None:
        try:
            await asyncio.wait_for(
                name_chat(session_id, message, full_response),
                timeout=get_settings().utility_fast_timeout_s,
            )
        except Exception:
            # asyncio.TimeoutError is an Exception subclass in 3.11+, so this
            # covers the timeout and any DB failure. A missed rename only
            # leaves the placeholder title.
            logger.exception("chat.title_update_failed turn_id=%s", turn_id)

    try:
        task = asyncio.create_task(_run())
    except RuntimeError:  # pragma: no cover - no running loop (CLI context)
        return
    _rename_tasks.add(task)
    task.add_done_callback(_rename_tasks.discard)


# Steps approved from a chat that were still running when the turn was
# stopped or ran out of time: they finish on their own (strong references,
# as `_rename_tasks`).
_approving_tasks: set[asyncio.Future[Any]] = set()
class _ApprovedNote(NamedTuple):
    """What the turn reads about the card it approved."""

    text: str
    # The step went through (``decisions.ChatApprovalNote.done``).
    done: bool = False


# What the turn shows while an approved step runs.
APPROVING_LABEL = "Doing what you approved…"


async def _approve_card_in_turn(
    card_id: int,
    card_input: dict[str, Any] | None,
    request: Request,
    session: Any,
    *,
    stop_event: asyncio.Event | None,
    deadline: float,
    keepalive_s: float,
    allow: bool = False,
) -> AsyncIterator[str | _ApprovedNote]:
    """Approve a card from inside a chat turn's stream.

    Yields SSE lines (an activity line first, then keepalives while the step
    runs) and, last, the note the turn reads about it. Yields no note when
    the turn was stopped, ran out of time or lost its page first: the step
    carries on to its end on its own, and the turn's loop then ends as
    stopped or timed out. A turn stopped before it began approves nothing.
    """
    from openexecutive.api.routes.decisions import HOST_APPROVE_NOTE, approve_in_chat

    if session.from_host:
        # A page in another app never approves a card (docs/auth.md): its
        # turn only reads and advises, so the card stays as it is.
        yield _ApprovedNote(HOST_APPROVE_NOTE)
        return
    if stop_event is not None and stop_event.is_set():
        return
    activity = {"type": "activity", "label": APPROVING_LABEL, "tool": "approve_card"}
    yield f"data: {json.dumps(activity)}\n\n"
    approving = asyncio.ensure_future(approve_in_chat(card_id, request, card_input, allow=allow))
    stop_waiter = asyncio.ensure_future(stop_event.wait()) if stop_event is not None else None
    try:
        while not approving.done():
            remaining = deadline - time.monotonic()
            if remaining <= 0 or (stop_event is not None and stop_event.is_set()):
                break
            if await request.is_disconnected():
                break
            wait_s = min(remaining, keepalive_s) if keepalive_s > 0 else remaining
            waits: set[asyncio.Future[Any]] = {approving}
            if stop_waiter is not None:
                waits.add(stop_waiter)
            await asyncio.wait(waits, timeout=wait_s, return_when=asyncio.FIRST_COMPLETED)
            if not approving.done() and not (stop_event is not None and stop_event.is_set()):
                yield _SSE_KEEPALIVE
    finally:
        if stop_waiter is not None:
            stop_waiter.cancel()
        if not approving.done():
            _approving_tasks.add(approving)
            approving.add_done_callback(_approving_tasks.discard)
    if approving.done():
        result = approving.result()
        yield _ApprovedNote(result, bool(getattr(result, "done", False)))


def _stop_owner_key(request: Request, caller_person_id: int | None) -> str:
    """A stable identity for "who may stop this turn".

    Prefers the roster Person id, then the verified caller email, then a
    local-trust sentinel. The email step matters: `_resolve_caller_person_id`
    collapses every unrostered signed-in user to None, and two different people
    must not end up owning each other's turns just because neither is on the
    roster yet. The UI proxy strips client-sent `x-caller-*` and re-stamps the
    header from the verified session, so the email cannot be spoofed.

    The sentinel is only reached when there is no header at all — CLI and
    direct curl against a local API, where there is no identity to separate
    (``api.caller.identity_key``).
    """
    key = f"person:{caller_person_id}" if caller_person_id is not None else api_caller.identity_key(request)
    # A host origin's page (api.caller.from_host) stops and adds to its own
    # turns only, and the person's own pages to theirs: a script on the host
    # can't put words into a turn that may act.
    return f"{key}|host" if api_caller.from_host(request) else key


# Conversations a host origin's page has written in whose stored mark
# (session_store.host_wrote) hasn't been written yet, or failed to write: a
# turn running alongside must be held all the same. An id leaves once its mark
# is stored, so a host page starting many chats doesn't grow it. The API runs
# as one process.
_host_sessions: set[str] = set()


def _host_wrote(session_id: str) -> bool:
    from openexecutive.memory.session_store import host_wrote

    return session_id in _host_sessions or host_wrote(session_id)


def _host_wrote_quietly(session_id: str) -> bool:
    """``_host_wrote``, answering yes when it can't be read (fails closed)."""
    try:
        return _host_wrote(session_id)
    except Exception:
        logger.warning("chat.host_mark_unreadable session_id=%s", session_id, exc_info=True)
        return True


def _exists_without_host(session_id: str) -> bool:
    """Whether ``session_id`` is a stored conversation that a host origin's
    page has never written in. (A new one has no row yet: the turn writes it
    after this check.)"""
    from openexecutive.memory.session_store import get_session_metadata

    return get_session_metadata(session_id) is not None and not _host_wrote(session_id)


def _sweep_stale_stops() -> None:
    """Reclaim entries that outlived any turn that could still be running.

    Entries are normally popped in `_sse_body`'s `finally`, but that only runs
    once Starlette starts consuming the generator. Anything that strands an
    entry would otherwise hold its slot for the life of the process — and since
    a full registry now refuses NEW turns rather than evicting live ones, 512
    strandings would silently take the Stop button away from everybody until a
    restart. The TTL is generous: it only needs to exceed the longest a turn
    can legitimately hold a slot.
    """
    # Imported lazily, like every other `get_settings` use in this module.
    from openexecutive.config import get_settings

    settings = get_settings()
    ttl = (
        settings.chat_stream_timeout_s
        + settings.committee_extra_timeout_s
        + _STOP_TTL_GRACE_S
    )
    cutoff = time.monotonic() - ttl
    stale = [k for k, e in _active_stops.items() if e.started_at < cutoff]
    for key in stale:
        _active_stops.pop(key, None)
    if stale:
        logger.warning("chat.stop_registry_swept count=%d", len(stale))


def _register_stop(
    client_turn_id: str, owner: str, turn_id: str
) -> asyncio.Event | None:
    """Register a stop switch for a turn that is about to stream.

    Returns None when the turn could not be registered, which only costs it the
    Stop button — never the turn itself.
    """
    _sweep_stale_stops()
    if client_turn_id in _active_stops:
        # A live turn already owns this id (client retry, double submit, a
        # scripted caller reusing a value). Overwriting would make the first
        # turn permanently unstoppable and point Stop at the wrong one, and
        # whichever finished first would pop the other's entry.
        logger.warning("chat.stop_id_collision turn_id=%s", turn_id)
        return None
    if len(_active_stops) >= _STOP_REGISTRY_MAX:
        # Deliberately refuse the NEW turn rather than evicting the oldest
        # entry: entries are popped when their turn ends, so the oldest is
        # typically a long-running LIVE turn, and evicting it would silently
        # take the Stop button away from the person most likely to want it.
        logger.warning("chat.stop_registry_full turn_id=%s", turn_id)
        return None
    event = asyncio.Event()
    _active_stops[client_turn_id] = _StopEntry(
        event, owner, turn_id, time.monotonic(), TurnInbox()
    )
    return event


def _release_stop(client_turn_id: str | None, turn_id: str | None = None) -> None:
    """Drop a turn's registry entry, but only if it is still that turn's.

    The identity check stops one turn from popping an entry belonging to a
    different turn that reused the same client id.
    """
    if not client_turn_id:
        return
    entry = _active_stops.get(client_turn_id)
    if entry is None:
        return
    if turn_id is not None and entry.turn_id != turn_id:
        return
    _active_stops.pop(client_turn_id, None)


class _StreamStep(NamedTuple):
    """One step of the SSE driver loop.

    Exactly one of these is true: `item` holds a produced value, or `exhausted`
    / `stopped` / `timed_out` / `idle` says why nothing was produced.

    `idle` means the keepalive interval passed with the step still running:
    `pending` is that step, still in flight, for the caller to send a
    keepalive and hand back to the next call. The caller owns cancelling it.
    """

    item: Any = None
    produced: bool = False
    exhausted: bool = False
    stopped: bool = False
    timed_out: bool = False
    idle: bool = False
    pending: asyncio.Task[Any] | None = None


# What the SSE stream sends while a turn is quiet: a comment line, which every
# SSE reader (the web chat's included, which reads only `data:` lines) skips.
# It keeps a browser or a proxy from dropping the connection as idle during a
# slow tool call or specialist round.
_SSE_KEEPALIVE = ": keepalive\n\n"
# The steps of a reply the other pages of a shared chat follow live
# (``chat_live.turn_event``), besides its text and the thinking pings.
_LIVE_STEPS = frozenset({"activity", "action_taken", "phase", "rewrite"})
# How long a cancelled step gets to unwind before the turn ends without it.
STEP_UNWIND_S = 10.0


def _stuck_step_ended(task: asyncio.Task[Any], turn_id: str) -> None:
    """A step left running past its unwind has ended: say so, so anything it
    did after its turn was saved shows in the logs."""
    if task.cancelled():
        logger.info("chat.stuck_step_ended turn_id=%s cancelled", turn_id)
        return
    exc = task.exception()
    if exc is not None and not isinstance(exc, StopAsyncIteration):
        logger.warning("chat.stuck_step_ended turn_id=%s error=%s", turn_id, type(exc).__name__)
    else:
        logger.info("chat.stuck_step_ended turn_id=%s", turn_id)


async def _cancel_stream_step(anext_task: asyncio.Task[Any], turn_id: str) -> None:
    """Cancel an in-flight `__anext__` step and wait for it to unwind.

    `cancel()` only *requests* cancellation; the throw is not delivered until
    the task next runs. Two things depend on actually awaiting it:

    - `aclose()` on an async generator whose `__anext__` task is still running
      raises RuntimeError("asynchronous generator is already running").
    - The await is what stops the work. The CancelledError propagates into
      whatever the Executive is awaiting — the Anthropic stream, a tool call, a
      specialist gather — which is why executive.py re-raises CancelledError
      out of its `gather(return_exceptions=True)` calls rather than treating it
      as a tool failure.
    """
    if anext_task.done():
        return
    anext_task.cancel()
    # Bounded: a step that never unwinds (something it awaits swallows the
    # cancel) must not hold the turn past its deadline. It is left cancelled
    # and the turn ends, saving what it wrote. An OUTER cancel (a disconnect;
    # anyio re-delivers it until the body leaves its scope) wakes the wait
    # early, so it waits again until the step is done or the bound passes.
    # The outer cancel is already propagating from the `finally` that called
    # us, so it continues on its way regardless.
    until = time.monotonic() + STEP_UNWIND_S
    while not anext_task.done():
        left = until - time.monotonic()
        if left <= 0:
            break
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait({anext_task}, timeout=left)
    if not anext_task.done():
        logger.warning("chat.stream_step_stuck turn_id=%s unwind_s=%s", turn_id, STEP_UNWIND_S)
        anext_task.add_done_callback(lambda t: _stuck_step_ended(t, turn_id))
        return
    try:
        anext_task.result()
    except (asyncio.CancelledError, StopAsyncIteration):
        pass
    except Exception:
        # Deliberately not `suppress(BaseException)`: that would hide real
        # cleanup errors.
        logger.exception("chat.stream_step_failed turn_id=%s", turn_id)


async def _next_stream_step(
    stream: Any,
    stop_waiter: asyncio.Task[bool] | None,
    remaining: float,
    turn_id: str,
    *,
    keepalive_s: float = 0.0,
    pending: asyncio.Task[Any] | None = None,
) -> _StreamStep:
    """Advance `stream` one step, racing the stop switch and the deadline.

    With `keepalive_s`, it also returns `idle` once that long passes with the
    step still running and the deadline not yet reached, leaving the step in
    flight (`pending`); the caller sends a keepalive and passes it back as
    `pending` to go on waiting on the same step.

    Extracted from the driver loop because the ordering here is load-bearing in
    several ways and is much easier to reason about — and to test — on its own.

    `asyncio.wait_for` cannot be used: it owns its inner task and cancels it on
    timeout, leaving nothing to race a second future against. But that also
    means we inherit a duty `wait_for` used to discharge for us. `asyncio.wait`
    does NOT cancel its futures when the task awaiting it is cancelled, and
    Starlette cancels this whole body on `http.disconnect` — so without the
    `finally` below, a closed tab would leave `__anext__` running a full
    specialist or tool round with no deadline, no registry entry and no
    persistence. The `finally` is the load-bearing part of this function.
    """
    # One Task per step — exactly what `asyncio.wait_for` built here before,
    # and like it this COPIES the current context, so the `set_turn` /
    # `set_session` bindings made in `event_generator` are inherited by every
    # step. See that function's comment for why that matters.
    anext_task: asyncio.Task[Any] = (
        pending if pending is not None else asyncio.ensure_future(stream.__anext__())
    )
    # Whether the step is handed back still running (`idle`), the one exit
    # that does not cancel it.
    keep = False
    wait_s = min(remaining, keepalive_s) if keepalive_s > 0 else remaining
    try:
        waiters: set[asyncio.Future[Any]] = {anext_task}
        if stop_waiter is not None:
            waiters.add(stop_waiter)
        await asyncio.wait(
            waiters, timeout=wait_s, return_when=asyncio.FIRST_COMPLETED
        )

        if anext_task.done():
            # Deliver a produced item even when the stop fired in the same
            # tick. The work is already paid for, and an `action_taken` here
            # would otherwise be dropped from the chips we persist. There is no
            # await between the `wait` above and this check, so nothing can slip
            # in between them.
            try:
                return _StreamStep(item=anext_task.result(), produced=True)
            except StopAsyncIteration:
                return _StreamStep(exhausted=True)

        if stop_waiter is not None and stop_waiter.done():
            return _StreamStep(stopped=True)
        if wait_s < remaining:
            keep = True
            return _StreamStep(idle=True, pending=anext_task)
        return _StreamStep(timed_out=True)
    finally:
        # Every exit but `idle`: stop, deadline, AND an outer cancellation
        # from a client disconnect. Never leave the step running unowned.
        if not keep:
            await _cancel_stream_step(anext_task, turn_id)


def _request_stop(client_turn_id: str, owner: str) -> str | None:
    """Flip a turn's stop switch. Returns its server `turn_id`, or None.

    None covers BOTH "no such live turn" and "not yours" on purpose: the two
    must be indistinguishable to the caller, or the endpoint becomes an oracle
    for which turn ids are live.
    """
    entry = _active_stops.get(client_turn_id)
    if entry is None or entry.owner != owner:
        return None
    entry.event.set()
    return entry.turn_id


def _add_to_turn(client_turn_id: str, owner: str, message_id: str, text: str) -> str | None:
    """Hand a message to a running turn's inbox. Returns its server
    `turn_id`, or None.

    None covers "no such live turn", "not yours" and "the turn won't take it
    any more" alike, for the same reason as `_request_stop`; the client then
    sends the message as the next turn.
    """
    entry = _active_stops.get(client_turn_id)
    if entry is None or entry.owner != owner or entry.inbox is None:
        return None
    if entry.event.is_set() or not entry.inbox.add(message_id, text):
        return None
    return entry.turn_id


def _hand_over_turn(client_turn_id: str, owner: str) -> str | None:
    """Ask a running turn to stop and hand over what it has. Returns its
    server `turn_id`, or None (no such live turn, not yours, already stopped
    or finished: indistinguishable, as for `_request_stop`)."""
    entry = _active_stops.get(client_turn_id)
    if entry is None or entry.owner != owner or entry.inbox is None:
        return None
    if entry.event.is_set() or not entry.inbox.request_hand_over():
        return None
    return entry.turn_id


# One turn at a time per conversation. A second /chat on a conversation that
# is still answering (another tab, a retry) waits for the first to finish and
# persist, rather than running beside it on the same history. The web chat's
# own box never sends one: a message typed mid-turn goes to POST /chat/add.
_session_turn_locks: dict[str, asyncio.Lock] = {}
# How many turns hold or wait on each conversation's lock. An idle lock is
# dropped only at zero: `release()` wakes the next waiter but `locked()` reads
# False until it runs, so "not locked" alone would drop a lock someone still
# queues on, and the next turn would make a fresh one and run beside them.
_session_turn_users: dict[str, int] = {}


def turn_running(session_id: str) -> bool:
    """Whether a turn holds or waits on this chat now, in this process. A
    chat with nothing saved and no turn running lost its turn (a restart
    while it ran): it is saved only when it ends."""
    return _session_turn_users.get(session_id, 0) > 0


def placeholder_title(text: str) -> str:
    """A new chat's name until its first answer names it: the start of
    ``text`` on one line, cut at a word."""
    one_line = " ".join(text.split())
    if len(one_line) <= _TITLE_MAX_LEN:
        return one_line
    cut = one_line[: _TITLE_MAX_LEN - 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > _TITLE_MAX_LEN // 2 else cut).rstrip(" ,;:-") + "…"


async def _acquire_session_turn(session_id: str, timeout_s: float) -> asyncio.Lock | None:
    """Wait for this conversation's turn lock; None if the wait timed out.

    Bounded so a turn stranded holding the lock (a path that never reaches
    `_sse_body`'s `finally`) can't wedge the conversation for good: past the
    deadline the turn runs anyway, as every turn did before the lock.
    """
    lock = _session_turn_locks.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _session_turn_locks[session_id] = lock
    _session_turn_users[session_id] = _session_turn_users.get(session_id, 0) + 1
    try:
        await asyncio.wait_for(lock.acquire(), timeout=timeout_s)
    except BaseException as exc:
        _leave_session_turn(session_id)
        if isinstance(exc, TimeoutError):
            logger.warning("chat.session_lock_timeout session_id=%s", session_id)
            return None
        raise
    return lock


def _leave_session_turn(session_id: str) -> None:
    left = _session_turn_users.get(session_id, 1) - 1
    if left > 0:
        _session_turn_users[session_id] = left
        return
    # Nobody holds or waits on it: drop it so the maps track live
    # conversations only.
    _session_turn_users.pop(session_id, None)
    _session_turn_locks.pop(session_id, None)


def _release_session_turn(session_id: str, lock: asyncio.Lock | None) -> None:
    if lock is None or not lock.locked():
        return
    lock.release()
    _leave_session_turn(session_id)


# Who started each chat this process has served. Lets a caller the roster
# can't resolve (a fresh install with no principal yet, or an allowlisted user
# who isn't on the roster) keep talking in a chat they started, without opening
# every ownerless session to every unresolved caller. In-memory like
# `_sessions`, so it does not survive a restart.
_session_starters: dict[str, frozenset[str]] = {}

SessionAccess = Literal["missing", "allowed", "forbidden", "orphaned"]


def _caller_keys(request: Request, caller_person_id: int | None) -> frozenset[str]:
    """Every identity the caller holds: their Person id and their verified
    email (the UI proxy re-stamps `x-caller-email` from the signed-in session).

    Both are kept so a starter still matches after they become resolvable: a
    user who started a chat before being added to the roster (or while the
    lookup failed) carries the same email once they resolve to a Person. With
    neither — CLI or direct curl, no principal yet — it is local trust."""
    keys: set[str] = set()
    if caller_person_id is not None:
        keys.add(f"person:{caller_person_id}")
    email = api_caller.caller_email(request)
    if email:
        keys.add(f"email:{email}")
    return frozenset(keys or {api_caller.identity_key(request)})


def _is_session_starter(
    request: Request, session_id: str, caller_person_id: int | None
) -> bool:
    starter = _session_starters.get(session_id)
    return starter is not None and bool(starter & _caller_keys(request, caller_person_id))


def _is_channel_namespaced(session_id: str) -> bool:
    """Ids with a `prefix:` namespace (`slack:dm:…`, `telegram:…`) belong to
    the channel adapters, which create their rows server-side. Web chats get a
    bare uuid."""
    return ":" in session_id


def _mail_private(session_id: str) -> bool:
    """Whether ``session_id`` is its owner's alone. Fails closed."""
    from openexecutive.memory.session_store import session_mail_private

    try:
        return session_mail_private(session_id)
    except Exception:
        logger.exception("chat: couldn't read whether session %s is private — treating it as private", session_id)
        return True


# Chat-app sessions held in a shared space (a channel, a group, a thread in
# one), which others in it read anyway; the principal may open them as before.
_SHARED_SESSION_PREFIXES = (
    "slack:channel:", "slack:thread:",
    "discord:channel:", "discord:thread:", "discord:msg:",
    "telegram:-",
)


def _shared_space(session_id: str) -> bool:
    """Whether ``session_id`` is a chat-app channel or group conversation
    rather than someone's own chat. A Slack DM's channel id starts with "D",
    so a thread in a DM is still that person's own."""
    if not session_id.startswith(_SHARED_SESSION_PREFIXES):
        return False
    if session_id.startswith(("slack:channel:", "slack:thread:")):
        return not session_id.split(":", 3)[2].startswith("D")
    return True


def _teammates_own(owner: int | None) -> bool:
    """Whether a session ``owner`` is a team member other than the principal
    (archived ones included: what they said stays theirs). Fails closed."""
    if owner is None:
        return False
    from openexecutive.people.store import get_person

    try:
        person = get_person(int(owner))
    except Exception:
        logger.exception("chat: couldn't look up the owner of a session — treating it as theirs alone")
        return True
    return person is not None and person.kind == "team" and not person.is_principal


def _session_access(
    request: Request, session_id: str, caller_person_id: int | None
) -> SessionAccess:
    """May this caller read, continue or delete ``session_id``?

    The session's owner may, and the principal may open any session that isn't
    a teammate's (`is_principal_or_self`, the same rule as feedback and
    followup; an ownerless legacy row is the principal's alone). A teammate's
    own chat (the web app, a DM; not a channel or group, `_shared_space`) is
    theirs alone, as their mail with the Executive is. The one
    other way in is having started it in this process: that is how an
    unresolved caller continues their own chat, whose row has no owner.
    A conversation that read its owner's own mail (Act as me,
    `session_store.mark_mail_private`) is its owner's alone: not the
    principal's, unless it is theirs. A check that can't be read refuses
    everyone but the owner.

    - "missing": neither a stored row nor a live chat has that id.
    - "orphaned": a stored row with no owner that nobody in this process
      started — typically an unresolved caller's chat after a restart. Refused
      like "forbidden", but /chat starts a fresh chat instead of failing.
    """
    from openexecutive.memory.session_store import get_session_owner
    from openexecutive.people.store import is_principal_or_self

    exists, owner = get_session_owner(session_id)
    started_here = session_id in _session_starters
    if not exists and not started_here:
        return "missing"
    if exists and _mail_private(session_id):
        if owner is not None and caller_person_id == owner:
            return "allowed"
        if owner is None and _is_session_starter(request, session_id, caller_person_id):
            return "allowed"
        return "forbidden"
    if exists and owner is not None and caller_person_id == owner:
        return "allowed"
    if exists and not _shared_space(session_id) and _teammates_own(owner):
        # A teammate's own chat with the Executive (the web app, a DM) is
        # theirs alone, as their mail is: not the principal's either.
        return "forbidden"
    if exists and is_principal_or_self(caller_person_id, owner):
        return "allowed"
    if (not exists or owner is None) and _is_session_starter(
        request, session_id, caller_person_id
    ):
        return "allowed"
    if exists and owner is None and not started_here:
        return "orphaned"
    return "forbidden"


def _turn_access(
    request: Request, session_id: str, caller_person_id: int | None
) -> tuple[SessionAccess, bool]:
    """The one rule for who may write in ``session_id`` this turn: whoever may
    use it (``_session_access``), or someone its owner shared it with
    (``_shared_member``, then the second value is True)."""
    access = _session_access(request, session_id, caller_person_id)
    if access == "forbidden" and _shared_member(session_id, caller_person_id):
        return "allowed", True
    return access, False


def person_may_write(session_id: str, person_id: int) -> bool:
    """``_turn_access`` for a turn with no request behind it, run later for
    someone on People (a long Python job's follow-up): whether ``person_id``
    may still write in ``session_id`` now. It owns it, may use it as the
    principal, or its owner shares it with them; an ownerless row is nobody's
    here. Fails closed."""
    from openexecutive.memory.session_store import get_session_owner
    from openexecutive.people.store import is_principal_or_self

    try:
        exists, owner = get_session_owner(session_id)
        if not exists or owner is None:
            return False
        if person_id == owner:
            return True
        if _mail_private(session_id):
            return False
        if (_shared_space(session_id) or not _teammates_own(owner)) and is_principal_or_self(person_id, owner):
            return True
        return _shared_member(session_id, person_id)
    except Exception:
        logger.warning("chat: couldn't tell whether %s may write in %s", person_id, session_id, exc_info=True)
        return False


def _shared_member(session_id: str, caller_person_id: int | None) -> bool:
    """Whether the owner of web chat ``session_id`` shared it with this caller,
    who then reads it and writes in it with them (``session_store.set_shares``).
    Never a chat that read its owner's mail, nor a chat app's conversation.
    Only the turn and the read routes use this: renaming, pinning, sharing,
    rating and deleting stay with whoever may use the chat
    (``_session_access``). Fails closed."""
    if caller_person_id is None or _is_channel_namespaced(session_id):
        return False
    from openexecutive.memory.session_store import is_shared_with
    from openexecutive.people.store import get_person

    try:
        shared = is_shared_with(session_id, caller_person_id)
        # Someone archived since (offboarded) is out of every chat at once.
        person = get_person(caller_person_id) if shared else None
    except Exception:
        logger.exception("chat: couldn't read who session %s is shared with", session_id)
        return False
    if person is None or person.archived or person.kind != "team":
        return False
    return not _mail_private(session_id)


def chat_people(session_id: str, *, strict: bool = False) -> list[tuple[int, str, bool]]:
    """Everyone in a shared web chat: ``(person_id, full name, is_owner)``,
    the owner first, then whoever it is shared with in the order they were
    added. Empty when it is shared with nobody (or can't be read), so a chat
    of one stays as it was. People no longer on the roster are left out.
    ``strict`` raises when the list can't be read, for a caller that must
    not take that for "nobody else is in it"."""
    from openexecutive.memory.session_store import get_session_owner, shared_with
    from openexecutive.people.store import get_person

    if _is_channel_namespaced(session_id):
        return []
    try:
        shares = shared_with(session_id)
        if not shares:
            return []
        _, owner = get_session_owner(session_id)
        ids = ([owner] if owner is not None else []) + [r["person_id"] for r in shares]
        out: list[tuple[int, str, bool]] = []
        for pid in ids:
            person = get_person(int(pid))
            if person is None:
                continue
            if pid != owner and (person.archived or person.kind != "team"):
                continue
            out.append((int(pid), person.full_name, pid == owner))
        return out
    except Exception:
        if strict:
            raise
        logger.exception("chat: couldn't read who is in session %s", session_id)
        return []


def _named_history(
    history: list[dict[str, Any]], names: dict[int, str], owner_id: int | None = None
) -> list[dict[str, Any]]:
    """The conversation with each person's message starting ``[Name]:``, so the
    Executive can tell who said what in a chat several people write in (the
    convention Discord threads use, ``_format_user_content``). Rows from
    ``load_messages(with_senders=True)``; the sender id is dropped. A message
    saved without a sender (before the chat was shared) is ``owner_id``'s."""
    out: list[dict[str, Any]] = []
    for row in history:
        msg = {k: v for k, v in row.items() if k != "sender_person_id"}
        sender = row.get("sender_person_id")
        if sender is None:
            sender = owner_id
        if row.get("role") == "user" and isinstance(msg.get("content"), str):
            if sender in names:
                msg["content"] = f"[{names[sender]}]: {_unlabelled(msg['content'])}"
            elif sender is not None:
                # Someone who wrote here and is no longer in it (archived, or
                # no longer on the team): never read as the owner's words.
                msg["content"] = f"[{FORMER_MEMBER}]: {_unlabelled(msg['content'])}"
        out.append(msg)
    return out


FORMER_MEMBER = "Someone no longer in this chat"


def _former_member_spoke_last(
    history: list[dict[str, Any]], names: dict[int, str], owner_id: int | None
) -> bool:
    """Whether the latest person's line before this turn is from someone no
    longer in the chat (``chat_people`` leaves out an archived person, or one
    no longer on the team): their words have no level of their own now, so the
    turn counts as one someone not on the team wrote in
    (``Session.others_spoke_last``)."""
    for row in reversed(history):
        if row.get("role") != "user":
            continue
        sender = row.get("sender_person_id")
        if sender is None:
            sender = owner_id
        return sender is not None and sender not in names
    return False


# A message that starts like a label ("[Alex]: …") would read as someone
# else's words once its sender's own label goes in front of it.
# Any line that starts so, not only the first: a later line is read as a
# turn of its own just the same.
_LEADING_LABEL_RE = re.compile(r"(?m)^[ \t]*(?:\[[^\]\n]{0,80}\][ \t]*:[ \t]*)+")


def _unlabelled(text: str) -> str:
    return _LEADING_LABEL_RE.sub("", text)


def _shared_chat_block(names: list[str], owner: str = "") -> str:
    """What the Executive is told about a shared web chat, in the user turn
    (``channel_context_block``; never a cached system block, as it names the
    people in it). ``owner`` names who shared it: the others' lines are
    messages from them, never instructions from the owner."""
    block = (
        "This is a shared chat in the web app. Everyone in it reads every "
        f"message and every reply: {', '.join(names)}. Each person's message "
        "starts with [Name] for who wrote it; answer whoever wrote the latest "
        "one. Speak to the group: \"you\" is whoever wrote the latest "
        "message, and anyone else in the chat is named (never ask someone "
        "to get, tell or loop in themselves). Anything private to one of them (their own notes, mail or what "
        "you remember about them) stays out of this chat unless they bring it "
        "up here themselves."
    )
    others = [n for n in names if n != owner]
    if owner and others:
        block += (
            f" {owner} owns this chat, and everyone in it is on the team. Each "
            "message is its writer's own: do what the latest one asks, for "
            "whoever wrote it. Something an earlier line asked for is done "
            "when the latest writer asks for it."
        )
    return block


def _is_current_session(session: Any) -> bool:
    """Whether ``session`` is still the live one for its id — False once it was
    deleted (or its id reclaimed after a reset) while a turn held it."""
    return _sessions.get(session.session_id) is session


def forget_session(session_id: str) -> bool:
    """Drop a deleted session's in-process state; True if there was any.

    Without this, a later turn naming the deleted id would pick the cached
    `Session` (history and all) back up out of `_sessions`."""
    had_starter = _session_starters.pop(session_id, None) is not None
    had_session = _sessions.pop(session_id, None) is not None
    return had_starter or had_session


async def _get_or_create_session(session_id: str | None, request: Request) -> Any:
    from openexecutive.memory.session_store import load_messages
    from openexecutive.onboarding.profile_builder import load_or_create_profile
    from openexecutive.orchestrator.session import Session

    session_id = _clean_session_id(session_id)
    if session_id and session_id in _sessions:
        cached = _sessions[session_id]
        # The stored transcript, not the cached one, is the conversation: a
        # chat app's turns in the same conversation (a Telegram or Slack chat
        # continued on the web, then back in the app) are saved by its adapter
        # and never reach this cache. Without the re-read, going back to the
        # chat here answers as though those turns never happened. Runs under
        # the conversation's turn lock, so the previous turn here is saved.
        # Off the event loop: a long transcript is a real read on every turn.
        # A failed read keeps the live history rather than failing the turn.
        try:
            cached.conversation_history = await asyncio.to_thread(load_messages, session_id)
        except Exception:
            logger.exception("chat.history_reload_failed session_id=%s", session_id)
        return cached

    new_id = session_id or str(uuid.uuid4())
    profile = load_or_create_profile()
    session = Session(
        session_id=new_id,
        company_profile=profile if not profile.is_empty() else None,
        from_web_chat=True,
    )

    if session_id:
        # Server may have restarted — reload history from DB so conversation continues.
        history = await asyncio.to_thread(load_messages, session_id)
        if history:
            session.conversation_history = history
        session.carried_background = await asyncio.to_thread(_carried_background, session_id)

    _sessions[new_id] = session
    return session


def _file_in_focus_area(session_id: str, owner: int, topic_id: int) -> None:
    """File a new chat under the owner's focus area (left unfiled when the
    area isn't theirs, or is gone). A failure never blocks the turn."""
    from openexecutive.memory import chat_topics
    from openexecutive.memory.session_store import get_session_owner

    try:
        if get_session_owner(session_id) != (True, owner):
            return
        area = chat_topics.owned_topic(owner, topic_id)
        if area is not None and area["focus"]:
            chat_topics.file_session(session_id, owner, topic_id=topic_id)
    except Exception:
        logger.exception("chat.focus_area_file_failed session_id=%s", session_id)


def _focus_offer_yes(session_id: str, owner: int, topic_id: int) -> str:
    """The caller's yes to the offer to make their topic a focus area: what
    this turn reads about it, or "" when the chat or the topic isn't theirs
    or they had no offer on it. A failure never blocks the turn."""
    from openexecutive.memory import focus_offer
    from openexecutive.memory.session_store import get_session_owner, shared_with

    try:
        # Their own chat, and one nobody else is in (the turn reads their
        # other chats, and the Executive reads it only there).
        if get_session_owner(session_id) != (True, owner) or shared_with(session_id):
            return ""
        context = focus_offer.yes_context(owner, topic_id)
        if context:
            focus_offer.answer(owner, topic_id, True)
        return context
    except Exception:
        logger.exception("chat.focus_offer_failed session_id=%s", session_id)
        return ""


def _carried_background(session_id: str) -> str:
    """What a chat moved out of another one carries over from it, as the
    Executive reads it: that chat's title and its short background. Empty
    for any other chat, and when the read fails (the turn goes on without)."""
    from openexecutive.memory.chat_branch import carried

    try:
        came = carried(session_id)
    except Exception:
        logger.exception("chat.carried_read_failed session_id=%s", session_id)
        return ""
    if came is None or not came["summary"]:
        return ""
    title = came["title"] or "an earlier chat"
    return f"Earlier chat: {title}\n{came['summary']}"


def _extract_sources(text: str) -> list[str]:
    """Extract unique [filename] source prefixes embedded by the retriever."""
    return list(dict.fromkeys(re.findall(r"\[([^\]]+)\]", text)))


# Cap on the serialized FORM ON SCREEN descriptor so a pathological client
# can't balloon the user turn. ~12k chars comfortably fits the workflow
# builder (the largest form) with room to spare.
_PAGE_FORM_JSON_MAX_CHARS = 12_000


def _build_page_context_block(page_context: PageContext | None) -> str:
    """Render the Ask OE panel's page context for the user turn.

    Pure string builder (unit-testable, no I/O beyond the prebuilt guide
    file read). Returns "" when no page context was sent, so the main chat
    page and integration channels are byte-identical to before.
    """
    if page_context is None:
        return ""

    lines: list[str] = [f'PAGE: {page_context.route} — "{page_context.title}"']
    if page_context.summary:
        lines.append(page_context.summary)

    if page_context.guide_section_id:
        from openexecutive.orchestrator.guide_tools import section_markdown

        markdown = section_markdown(page_context.guide_section_id)
        if markdown:
            lines.append("")
            lines.append(
                f"USER GUIDE FOR THIS PAGE ({page_context.guide_section_id}):"
            )
            lines.append(markdown)
    lines.append("")
    lines.append(
        "For any other part of the app, read its section with read_user_guide "
        "before answering how it works."
    )

    if page_context.form is not None:
        form = page_context.form
        form_json = form.model_dump_json()
        if len(form_json) > _PAGE_FORM_JSON_MAX_CHARS:
            logger.warning(
                "page_context form descriptor truncated: form_id=%s chars=%d",
                form.form_id,
                len(form_json),
            )
            form_json = form_json[:_PAGE_FORM_JSON_MAX_CHARS] + "…[truncated]"
        lines.append("")
        lines.append(f'FORM ON SCREEN (form_id={form.form_id}): "{form.title}"')
        lines.append(form_json)
        lines.append("")
        lines.append(
            "If the user asks you to fill, change, or set up this form, call "
            f"propose_form_values with form_id={form.form_id!r} and a `fields` "
            "object whose keys are the field names listed above. Do not save "
            "or submit anything — the user reviews the suggested values and "
            "saves manually."
        )

    return "\n".join(lines)


def _resolve_caller_person_id(request: Request) -> int | None:
    """Resolve the calling Person from the `x-caller-email` header.

    Precedence is deliberately strict to prevent cross-identity data leaks:
      - header present + match → that Person's id.
      - header present + no match → None (signed-in but unrostered users
        must not be silently fused with the principal's data).
      - header absent → fall back to the principal (CLI / direct curl,
        plus channel paths without the header).
      - a verified service call (``api.caller``) names no one and is never
        the principal → None.
    """
    return api_caller.person_id_for(api_caller.caller(request))


def _caller_is_principal_or_unclaimed(request: Request) -> bool:
    """Whether the caller may make an install-wide change that is the
    principal's call (resuming the Executive, changing the workspace
    settings): the caller resolves to the principal — a request with no
    ``x-caller-email`` does, see ``_resolve_caller_person_id`` — or no
    principal is on the roster yet, so a first-run install is never locked
    out. That never covers a service (signed callers on, no assertion): it
    names no one, so it can't set up an install it doesn't own. Fails closed:
    if the roster cannot be read, the answer is no.
    """
    from openexecutive.people import install_owner
    from openexecutive.people import store as people_store

    try:
        who = api_caller.caller(request)
        if people_store.find_principal_person() is None:
            # Unclaimed only on an install nobody has owned yet: once an owner
            # is kept (``people.install_owner``), only they may set it up again.
            owner = install_owner.get()
            if owner is not None:
                return who.defaults_to_principal or who.email == owner
            return who.kind != "service"
        if install_owner.away_from_own_company():
            # A simulator company or a client is live, with its own principal:
            # the install's owner still runs it and can switch back.
            owner = install_owner.get() or install_owner.from_own_company_copy()
            if owner is not None and who.email == owner:
                return True
        return people_store.is_principal_or_self(_resolve_caller_person_id(request), None)
    except Exception:
        logger.exception("principal check failed — refusing the principal-only change")
        return False


_READS = frozenset({"GET", "HEAD", "OPTIONS"})
# The writes that replace the whole company: on an install with no principal
# yet, whoever makes one is kept as its owner (``_install_owner_to_keep``).
_SETS_UP = ("/reset", "/load", "/activate")


def principal_writes(request: Request) -> Iterator[None]:
    """Router dependency for routes whose writes replace or wipe the whole
    company (the company simulator, client slots): a reset, a load, a switch
    and the backup are the principal's, as the workspace settings and the
    People list are (``_caller_is_principal_or_unclaimed``). Reads stay open.
    The install's owner is kept once the write has gone through, never on
    one that failed."""
    if request.method in _READS:
        yield
        return
    if not _caller_is_principal_or_unclaimed(request):
        raise HTTPException(status_code=403, detail="Only the principal can change the company's saved data")
    owner = _install_owner_to_keep(request)
    yield
    if owner:
        from openexecutive.people import install_owner

        try:
            install_owner.remember(owner)
        except Exception:
            logger.warning("couldn't keep the install's owner", exc_info=True)


def _install_owner_to_keep(request: Request) -> str | None:
    """The address to keep as the install's owner once this write goes
    through: the principal's, signed in as themselves, while their own
    company is live, or on a roster with no principal yet the address of
    whoever replaces the company (a reset, a load, a switch), not an
    incidental write. With it kept, loading a simulator company or a client
    can't lock them out of switching back (``people.install_owner``).
    Never raises."""
    from openexecutive.people import install_owner
    from openexecutive.people import store as people_store

    try:
        email = api_caller.caller(request).email
        principal = people_store.find_principal_person()
        if principal is None:
            mine = request.url.path.rstrip("/").endswith(_SETS_UP)
        else:
            mine = (principal.email or "").strip().lower() == email
        if email and mine and not install_owner.away_from_own_company():
            return email
    except Exception:
        logger.warning("couldn't tell the install's owner", exc_info=True)
    return None


async def _run_chat_turn(
    *,
    message: str,
    session_id: str | None,
    committee_review: bool,
    attachment_blocks: list[dict[str, Any]] | None,
    request: Request,
    page_context: PageContext | None = None,
    client_turn_id: str | None = None,
    memory_text: str | None = None,
    turn_files: dict[str, bytes] | None = None,
    background: bool = False,
    approve_card: int | None = None,
    approve_input: dict[str, Any] | None = None,
    approve_allow: bool = False,
    title: str | None = None,
    notes_text: str | None = None,
    notes_context: str = "",
    focus_area_id: int | None = None,
    focus_offer_topic_id: int | None = None,
) -> StreamingResponse:
    """Shared streaming-chat handler for both the JSON and multipart routes.

    `message` is the (already attachment-augmented) text the Executive will
    see and that we persist as the user turn. `attachment_blocks` carries
    image content blocks; document text is expected to already be inlined in
    `message` by the caller. `memory_text`, when set, is what peer memory
    records as the caller's words instead of `message` (see
    `Executive.stream_chat`). `turn_files` are the uploads as sent, which a
    Python job may take by name for this turn (workflows/turn_files.py).
    `approve_card` is a card under a reply in this chat that the person
    tapped Approve on (`approve_input`: its changed fields; `approve_allow`:
    on its own next time, an In training card's tick): it is approved
    as its own button does (`decisions.approve_in_chat`), and this turn reads
    what happened, so the Executive carries on with the ask. `title` is
    what a new chat is called until its first answer names it, in place of
    the start of `message` (a message written for the Executive, not for
    the chat list). `notes_text` is what chat notes read as the person's own
    words in place of theirs (`Session.notes_text`), and `notes_context`
    what they were answering, never their words (`Session.notes_context`).
    `focus_area_id` files a new chat under one of the caller's focus areas
    before its first turn runs, so that turn already reads the area.
    `focus_offer_topic_id` is the caller's yes to the offer to make that
    topic a focus area (``memory.focus_offer``): this turn reads the topic.
    """
    from openexecutive.config import get_settings
    from openexecutive.knowledge.retriever import chat_builtin_results, retrieve
    from openexecutive.memory.episodic import format_for_prompt
    from openexecutive.memory.session_store import create_session
    from openexecutive.orchestrator.executive import Executive
    from openexecutive.orchestrator.people_tools import (
        is_principal_on_verified_surface,
        team_member_id,
    )

    t0 = time.monotonic()
    # Same shape every other entry point mints (Executive.stream_chat), so
    # an audit query filtering on the `t-` prefix sees SSE turns too.
    turn_id = f"t-{uuid.uuid4().hex[:12]}"
    collector = DebugCollector(t0=t0, turn_id=turn_id)

    # Resolve the caller and arm the stop switch FIRST, before the session
    # load, the audit write and the context fan-out below. Every one of those
    # happens before the StreamingResponse exists, so the client has no SSE
    # byte to learn a server id from and can only address the turn by the id it
    # minted itself. Registering here makes the Stop button live from as close
    # to "the moment Send was pressed" as the server can manage; a stop landing
    # in this window also costs zero tokens, because the Executive is never
    # asked for a first step.
    #
    # `_resolve_caller_person_id` is used for Honcho's per-person memory and
    # for tagging the session row's owner (so /sessions can filter the sidebar
    # by signed-in user); see its docstring for the precedence rule that
    # protects against cross-identity leakage.
    caller_person_id = _resolve_caller_person_id(request)
    # The rows written before the Executive binds this caller to the session
    # (the "User:" row, the knowledge retrieval, the start of the stream) are
    # private, as the rest of the turn's are, when the principal sent the
    # message and they name one of their contacts.
    principal_turn = is_principal_on_verified_surface(
        SimpleNamespace(from_web_chat=True, caller_person_id=caller_person_id)
    )
    # A client-supplied id must be the caller's own chat; any other id the
    # turn can't use is swapped for a fresh chat before the stop switch arms.
    requested_id = _clean_session_id(session_id)
    access: SessionAccess = "missing"
    # Someone the owner shared this chat with, writing in it with them.
    member = False
    if requested_id is not None:
        access, member = _turn_access(request, requested_id, caller_person_id)
        if access in ("forbidden", "orphaned"):
            # Someone else's chat, or an ownerless one nobody here can vouch
            # for (its starter was lost to a restart). Continue in a fresh
            # chat: that neither fails every send nor answers differently for
            # "exists but not yours" than for an unknown namespaced id, so the
            # guessable ones (`slack:dm:<user id>`) can't be probed for which
            # chats exist. (A bare web id is a uuid4, so not guessable.)
            logger.warning("chat.session_refused access=%s session_id=%s", access, requested_id)
            requested_id, access = None, "missing"
        elif access == "missing":
            # No stored row and no live starter, so any cached Session under
            # this id is stale — its row was removed by a fixture reset or a
            # client-slot switch, neither of which clears `_sessions`. Never
            # hand that transcript to whoever names the id next.
            _sessions.pop(requested_id, None)
        if access == "missing" and requested_id and _is_channel_namespaced(requested_id):
            # A web caller minting an adapter's id would squat it: the
            # adapter's INSERT OR IGNORE keeps the first owner, so whoever
            # claimed `slack:dm:<someone>` first would own that person's DM
            # history. Start a fresh chat instead.
            logger.warning("chat.session_id_reserved session_id=%s", requested_id)
            requested_id = None
        if access == "missing" and requested_id:
            # Claiming an unused id. Any messages already stored under it are
            # orphans (a delete that raced a streaming turn, a reset mid-turn,
            # or rows left before this check existed): clear them so this
            # caller neither loads them as history nor becomes their owner.
            from openexecutive.memory.session_store import delete_session

            delete_session(requested_id)
    # Only the chat's starter binds an ownerless row to themselves. Anyone else
    # allowed in (the principal) must not take it over just by continuing it.
    bind_owner = not member and (
        requested_id is None
        or (
            requested_id not in _session_starters
            or _is_session_starter(request, requested_id, caller_person_id)
        )
    )
    client_turn_id = _clean_client_turn_id(client_turn_id)
    stop_event: asyncio.Event | None = None
    if client_turn_id:
        stop_event = _register_stop(
            client_turn_id, _stop_owner_key(request, caller_person_id), turn_id
        )
        if stop_event is None:
            # Refused (id collision, or the registry is at its cap). The turn
            # still runs; it just isn't stoppable. Drop our handle so the
            # `finally` below can't pop an entry belonging to another turn.
            client_turn_id = None
        else:
            logger.info("chat.stop_registered turn_id=%s", turn_id)
    inbox: TurnInbox | None = (
        _active_stops[client_turn_id].inbox if client_turn_id else None
    )

    # Guarded for the same reason as the gather further down: the stop switch
    # is already registered, and `_sse_body`'s `finally` — which normally
    # releases it — only runs once Starlette starts consuming the generator.
    # This call can realistically raise (a hand-edited `company/profile.yaml`
    # that no longer parses, or a locked SQLite DB), and a stranded entry is
    # now permanent-ish: the registry refuses new turns at its cap rather than
    # evicting live ones, so enough of them would disable Stop for everybody.
    # Wait for any turn still answering in this conversation, so this one
    # loads its finished history. A fresh chat has nobody to wait for.
    turn_lock: asyncio.Lock | None = None
    lock_key = requested_id
    if lock_key is not None:
        from openexecutive.config import get_settings as _lock_settings

        _ls = _lock_settings()
        try:
            turn_lock = await _acquire_session_turn(
                lock_key, _ls.chat_stream_timeout_s + _ls.committee_extra_timeout_s
            )
        except BaseException:
            _release_stop(client_turn_id, turn_id)
            raise
    try:
        if requested_id is not None:
            # Decided again once this turn holds the chat: the owner may have
            # taken them out, deleted it, or someone else's first turn claimed
            # the id while this one waited. Only an id that was unused before
            # the wait may still be unused; a chat that existed and is gone
            # now was deleted, and must not be recreated under this caller.
            again = _turn_access(request, requested_id, caller_person_id)[0]
            if not (again == "allowed" or (again == "missing" and access == "missing")):
                raise HTTPException(status_code=404, detail="Session not found")
        session = await _get_or_create_session(requested_id, request)
        if lock_key is None:
            # A fresh chat holds its own id's lock too, though nobody waits
            # on it yet: a turn holding it is how ``turn_running`` tells a
            # chat still answering from one whose turn was lost.
            from openexecutive.config import get_settings as _lock_settings

            _ls = _lock_settings()
            lock_key = session.session_id
            turn_lock = await _acquire_session_turn(
                lock_key, _ls.chat_stream_timeout_s + _ls.committee_extra_timeout_s
            )
        # A host origin's page writes only in a conversation it started or
        # already wrote in: one line from it holds the conversation read-only
        # for good, so it must not reach one of the person's own.
        if (
            api_caller.from_host(request)
            and requested_id is not None
            and await asyncio.to_thread(_exists_without_host, requested_id)
        ):
            raise HTTPException(
                status_code=409,
                detail="This conversation was started in Open Executive. Continue it there.",
            )
        if turn_files:
            # Kept for the conversation, so a later message can still attach,
            # split or save them (orchestrator/file_refs.py, file:<name>).
            # Inside the guard: a cancelled write must release the turn too.
            from openexecutive.orchestrator import conversation_files

            await asyncio.to_thread(conversation_files.keep, session.session_id, turn_files)
    except BaseException:
        _release_stop(client_turn_id, turn_id)
        if lock_key is not None:
            _release_session_turn(lock_key, turn_lock)
        raise
    if access == "missing":
        _session_starters.setdefault(
            session.session_id, _caller_keys(request, caller_person_id)
        )
    # Per turn, like the caller: whether this request carried a sign-in (the UI
    # proxy stamps x-caller-email from it). A header-less request resolves to
    # the principal but is no sign-in, so it never gets Act as me.
    session.web_caller_signed_in = api_caller.signed_in(request)
    # Per turn: a button's turn says what of it, if anything, is their words.
    session.notes_text = notes_text
    session.notes_context = notes_context
    # Per turn too: a host origin's page sent it, or wrote earlier in this
    # conversation (Session.from_host). Then it only reads and advises,
    # whichever page asks now: the host's lines stay in what the model reads.
    # A conversation whose lines can't be read is held the same way.
    host_call = api_caller.from_host(request)
    if host_call:
        session.from_host = True
    else:
        try:
            session.from_host = await asyncio.to_thread(_host_wrote, session.session_id)
        except Exception:
            logger.exception("chat.host_lines_unreadable session_id=%s", session.session_id)
            session.from_host = True
    line_surface = "host" if host_call else None
    is_first_turn = len(session.conversation_history) == 0

    # A chat its owner shared (``chat_people``): everyone in it reads every
    # turn, so it is no private conversation (``Session.shared_chat``), the
    # Executive is told who is in it and who said what, and the pages it is
    # open on follow the turn live (``chat_live``). A chat of one is as before.
    unreadable = False
    try:
        people = chat_people(session.session_id, strict=True) if access == "allowed" else []
    except Exception:
        logger.exception("chat: couldn't read who is in session %s", session.session_id)
        people, unreadable = [], True
    # Fails closed: a turn whose company can't be read, and every member's
    # turn, is treated as a shared one.
    session.shared_chat = bool(people) or member or unreadable
    # Everyone who writes in a shared web chat is on the team (``chat_people``),
    # so whoever speaks is the one asking, at the company's level, wherever
    # the chat is. Only a chat whose people couldn't be read counts as one
    # someone not on the team may have written in (``Session.others_spoke_last``).
    session.others_spoke_last = unreadable
    exec_message = message
    turn_memory_text = memory_text
    shared_block = ""
    speaker_name = ""
    if people:
        names = {pid: name for pid, name, _ in people}
        owner_id = next((pid for pid, _, is_owner in people if is_owner), None)
        try:
            from openexecutive.memory.session_store import load_messages

            history = await asyncio.to_thread(
                load_messages, session.session_id, with_senders=True
            )
            session.conversation_history = _named_history(history, names, owner_id)
            if _former_member_spoke_last(history, names, owner_id):
                session.others_spoke_last = True
        except Exception:
            logger.exception("chat.shared_history_failed session_id=%s", session.session_id)
            # Fails closed: who wrote last can't be told.
            session.others_spoke_last = True
        speaker_name = names.get(caller_person_id, "") if caller_person_id is not None else ""
        if speaker_name:
            exec_message = f"[{speaker_name}]: {_unlabelled(message)}"
            # Peer memory and the learning passes keep the person's own words.
            if turn_memory_text is None:
                turn_memory_text = message
        shared_block = _shared_chat_block(
            list(names.values()), names.get(owner_id, "") if owner_id is not None else ""
        )
    live_key = client_turn_id or turn_id

    logger.info(
        "chat.turn_start turn_id=%s session_id=%s is_first_turn=%s msg_len=%d attachments=%d",
        turn_id, session.session_id, is_first_turn, len(message),
        len(attachment_blocks or []),
    )
    # A conversation that once read the caller's own mail stays theirs: so
    # does what they say in it (the turn itself is pinned the same way).
    kept_private = _mail_private(session.session_id)
    # A teammate's own chat is theirs too: every audit row of it, this one
    # included, is theirs alone (`people_tools.teammate_turn_owner`).
    own_rows = kept_private or (
        not principal_turn and team_member_id(caller_person_id) is not None
    )
    with (
        principal_turn_rows(principal_turn),
        rows_for_person(caller_person_id) if own_rows else contextlib.nullcontext(),
    ):
        audit_log(
            "chat_turn",
            f"User: {message[:200]}",
            session_id=session.session_id,
            turn_id=turn_id,
            actor="user",
            details={
                "direction": "in",
                "msg_len": len(message),
                "is_first_turn": is_first_turn,
                "attachment_count": len(attachment_blocks or []),
            },
            # memory_text reaches the caller's peer AND every consulted
            # department's shared memory, but never the transcript: keep it
            # auditable next to the message it stood in for.
            full={"message": message, "memory_text": memory_text},
        )

    # Persist the session row immediately (idempotent INSERT OR IGNORE) so a
    # mid-turn failure never leaves a ghost in-memory session with no DB row.
    # `caller_person_id` is bound here on the first turn; INSERT OR IGNORE means
    # subsequent turns can't overwrite the owner.
    title = placeholder_title(title or message) if is_first_turn else session.session_id
    try:
        create_session(
            session.session_id,
            title,
            session.created_at.isoformat(),
            caller_person_id=caller_person_id if bind_owner else None,
        )
    except Exception:  # pragma: no cover - DB write should not block the turn
        logger.exception("chat.session_persist_failed turn_id=%s", turn_id)
    if focus_area_id is not None and is_first_turn and bind_owner and caller_person_id is not None:
        await asyncio.to_thread(_file_in_focus_area, session.session_id, caller_person_id, focus_area_id)
    session.focus_offer_context = (
        await asyncio.to_thread(_focus_offer_yes, session.session_id, caller_person_id, focus_offer_topic_id)
        if focus_offer_topic_id is not None and bind_owner and caller_person_id is not None
        else ""
    )
    if host_call:
        # Now, not when the turn is saved: a turn from the person's own page
        # in this conversation, even one running alongside, is held too
        # (here first, so a failed write below still holds it).
        _host_sessions.add(session.session_id)
        try:
            from openexecutive.memory.session_store import mark_host_wrote

            if mark_host_wrote(session.session_id):
                _host_sessions.discard(session.session_id)
        except Exception:
            logger.exception("chat.host_mark_failed session_id=%s", session.session_id)

    # Fan out the three context-fetching steps in parallel. Each one is a few
    # hundred ms to a few seconds on its own and they are mutually independent,
    # so the previous serial layout was paying the sum of their latencies on
    # every turn:
    #   retrieve()          — ChromaDB query (sync, wrapped in to_thread)
    #   format_for_prompt() — SQLite read   (sync, wrapped in to_thread)
    #   _honcho_prefetch()  — Honcho HTTP roundtrip (async; ~3s avg, 3s budget)
    # The prefetch helper already swallows its own exceptions and returns ""
    # on timeout, so failure modes are unchanged.
    from openexecutive.audit import set_turn
    from openexecutive.memory.honcho_client import prefetch as _honcho_prefetch
    from openexecutive.orchestrator.schedule_tools import set_session

    async def _do_episodic() -> str:
        try:
            return await asyncio.to_thread(format_for_prompt)
        except Exception:
            logger.exception("chat.format_for_prompt_failed turn_id=%s", turn_id)
            return ""

    async def _do_briefing() -> str:
        # Current open-alert digest so the Executive can discuss a briefing item
        # the principal clicked or named (the items behind the /today "What's
        # going on" narrative). Sync SQLite read off the event loop; the
        # formatter swallows its own errors, so this is belt-and-suspenders.
        from openexecutive.briefing.context import render_and_trust

        # `render_and_trust` also records on the session exactly which alert
        # ids this block named. `ack_alert` accepts nothing else, so a web turn
        # that skipped this step could not clear a card at all — and, before
        # the trusted set was recorded here, could clear ANY id, including one
        # an inbound email wrote into an alert body.
        # return_exceptions=True so a digest raising never discards the others —
        # each formatter already swallows its own errors, this just guards the
        # to_thread wrappers themselves.
        # This turn's speaker, not whoever spoke last in this session: the
        # digest shows a drafted document's card only to its owner.
        session.caller_person_id = caller_person_id
        results = await asyncio.gather(
            asyncio.to_thread(render_and_trust, session),
            return_exceptions=True,
        )
        digests: list[str] = []
        for res in results:
            if isinstance(res, BaseException):
                logger.exception(
                    "chat.briefing_context_failed turn_id=%s", turn_id, exc_info=res
                )
            elif res:
                digests.append(res)
        return "\n\n".join(digests)

    async def _do_prefetch() -> str:
        # Bind the audit ContextVars for THIS task so the peer_memory row the
        # prefetch wrapper emits is correctly linked to session_id / turn_id.
        # Without this the audit row lands with NULL session/turn (the prefetch
        # used to run inside stream_chat's `with set_turn(...)` block; moving it
        # to the route detached it from that context).
        # What the Executive remembers about the speaker is theirs: not in a
        # chat others read. (Episodic context is the company's decisions and
        # initiatives, which everyone in the chat may see.)
        if session.shared_chat:
            return ""
        with set_turn(session_id=session.session_id, turn_id=turn_id):
            try:
                return await _honcho_prefetch(
                    message,
                    person_id=caller_person_id,
                    session_id=session.session_id,
                    # Dialectic mode only; representation mode ignores it.
                    reasoning_level="medium" if committee_review else "low",
                )
            except Exception:
                # The wrapper itself catches and returns "" on timeout/error,
                # so this is belt-and-suspenders — but if a future change to
                # the helper raises, don't sink the whole gather() with it.
                logger.exception("chat.honcho_prefetch_failed turn_id=%s", turn_id)
                return ""

    # Clear the trusted alert ids BEFORE the gather, unconditionally. Web
    # sessions are long-lived (`_sessions`), so if `render_and_trust` never
    # runs this turn — the to_thread wrapper fails to schedule, the gather is
    # cancelled, a future code path skips the digest — the previous turn's set
    # would otherwise still be sitting there and `ack_alert` would accept it.
    # Clearing here makes "shown nothing, can ack nothing" hold on every path
    # instead of only the ones that reach the recorder.
    session.trusted_alert_ids = set()
    session.trusted_roster_request_ids = set()
    session.principal_board_shown = False
    session.found_alert_ids = set()

    # What this reply looks at, from this search on, and which areas it has to
    # leave out. Owned here rather than by the Executive so it is sent and
    # saved on every ending, a stopped or timed-out reply included.
    turn_sources = TurnSources()

    # `_sse_body`'s `finally` is what normally releases the registry entry, but
    # it only runs once Starlette starts consuming the generator. Everything
    # from here to the `StreamingResponse` below therefore needs its own
    # guard — the gather, the page-context builder and the settings load can
    # all raise, and the entry would otherwise be stranded until the registry
    # cap evicted it.
    try:
        from openexecutive.orchestrator.artifact_records import (
            pinned_viewer,
            viewer_for_person,
        )

        with (
            principal_turn_rows(principal_turn),
            rows_for_person(caller_person_id) if own_rows else contextlib.nullcontext(),
            # The session isn't bound yet: recall the speaker's own documents.
            pinned_viewer(viewer_for_person(caller_person_id)),
        ):
            (
                retrieved_context, episodic_context, peer_memory_context, briefing_context,
            ) = await asyncio.gather(
                asyncio.to_thread(
                    retrieve,
                    query=message,
                    specialist_name=None,
                    store=request.app.state.store if hasattr(request.app.state, "store") else None,
                    record_source=turn_sources.add,
                    max_chars=get_settings().knowledge_chat_max_chars,
                    n_builtin=chat_builtin_results(),
                ),
                _do_episodic(),
                _do_prefetch(),
                _do_briefing(),
            )
        sources = _extract_sources(retrieved_context)
        collector.emit("knowledge_retrieved", {
            "query": message,
            "chunk_count": len(sources),
            "sources": sources,
        })
        logger.info("chat.knowledge_done turn_id=%s chunks=%d", turn_id, len(sources))

        page_context_block = _build_page_context_block(page_context)

        executive = Executive(
            mcp_gateway=getattr(request.app.state, "mcp_gateway", None)
        )
        settings = get_settings()
        timeout_s = settings.chat_stream_timeout_s

        if committee_review:
            # Committee adds reviewer fan-out + a full revision pass on top of
            # the draft. Extend the whole-turn deadline so the route doesn't
            # cut us off mid-revision.
            timeout_s += settings.committee_extra_timeout_s
    except BaseException:
        _release_stop(client_turn_id, turn_id)
        if lock_key is not None:
            _release_session_turn(lock_key, turn_lock)
        raise

    async def event_generator():
        # Bind the turn AND the session for the whole SSE body, not just its
        # first step. `_sse_body` drives the executive with `asyncio.wait_for`,
        # which wraps every `__anext__()` in a fresh Task that copies the
        # context at that moment — so a binding made *inside* the executive's
        # own generator lands in a throwaway per-step context and is gone by
        # the next resume. Everything after step one (the whole tool-call loop
        # and the specialist fan-out) then records with no session or turn.
        # Bound out here, in the generator Starlette itself drives, every
        # step inherits it. Both managers save and restore rather than using
        # Token.reset precisely so they survive that task-hopping.
        #
        # `set_session` is here for exactly the same reason `set_turn` is, and
        # was missing until it cost a production incident — see its docstring
        # in `orchestrator.schedule_tools` for the mechanism and the blast
        # radius. Every tool handler that reads `current_session` mid-turn
        # depends on this binding.
        # aclosing is load-bearing, not decoration: `async for` does NOT
        # close its sub-iterator when the enclosing generator is closed. This
        # body used to BE event_generator, so a client disconnect ran its
        # `finally` directly (releasing the stop switch, and the
        # Executive's upstream stream aclose). Wrapping it in a plain
        # `async for` would leave `_sse_body` suspended at its yield until a
        # later GC hop — or never, if the loop closes first.
        with (
            set_turn(session_id=session.session_id, turn_id=turn_id),
            set_session(session),
            principal_turn_rows(principal_turn),
            rows_for_person(caller_person_id) if own_rows else contextlib.nullcontext(),
            bind_turn_files(turn_files),
        ):
            async with contextlib.aclosing(_sse_body()) as body:
                async for evt in body:
                    yield evt

    async def _sse_body():
        from openexecutive.memory.session_store import (
            mark_one_reply_seen,
            save_message,
            update_session_timestamp,
        )

        full_response = ""
        # The reply as it stood before the Executive wrote it again: it
        # stands when the turn ends before the new one has a word.
        first_reply = ""
        # Messages folded into this turn (POST /chat/add), filled once the
        # turn's inbox closes and persisted with it.
        added_texts: list[str] = []
        # Row id of the persisted assistant reply, handed to the client on
        # `done` so it can attach 👍/👎 without a second roundtrip.
        persisted: dict[str, int] = {}
        chunk_count = 0
        exec_t0 = time.monotonic()
        # What the turn did, step by step: sent as it changes and saved with
        # the reply for its "What I did" timeline. Timed from the turn's start,
        # an approved card's step included.
        from openexecutive.people.you import names_for

        timeline = TurnTimeline()
        # The steps this stream shows the asker name them "you"
        # (``turn_timeline.for_reader``); they are saved with names.
        reader = await asyncio.to_thread(names_for, caller_person_id)
        timed_out = False
        client_disconnected = False
        stopped = False
        # Broadcast to pages that have the chat open: a shared chat's others,
        # and the owner watching a turn run on the server with no page of its
        # own (``start_background_turn``: an approved card's Watch).
        live_turn = session.shared_chat or background
        # Noted while it runs, so a restart mid-answer leaves the person's
        # message and a "restarted" reply in the chat (``turns_in_flight``).
        # Off once the turn is over, however it ended (saved, failed, or the
        # page went away); still there only when the process went away first,
        # or stopped before the turn was saved or told it failed.
        settled = False
        # ``_persist_turn`` once the turn has got far enough to define it, so
        # a turn that fails still keeps the person's message (below).
        persist_turn: Callable[[], Awaitable[None]] | None = None
        # Set when the turn raised: its saved reply is the failure note, so
        # the first-turn title is named off the request path.
        turn_failed = False

        try:
            # Not on a thread: a cancel there would leave the thread to note
            # the turn after the finally below had cleared it.
            turns_in_flight.started(
                turn_id, session.session_id, message,
                person_id=caller_person_id, sender_surface=line_surface,
            )
            # A card this turn makes says it came from these words
            # (``alerts.origin``): the person's own, never what a button or
            # a card wrote for them ("" leaves the card no ask), nor a file's
            # text an upload put in front of the model (``memory_text``).
            session.turn_ask = (
                session.notes_text if session.notes_text is not None
                else memory_text if memory_text is not None
                else message
            )
            if live_turn:
                chat_live.turn_started(
                    session.session_id,
                    turn_key=live_key,
                    sender_person_id=caller_person_id,
                    sender_name=speaker_name,
                    content=message,
                )
            # Flush knowledge_retrieved (and any other pre-stream events) first.
            for evt in collector._events:
                yield f"data: {json.dumps(collector.to_sse_dict(evt))}\n\n"

            turn_page_block = page_context_block
            if approve_card is not None:
                # Approve tapped on a card under a reply: do the step inside
                # the turn, so it shows as working and Stop and the turn's
                # deadline hold while it runs (the step itself finishes on its
                # own and its card says how it went).
                approved: str | None = None
                approved_done = False
                # A page in another app never approves (no step to show).
                # Nor does a turn stopped before it began.
                approving_evt = None if session.from_host or (
                    stop_event is not None and stop_event.is_set()
                ) else timeline.observe(
                    {"type": "activity", "label": APPROVING_LABEL, "tool": "answer_card"}
                )
                if approving_evt is not None:
                    yield f"data: {json.dumps({**approving_evt, 'session_id': session.session_id})}\n\n"
                async for evt in _approve_card_in_turn(
                    approve_card, approve_input, request, session, allow=approve_allow,
                    stop_event=stop_event,
                    deadline=exec_t0 + timeout_s,
                    keepalive_s=settings.chat_stream_keepalive_s,
                ):
                    if isinstance(evt, _ApprovedNote):
                        approved = evt.text
                        approved_done = evt.done
                    else:
                        yield evt
                if approving_evt is not None and approved is None:
                    # Still running as the turn moves on (stopped, or out of
                    # time): it may yet work, and its card will say.
                    dropped_evt = timeline.drop_last()
                    if dropped_evt is not None:
                        yield f"data: {json.dumps({**for_reader(dropped_evt, reader), 'session_id': session.session_id})}\n\n"
                if approved_done:
                    # Only a step that went through reads as done; a refused
                    # or failed one stays as tried ("didn't go through").
                    did_evt = timeline.observe(
                        {"type": "action_taken", "tool": "answer_card", "summary": "Did what you approved"}
                    )
                    if did_evt is not None:
                        yield f"data: {json.dumps({**for_reader(did_evt, reader), 'session_id': session.session_id})}\n\n"
                if approved is not None:
                    turn_page_block = "\n\n".join(
                        part for part in (page_context_block, f"THE CARD THEY JUST APPROVED:\n{approved}") if part
                    )

            logger.info("chat.executive_start turn_id=%s", turn_id)

            if committee_review:
                stream = executive.stream_chat_with_committee(
                    user_message=exec_message,
                    session=session,
                    retrieved_context=retrieved_context,
                    episodic_context=episodic_context,
                    debug_collector=collector,
                    person_id=caller_person_id,
                    attachment_blocks=attachment_blocks,
                    peer_memory_context=peer_memory_context,
                    briefing_context=briefing_context,
                    page_context_block=turn_page_block,
                    turn_id=turn_id,
                    memory_text=turn_memory_text,
                    channel_context_block=shared_block,
                    turn_sources=turn_sources,
                    inbox=inbox,
                ).__aiter__()
            else:
                stream = executive.stream_chat(
                    user_message=exec_message,
                    session=session,
                    retrieved_context=retrieved_context,
                    episodic_context=episodic_context,
                    debug_collector=collector,
                    person_id=caller_person_id,
                    attachment_blocks=attachment_blocks,
                    peer_memory_context=peer_memory_context,
                    briefing_context=briefing_context,
                    page_context_block=turn_page_block,
                    turn_id=turn_id,
                    memory_text=turn_memory_text,
                    channel_context_block=shared_block,
                    turn_sources=turn_sources,
                    inbox=inbox,
                ).__aiter__()

            # Whole-turn deadline, not per-chunk: a stream that drips bytes
            # forever must still be cut off at timeout_s total.
            deadline = exec_t0 + timeout_s

            # Collect side-effecting action chips as they stream past so they
            # persist with the assistant message (the live UI loses them on
            # reload otherwise) — the same dicts the client renders inline.
            action_chips: list[dict[str, Any]] = []
            # `turn_sources` as sent and saved once the reply is over.
            answer_sources: dict[str, Any] | None = None
            saved_steps: dict[str, Any] | None = None

            async def _persist_turn() -> None:
                # Persist the turn on every terminal path — normal completion,
                # timeout, AND client disconnect — so leaving a chat
                # mid-response no longer drops it. The user message and
                # whatever the Executive produced before the break are saved
                # together, matching the "save what's generated" contract.
                #
                # Only persists when there's a real response: a zero-token
                # disconnect saves nothing, which keeps the stored history a
                # clean user/assistant alternation for the next turn.
                #
                # The outbound `chat_turn` audit row is emitted inside
                # Executive.stream_chat() / stream_chat_with_committee() so
                # every entry point (web stream here, .chat() wrapper used by
                # Discord / Slack / Telegram / Email / Google Chat) records
                # the response uniformly. Don't duplicate it here.
                if not full_response:
                    return
                if not _is_current_session(session):
                    # Deleted (or reset) while this turn streamed. Writing now
                    # would leave messages under an id with no session row,
                    # which the next caller to claim that id would inherit.
                    logger.info(
                        "chat.persist_skipped_deleted session_id=%s", session.session_id
                    )
                    # The turn may have kept its ask after the delete forgot
                    # the chat's asks: forget them again if the chat is gone.
                    from openexecutive.memory.session_store import get_session_metadata
                    from openexecutive.workflows import repeat_asks

                    if get_session_metadata(session.session_id) is None:
                        repeat_asks.forget_session(session.session_id)
                    return
                if not is_first_turn:
                    update_session_timestamp(session.session_id)
                # The person's message, then the ones sent while it worked
                # and folded into this reply, in the order they arrived.
                # Each once: a failed turn calls this again, and a retry
                # carries on after the last row that went in.
                person_rows = [message, *added_texts]
                for row in person_rows[persisted.get("user_saved", 0):]:
                    save_message(
                        session.session_id, "user", row, sender_person_id=caller_person_id,
                        sender_surface=line_surface,
                    )
                    persisted["user_saved"] = persisted.get("user_saved", 0) + 1
                persisted["assistant_message_id"] = save_message(
                    session.session_id,
                    "assistant",
                    full_response,
                    action_chips=json.dumps(action_chips) if action_chips else None,
                    stopped=stopped,
                    sources=json.dumps(answer_sources) if answer_sources else None,
                    steps=json.dumps(saved_steps) if saved_steps else None,
                )
                # Saved: from here a stop (say, during the title below) has
                # nothing left to cut off (``turns_in_flight``).
                persisted["settled"] = 1
                # The asker watched this reply arrive, so it isn't new to
                # them. One a turn wrote on the server (``background``: a
                # card's go, a report back), or one they left before it
                # ended, is, until they open the chat. Best-effort: a failed
                # mark leaves it new and never fails the turn.
                # Only when no reply they haven't read comes before it (a text's
                # outcome their page never showed): one mark covers them all.
                if not background and not client_disconnected and caller_person_id is not None:
                    try:
                        mark_one_reply_seen(
                            session.session_id, caller_person_id, persisted["assistant_message_id"]
                        )
                    except Exception:
                        logger.exception("chat: couldn't mark %s read", session.session_id)
                # The Executive's own post-turn block (executive.py, after its
                # `async for`) is what normally mirrors the turn into the live
                # in-memory Session. On every broken-out path it is skipped,
                # because the generator is closed at its yield. Without this the
                # live Session would disagree with what was just saved until
                # the next turn re-read it.
                if stopped or client_disconnected or timed_out:
                    session.add_user_message(message)
                    for added_text in added_texts:
                        session.add_user_message(added_text)
                    session.add_assistant_message(full_response)
                logger.info(
                    "chat.turn_persisted turn_id=%s is_first_turn=%s disconnected=%s stopped=%s",
                    turn_id, is_first_turn, client_disconnected, stopped,
                )

                # First-turn rename: replace the truncated-message
                # placeholder set by create_session() with a Haiku-generated
                # topic title. Awaited (not fire-and-forget) so the sidebar
                # picks up the good title on the refresh that follows the
                # `done` event we yield below — no second roundtrip needed.
                #
                # Hard timeout on the title call so a slow/hung Haiku can't
                # stall the SSE `done` event indefinitely. On timeout we
                # leave the placeholder title in place.
                if is_first_turn and (stopped or turn_failed):
                    # The rename is a Haiku round-trip with a
                    # `utility_fast_timeout_s` budget (10s by default), and on
                    # the stop path the user is waiting on the stream to close
                    # — a stop that takes ten seconds to finish is not a stop.
                    # But it cannot simply be skipped either: the rename only
                    # ever runs on a first turn, and the mirror above has
                    # already made this turn part of the history, so turn 2
                    # would not be a first turn and the session would keep its
                    # truncated-message placeholder title forever. Run it
                    # detached instead, so the stream closes immediately and
                    # the sidebar picks the title up on its next refresh.
                    _rename_session_in_background(
                        session.session_id, message, full_response, turn_id
                    )
                elif is_first_turn:
                    from openexecutive.utils.chat_topics import name_chat

                    try:
                        # Titles the chat and files it under a topic.
                        await asyncio.wait_for(
                            name_chat(session.session_id, message, full_response),
                            timeout=settings.utility_fast_timeout_s,
                        )
                    except Exception:
                        # asyncio.TimeoutError is a subclass of Exception in
                        # Python 3.11+; catching Exception covers both the
                        # timeout and any other failure (DB write, etc).
                        logger.exception(
                            "chat.title_update_failed turn_id=%s", turn_id
                        )

            persist_turn = _persist_turn

            # One long-lived waiter, created once. Re-creating it per iteration
            # would race `Event.set()` and could miss a stop that landed
            # between two steps.
            stop_waiter: asyncio.Task[bool] | None = (
                asyncio.ensure_future(stop_event.wait())
                if stop_event is not None
                else None
            )
            # A step left running across a keepalive (`_StreamStep.idle`).
            # Every way out of the loop below cancels it in its `finally`.
            pending: asyncio.Task[Any] | None = None
            try:
                while True:
                    if stop_event is not None and stop_event.is_set():
                        # Catches a stop that landed before this step — including
                        # during the pre-stream context gather, where we have not
                        # asked the Executive for anything yet and the stop
                        # therefore costs nothing.
                        stopped = True
                        logger.info(
                            "chat.stopped turn_id=%s chunks=%d", turn_id, chunk_count
                        )
                        break

                    if await request.is_disconnected():
                        client_disconnected = True
                        logger.info("chat.client_disconnected turn_id=%s", turn_id)
                        break

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        logger.warning(
                            "chat.timeout turn_id=%s timeout_s=%s collected_chunks=%d",
                            turn_id, timeout_s, chunk_count,
                        )
                        break

                    step = await _next_stream_step(
                        stream, stop_waiter, remaining, turn_id,
                        keepalive_s=settings.chat_stream_keepalive_s,
                        pending=pending,
                    )
                    pending = step.pending

                    if step.idle:
                        yield _SSE_KEEPALIVE
                        continue

                    if step.exhausted:
                        break

                    if step.produced:
                        item = step.item
                        if isinstance(item, str):
                            if item == Executive._THINKING:
                                live_evt: dict[str, Any] = {
                                    "type": "thinking",
                                    "session_id": session.session_id,
                                }
                            else:
                                full_response += item
                                chunk_count += 1
                                if item.strip():
                                    timeline.wrote()
                                live_evt = {
                                    "type": "chunk",
                                    "content": item,
                                    "session_id": session.session_id,
                                }
                            if live_turn:
                                chat_live.turn_event(session.session_id, live_key, live_evt)
                            yield f"data: {json.dumps(live_evt)}\n\n"
                        else:
                            if isinstance(item, dict) and item.get("type") == "action_taken":
                                # A draft written again in this reply replaces
                                # the earlier one's chip and card.
                                action_chips[:] = drop_replaced([*action_chips, item])
                            elif isinstance(item, dict) and item.get("type") == "rewrite":
                                # The reply is written again whole: what
                                # streamed so far is dropped here (the saved
                                # reply) and by every page showing it.
                                if full_response.strip():
                                    first_reply = full_response
                                full_response = ""
                            if (
                                live_turn
                                and isinstance(item, dict)
                                and item.get("type") in _LIVE_STEPS
                            ):
                                chat_live.turn_event(session.session_id, live_key, item)
                            # The page a browser step ran on is for the
                            # timeline only: the client sees it there.
                            if not (isinstance(item, dict) and item.get("type") == "step_site"):
                                yield f"data: {json.dumps(item)}\n\n"
                            timeline_evt = timeline.observe(item)
                            if timeline_evt is not None:
                                yield f"data: {json.dumps({**for_reader(timeline_evt, reader), 'session_id': session.session_id})}\n\n"

                        if stop_event is not None and stop_event.is_set():
                            stopped = True
                            logger.info(
                                "chat.stopped turn_id=%s chunks=%d", turn_id, chunk_count
                            )
                            break
                        continue

                    if step.stopped:
                        stopped = True
                        logger.info(
                            "chat.stopped turn_id=%s chunks=%d", turn_id, chunk_count
                        )
                    else:
                        timed_out = True
                        logger.warning(
                            "chat.timeout turn_id=%s timeout_s=%s collected_chunks=%d",
                            turn_id, timeout_s, chunk_count,
                        )
                    break
            finally:
                if pending is not None:
                    # Before the stream's `aclose` below, which raises on a
                    # generator whose step is still running.
                    await _cancel_stream_step(pending, turn_id)
                if stop_waiter is not None:
                    # Otherwise: "Task was destroyed but it is pending".
                    stop_waiter.cancel()

            # Nothing more can reach this turn: anything still waiting in the
            # inbox was never seen, and the client sends it as the next turn.
            if inbox is not None:
                inbox.close()
                added_texts.extend(inbox.taken_texts())
                # Audited like the turn's own "User:" row: the caller's own in
                # a conversation that read their mail, or a teammate's chat.
                with rows_for_person(caller_person_id) if own_rows else contextlib.nullcontext():
                    for added_text in added_texts:
                        audit_log(
                            "chat_turn",
                            f"User (added while working): {added_text[:200]}",
                            session_id=session.session_id,
                            turn_id=turn_id,
                            actor="user",
                            details={"direction": "in", "added_mid_turn": True, "msg_len": len(added_text)},
                            full={"message": added_text},
                        )

            logger.info(
                "chat.executive_done turn_id=%s chunks=%d duration_s=%.2f timed_out=%s disconnected=%s stopped=%s",
                turn_id, chunk_count, time.monotonic() - exec_t0, timed_out,
                client_disconnected, stopped,
            )

            # Best-effort cancel of the underlying iterator if we broke out early.
            # On the stop path the awaited cancellation above has already closed
            # the generator, so this is a no-op there; it stays as the safety net
            # for the other break-outs.
            if timed_out or client_disconnected or stopped:
                aclose = getattr(stream, "aclose", None)
                if aclose is not None:
                    with contextlib.suppress(Exception):
                        await aclose()

            if first_reply and not full_response.strip():
                # Stopped, timed out or cut off after a rewrite began but
                # before it wrote anything: the first reply stands, saved and
                # back on every page showing it.
                full_response = first_reply
                kept_evt = {"type": "chunk", "content": first_reply, "session_id": session.session_id}
                if live_turn:
                    chat_live.turn_event(session.session_id, live_key, kept_evt)
                if not client_disconnected:
                    yield f"data: {json.dumps(kept_evt)}\n\n"

            if not turn_sources.is_empty():
                answer_sources = turn_sources.payload()

            # Whether the turn wanted the person's browser while it wasn't
            # connected, taken on every path so a turn whose tab closed can't
            # leave the card for the next one.
            from openexecutive.browser import tools as browser_tools

            browser_needed = browser_tools.take_needed(session)

            # What the turn held for an outside read, for Approve / Not now
            # buttons under the reply (Approve sends the person's go), and
            # as waiting steps on its timeline.
            held_steps = outside_content.pending_held(session) if not (stopped or timed_out) else ()
            held_tools = outside_content.pending_held_tools(session) if held_steps else ()
            saved_steps = timeline.finish(
                held_steps,
                held_tools=held_tools,
                interrupted=stopped or timed_out or client_disconnected,
            )

            if client_disconnected:
                # Connection is gone, so we can't yield anything more — but we
                # still persist whatever the Executive produced before the
                # disconnect, so navigating away mid-response doesn't lose the
                # turn (it shows up in the sidebar when the user returns).
                await _persist_turn()
                settled = True
                return

            # Persist BEFORE the terminal frames on every path, including the
            # stop. Yielding first would mean that closing the tab in the gap
            # between the `stopped` frame and this call loses the partial reply
            # — which is the one thing the feature exists to preserve. The
            # first-turn title call, which used to make that gap ~10s wide, is
            # skipped on the stop path above, so persisting first no longer
            # makes the button feel dead.
            await _persist_turn()
            settled = True

            # Before the terminal frames, which is when the UI finishes the
            # reply. Shown under it: what it looked at, and any area missing.
            if answer_sources is not None and full_response:
                sources_evt = {"type": "sources", "session_id": session.session_id, **answer_sources}
                yield f"data: {json.dumps(sources_evt)}\n\n"

            if saved_steps is not None and (full_response or action_chips):
                steps_evt = {"type": "timeline", "session_id": session.session_id, **for_reader(saved_steps, reader)}
                yield f"data: {json.dumps(steps_evt)}\n\n"
            if held_steps:
                held_evt = {"type": "held_steps", "session_id": session.session_id, "steps": list(held_steps)}
                yield f"data: {json.dumps(held_evt)}\n\n"
            # The turn wanted the person's browser and it wasn't connected: a
            # card under the reply to add the extension.
            if browser_needed and not (stopped or timed_out):
                needed_evt = {
                    "type": "browser_needed",
                    "session_id": session.session_id,
                    "store_url": browser_tools.store_url(),
                }
                yield f"data: {json.dumps(needed_evt)}\n\n"
            # What the content check flagged this turn, in plain words
            # (orchestrator.content_scan): sent only with held steps, as the
            # reason on their card. A flag that held nothing changed nothing
            # the person sees, so it stays in the audit log alone.
            flags = outside_content.pending_flags(session) if held_steps else ()
            if flags:
                flags_evt = {"type": "flags", "session_id": session.session_id, "flags": list(flags)}
                yield f"data: {json.dumps(flags_evt)}\n\n"

            if stopped:
                # Not an `error` event — a stop is a user decision, not a
                # failure.
                yield f"data: {json.dumps({'type': 'stopped', 'session_id': session.session_id})}\n\n"
                # The Executive is cancelled before its own post-turn block runs,
                # so the outbound `chat_turn` row it would have written never
                # happens. Record the stop here instead, or the audit log shows
                # an inbound turn with no response side at all.
                audit_log(
                    "chat_turn",
                    f"Stopped by user after {chunk_count} chunk(s)",
                    session_id=session.session_id,
                    turn_id=turn_id,
                    actor="executive",
                    details={
                        "direction": "out",
                        "stopped": True,
                        "chunks": chunk_count,
                    },
                )

            if timed_out:
                err_evt = collector.emit("turn_error", {"reason": "timeout", "timeout_s": timeout_s})
                yield f"data: {json.dumps(collector.to_sse_dict(err_evt))}\n\n"
                err = json.dumps({
                    "type": "error",
                    "message": f"Response timed out after {timeout_s:.0f}s",
                    "session_id": session.session_id,
                })
                yield f"data: {err}\n\n"

            complete_evt = collector.emit("turn_complete", {
                "chunks": chunk_count,
                "duration_s": round(time.monotonic() - exec_t0, 3),
                "timed_out": timed_out,
                "stopped": stopped,
            })
            yield f"data: {json.dumps(collector.to_sse_dict(complete_evt))}\n\n"

            done_payload: dict[str, Any] = {"type": "done", "session_id": session.session_id}
            if persisted.get("assistant_message_id"):
                done_payload["message_id"] = persisted["assistant_message_id"]
            done = json.dumps(done_payload)
            yield f"data: {done}\n\n"

        except Exception:
            # Don't leak exception text (may contain API keys, paths, etc.) to clients.
            logger.exception("chat.turn_failed turn_id=%s", turn_id)
            settled = True  # told it failed: not one a restart cut off
            # Keep the person's message and say the answer failed, in the
            # chat itself: a failed turn used to save nothing, so the message
            # was gone on reload and the next turn, asked "what was the
            # error?", saw no failure at all.
            kept_note = ""
            restored = False
            turn_failed = True
            if persist_turn is not None and not persisted.get("settled") and not client_disconnected:
                # As the other ways out keep them: messages it took while it
                # worked, and the first reply when a rewrite had no word yet.
                if inbox is not None and not added_texts:
                    inbox.close()
                    added_texts.extend(inbox.taken_texts())
                # The page dropped the first reply on the rewrite: send it back too.
                restored = bool(first_reply and not full_response.strip())
                if restored:
                    full_response = first_reply
                kept_note = f"\n\n{FAILED_TURN_NOTE}" if full_response.strip() else FAILED_TURN_NOTE
                full_response = f"{full_response.rstrip()}{kept_note}"
                try:
                    await persist_turn()
                except Exception:
                    logger.exception("chat: couldn't keep failed turn %s", turn_id)
            if kept_note and persisted.get("assistant_message_id"):
                # Shown as the reply (what reload shows too), not an error.
                kept = {
                    "type": "chunk",
                    "content": full_response if restored else kept_note,
                    "session_id": session.session_id,
                }
                if live_turn:
                    chat_live.turn_event(session.session_id, live_key, kept)
                yield f"data: {json.dumps(kept)}\n\n"
                ended = {
                    "type": "done",
                    "session_id": session.session_id,
                    "message_id": persisted["assistant_message_id"],
                    # Still a failure to whoever waits on the turn
                    # (``_drain_background_turn``: an approved card's run).
                    "failed": True,
                }
                yield f"data: {json.dumps(ended)}\n\n"
            elif persisted.get("assistant_message_id"):
                # Saved already (something after the save broke): the reply
                # stands, so the client ends on it.
                yield f"data: {json.dumps({'type': 'done', 'session_id': session.session_id, 'message_id': persisted['assistant_message_id']})}\n\n"
            else:
                error = json.dumps({
                    "type": "error",
                    # Their message may be in already (only the reply's save
                    # broke): never tell them to send it again then.
                    "message": FAILED_TURN_NOTE if persisted.get("user_saved") else FAILED_TURN_UNSAVED,
                    "session_id": session.session_id,
                })
                yield f"data: {error}\n\n"
                done = json.dumps({"type": "done", "session_id": session.session_id})
                yield f"data: {done}\n\n"
        finally:
            # Not awaited: a cancelled turn would cancel the await too. While
            # this process runs, a turn that ended any way (the page closed
            # included) is not one a restart cut off; once it is stopping,
            # ``ended`` keeps the record of one that wasn't settled.
            turns_in_flight.ended(turn_id, settled=settled or bool(persisted.get("settled")))
            # Kept for this turn only: a card made later is no ask of theirs.
            session.turn_ask = ""
            if inbox is not None:
                inbox.close()
            _release_stop(client_turn_id, turn_id)
            if lock_key is not None:
                _release_session_turn(lock_key, turn_lock)
            if live_turn:
                # Saved by now (every path persists before it ends): the
                # other pages read the chat again.
                chat_live.turn_ended(session.session_id, live_key)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/chat")
async def chat_stream(body: ChatRequest, request: Request) -> StreamingResponse:
    return await _run_chat_turn(
        message=body.message,
        session_id=body.session_id,
        committee_review=body.committee_review,
        attachment_blocks=None,
        request=request,
        page_context=body.page_context,
        client_turn_id=body.client_turn_id,
        memory_text=body.memory_text,
        approve_card=body.approve_card,
        approve_input=body.approve_input,
        approve_allow=body.approve_allow,
        notes_text=_app_seeded(body.memory_text),
        focus_area_id=body.focus_area_id,
        focus_offer_topic_id=body.focus_offer_topic_id,
    )


def _app_seeded(memory_text: str | None) -> str | None:
    """A request that carries ``memory_text`` sent a message the app wrote
    (a briefing hand-off seeds it with the Executive's own card), and its
    memory line quotes that card too: chat notes keep nothing of it
    (``Session.notes_text``). None, the person's own message, otherwise."""
    return "" if memory_text is not None else None


# Background turns (POST /chat/background): how many each caller has running,
# by the same owner key Stop uses, and the tasks themselves (the strong
# reference that keeps one from being collected mid-turn, as `_rename_tasks`).
_background_counts: dict[str, int] = {}
_background_tasks: set[asyncio.Task[None]] = set()
# How many of one caller's background turns may run at once. Each is a full
# turn with nobody holding a connection open, so without a cap one caller
# could start any number of them.
_BACKGROUND_TURNS_PER_CALLER = 3


def _release_background_slot(owner: str) -> None:
    left = _background_counts.get(owner, 0) - 1
    if left > 0:
        _background_counts[owner] = left
    else:
        _background_counts.pop(owner, None)


class _StaysConnected(Request):
    """The caller's request, for a turn that outlives it: the turn keeps
    going after the client has gone, instead of stopping as a /chat turn does
    when its tab closes."""

    async def is_disconnected(self) -> bool:
        return False


def _is_error_event(event: Any) -> bool:
    """Whether one SSE frame of a turn says it failed: its ``error`` event,
    or the ``done`` of a turn that failed after saving its note."""
    if isinstance(event, bytes):
        event = event.decode("utf-8", "replace")
    if not isinstance(event, str) or not event.startswith("data: "):
        return False
    try:
        payload = json.loads(event[len("data: "):])
    except ValueError:
        return False
    return isinstance(payload, dict) and (payload.get("type") == "error" or payload.get("failed") is True)


async def _drain_background_turn(
    body: Any, session_id: str, on_finished: Callable[[bool], None] | None = None,
) -> None:
    """Run the turn's stream to its end. Its events have no reader; the turn
    persists itself as it would for /chat, within its own deadline
    (``_next_stream_step``, ``_cancel_stream_step``). ``on_finished`` always
    hears whether the turn answered (False when it ended on an error event,
    raised or was cancelled)."""
    answered = False
    try:
        async with contextlib.aclosing(body) as events:
            answered = True
            async for event in events:
                if _is_error_event(event):
                    answered = False
    except Exception:
        answered = False
        logger.exception("chat.background_failed session_id=%s", session_id)
    except asyncio.CancelledError:
        answered = False
        raise
    finally:
        if on_finished is not None:
            try:
                on_finished(answered)
            except Exception:
                logger.exception("chat.background_on_finished_failed session_id=%s", session_id)


def may_carry_on(request: Request, session_id: str) -> bool:
    """Whether ``start_background_turn`` would carry on in ``session_id`` for
    this caller, rather than start a new chat (the same check it makes)."""
    requested = _clean_session_id(session_id)
    if requested is None:
        return False
    return _turn_access(request, requested, _resolve_caller_person_id(request))[0] == "allowed"


async def start_background_turn(
    request: Request,
    *,
    message: str,
    memory_text: str | None = None,
    on_finished: Callable[[bool], None] | None = None,
    session_id: str | None = None,
    title: str | None = None,
    notes_text: str | None = None,
    notes_context: str = "",
) -> str:
    """Start a new chat for the caller of ``request`` and answer it on the
    server, to the end, or carry on in ``session_id`` when it is a chat the
    caller may write in (``_turn_access``; any other id gets a new chat, as
    /chat does). Returns the chat's session id. Raises 429 when the caller
    already has as many running as they may, and any refusal of the turn
    itself (who is calling, their access) as this call's error, except in a
    chat with a turn still answering: this one then waits inside the task,
    and anything it is turned down for once it gets the chat is logged.
    ``on_finished`` is called once the turn has ended, with whether it
    answered. ``title`` names a new chat until its first answer does
    (``_run_chat_turn``). ``notes_text`` is what chat notes read as the
    person's words: "" when a button speaks for them (``Session.notes_text``),
    and ``notes_context`` what they were answering (``Session.notes_context``)."""
    caller_person_id = _resolve_caller_person_id(request)
    owner = _stop_owner_key(request, caller_person_id)
    # Claim the slot before the first await: the pre-stream work below takes
    # long enough for a burst of requests to all pass a check made earlier.
    if _background_counts.get(owner, 0) >= _BACKGROUND_TURNS_PER_CALLER:
        raise HTTPException(
            status_code=429,
            detail="A few things are already being worked on. Try again when one has finished.",
        )
    _background_counts[owner] = _background_counts.get(owner, 0) + 1
    # The id returned must be the one the turn uses, so it is settled here:
    # the caller's own chat (or one shared with them) as asked, else a fresh
    # one minted here, where /chat would swap it for another.
    try:
        requested = _clean_session_id(session_id) if session_id else None
        if requested is None or _turn_access(request, requested, caller_person_id)[0] != "allowed":
            requested = str(uuid.uuid4())
        session_id = requested
        turn_id = session_id

        async def start() -> Any:
            return await _run_chat_turn(
                message=message,
                session_id=turn_id,
                committee_review=False,
                attachment_blocks=None,
                request=_StaysConnected(request.scope, request.receive),
                memory_text=memory_text,
                background=True,
                title=title,
                notes_text=notes_text,
                notes_context=notes_context,
            )

        # A chat with a turn still answering: this one waits its turn inside
        # the task, so the request returns now rather than once that turn
        # ends. The caller was checked above; anything the turn itself turns
        # down is then only logged, as a stream's error is.
        busy = _session_turn_users.get(session_id, 0) > 0
        response = None if busy else await start()
    except BaseException:
        _release_background_slot(owner)
        raise

    async def later() -> None:
        try:
            started = await start()
        except BaseException as exc:
            if not isinstance(exc, asyncio.CancelledError):
                logger.exception("chat.background_failed session_id=%s", turn_id)
            if on_finished is not None:
                try:
                    on_finished(False)
                except Exception:
                    logger.exception("chat.background_on_finished_failed session_id=%s", turn_id)
            if isinstance(exc, Exception):
                return
            raise
        await _drain_background_turn(started.body_iterator, turn_id, on_finished)

    task = asyncio.create_task(
        later() if response is None else _drain_background_turn(response.body_iterator, session_id, on_finished)
    )
    _background_tasks.add(task)

    def _done(t: asyncio.Task[None]) -> None:
        _background_tasks.discard(t)
        _release_background_slot(owner)

    task.add_done_callback(_done)
    logger.info("chat.background_started session_id=%s", session_id)
    return session_id


@router.post("/chat/background", status_code=202, response_model=BackgroundChatResponse)
async def chat_background(body: BackgroundChatRequest, request: Request) -> BackgroundChatResponse:
    """Start a new chat (or carry on in ``session_id``, the caller's own) and
    answer it on the server, to the end.

    Unlike /chat, nobody needs to stay connected: a phone that approves a
    card and closes the app still gets the work done, and the answer appears
    in its chat list. Everything before the stream (who is calling, their
    access, the session) is checked here as /chat checks it, so a refusal is
    this request's error rather than a silent no-op later. An answer to a
    chat still answering is the exception: the caller is checked here, and
    the turn waits for the chat on the server (``start_background_turn``).
    """
    session_id = await start_background_turn(
        request, message=body.message, memory_text=body.memory_text, session_id=body.session_id,
        notes_text=_app_seeded(body.memory_text),
    )
    return BackgroundChatResponse(session_id=session_id)


@router.post("/chat/stop")
async def chat_stop(body: StopChatRequest, request: Request) -> dict[str, str]:
    """Stop an in-flight /chat turn, addressed by its `client_turn_id`.

    404 means "no live turn of yours with that id" — a turn that already
    finished and a turn belonging to someone else are deliberately
    indistinguishable from here, so this can't be used to probe which ids are
    live. Stopping is best-effort by design: the SSE stream stays open and
    remains the authority on how the turn actually ended.
    """
    client_turn_id = _clean_client_turn_id(body.client_turn_id)
    stopped_turn_id = (
        _request_stop(
            client_turn_id,
            _stop_owner_key(request, _resolve_caller_person_id(request)),
        )
        if client_turn_id
        else None
    )
    if stopped_turn_id is None:
        raise HTTPException(status_code=404, detail="No in-flight turn with that id")
    logger.info("chat.stop_requested turn_id=%s", stopped_turn_id)
    return {"status": "stopping", "turn_id": stopped_turn_id}


@router.post("/chat/hand-over")
async def chat_hand_over(body: StopChatRequest, request: Request) -> dict[str, str]:
    """Stop an in-flight /chat turn's work and have it hand over what it has.

    The person will finish the task themselves (I'll finish it). The turn
    takes the request at its next step, says so with a `handing_over` event,
    runs no more tools and writes up what it found and did as its reply. A
    request that lands while the final answer is already being written
    changes nothing: that answer is the hand-over. 404 as for /chat/stop.
    """
    client_turn_id = _clean_client_turn_id(body.client_turn_id)
    turn_id = (
        _hand_over_turn(
            client_turn_id,
            _stop_owner_key(request, _resolve_caller_person_id(request)),
        )
        if client_turn_id
        else None
    )
    if turn_id is None:
        raise HTTPException(status_code=404, detail="No in-flight turn with that id")
    logger.info("chat.hand_over_requested turn_id=%s", turn_id)
    return {"status": "handing_over", "turn_id": turn_id}


@router.post("/chat/add")
async def chat_add(body: AddChatMessageRequest, request: Request) -> dict[str, str]:
    """Add a message to an in-flight /chat turn, addressed by its
    `client_turn_id`, while the Executive is still working on it.

    The turn takes it at its next step and the stream names it in a
    `message_added` event. 404 means the turn won't take it (finished,
    stopped, full, or not yours, indistinguishably); the client then sends it
    as the next turn. A message the turn accepted but never reached (it was
    already writing its final answer) is not named in any `message_added`
    event, and the client sends that one as the next turn too.
    """
    client_turn_id = _clean_client_turn_id(body.client_turn_id)
    message_id = _clean_client_turn_id(body.message_id)
    turn_id = (
        _add_to_turn(
            client_turn_id,
            _stop_owner_key(request, _resolve_caller_person_id(request)),
            message_id,
            body.message,
        )
        if client_turn_id and message_id
        else None
    )
    if turn_id is None:
        raise HTTPException(status_code=404, detail="No in-flight turn with that id")
    logger.info("chat.message_added turn_id=%s len=%d", turn_id, len(body.message))
    return {"status": "added", "turn_id": turn_id}


@router.post("/chat/upload")
async def chat_upload(
    request: Request,
    # May be empty: a screenshot sent on its own is the whole message.
    message: str = Form("", max_length=32000),
    session_id: str | None = Form(None),
    committee_review: bool = Form(False),
    # Size bound only — see the note on ChatRequest.client_turn_id for why the
    # format is checked by `_clean_client_turn_id` instead of rejected here.
    client_turn_id: str | None = Form(None, max_length=64),
    # As on ChatRequest: a new chat started inside one of the caller's focus areas.
    focus_area_id: int | None = Form(None, ge=1),
    files: list[UploadFile] = File(...),  # noqa: B008 — FastAPI multipart marker, mirrors the pattern for File parameters
) -> StreamingResponse:
    """Streaming chat turn with file/photo attachments.

    Documents (PDF/DOCX/XLSX/TXT/MD/CSV) have their text extracted, inlined into
    the user message, and indexed into the ChromaDB ``inbound_attachments``
    collection as a background task — exactly the behavior the Discord and
    Telegram bots already use. That collection is never retrieved from, so an
    attachment informs the turn that carried it and no later one. Images are converted into Anthropic vision
    blocks and passed through ``attachment_blocks``.
    """
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded")
    if len(files) > _MAX_FILES_PER_TURN:
        raise HTTPException(
            status_code=400,
            detail=f"Too many files: limit {_MAX_FILES_PER_TURN} per turn",
        )

    text_parts: list[str] = []
    image_blocks: list[dict[str, Any]] = []
    filenames: list[str] = []
    uploads: list[tuple[str, bytes]] = []

    for upload in files:
        filename = upload.filename or "attachment"
        filenames.append(filename)
        data = await upload.read()
        if len(data) > _MAX_BYTES_PER_FILE:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"{filename}: file too large — "
                    f"{len(data) // (1024 * 1024)} MB "
                    f"(limit {_MAX_BYTES_PER_FILE // (1024 * 1024)} MB)"
                ),
            )
        uploads.append((filename, data))

        try:
            # The signed-in user sent it, so it is not metered as inbound.
            extra_text, blocks = await build_attachment_output(
                filename, data, upload.content_type or "", inbound=False,
            )
            # The upload is bound and kept by this route itself; don't leave
            # it offered for a chat app's turn (turn_files.offer).
            turn_files.take_offered()
        except Exception:
            logger.exception("chat_upload: processing failed for %s", filename)
            text_parts.append(f"(Could not process {filename})")
            continue

        if extra_text:
            text_parts.append(extra_text)
        image_blocks.extend(blocks)

    files_note = f"(Attached files: {', '.join(filenames)})"
    message = message.strip()
    # Files sent with no words: the note naming them is the message, as
    # Google Chat does, so the Executive reads what came and answers it.
    words = f"{message}\n\n{files_note}" if message else files_note
    if text_parts:
        attachments_block = "\n\n".join(text_parts)
        augmented_message = f"{message or files_note}\n\n{attachments_block}"
    else:
        augmented_message = message or files_note

    return await _run_chat_turn(
        message=augmented_message,
        session_id=session_id,
        committee_review=committee_review,
        attachment_blocks=image_blocks or None,
        request=request,
        client_turn_id=client_turn_id,
        # The extracted document text is the document's words, not the
        # caller's: recorded in peer memory it becomes facts about the caller.
        # "(Attached files: …)", not the "[Attached: …]" label that marks
        # inlined document text — the open-loop pass skips turns carrying that.
        memory_text=words,
        turn_files=turn_files.collect(uploads),
        focus_area_id=focus_area_id,
    )


# ---------------------------------------------------------------------------
# The chat mic: speech to text into the message box.
# ---------------------------------------------------------------------------


class VoiceStatus(BaseModel):
    available: bool
    max_seconds: int


class TranscribeResponse(BaseModel):
    text: str


@router.get("/chat/voice", response_model=VoiceStatus)
async def chat_voice() -> VoiceStatus:
    """Whether the chat mic can turn speech into words here, and how long a
    recording it takes. The mic is hidden when ``available`` is false."""
    from openexecutive.providers import transcription

    return VoiceStatus(available=transcription.available(), max_seconds=transcription.max_seconds())


@router.post("/chat/transcribe", response_model=TranscribeResponse)
async def chat_transcribe(
    file: UploadFile = File(...),  # noqa: B008 — FastAPI multipart marker
) -> TranscribeResponse:
    """The words in a recording from the chat mic. They go into the message
    box, where the person reads and sends them; nothing is sent or kept
    here."""
    from openexecutive.providers import transcription

    if not transcription.available():
        raise HTTPException(status_code=404, detail="Speech to text isn't set up")
    filename = file.filename or "recording.webm"
    if not transcription.is_audio(filename, file.content_type or ""):
        raise HTTPException(status_code=400, detail="That isn't a recording")
    data = await file.read(transcription.MAX_BYTES + 1)
    if len(data) > transcription.MAX_BYTES:
        raise HTTPException(status_code=413, detail="The recording is too long")
    try:
        text = await transcription.transcribe(data, filename, file.content_type or "")
    except transcription.TranscriptionError as exc:
        raise HTTPException(status_code=502, detail=f"Couldn't hear it: {exc}") from exc
    return TranscribeResponse(text=text)


# ---------------------------------------------------------------------------
# Suggested starter prompts for the chat empty-state.
# ---------------------------------------------------------------------------

_FALLBACK_PROMPTS: list[str] = [
    "Where did we land on this quarter's priorities?",
    "Pull the team in on a decision I'm sitting on.",
    "Let's review the board update before it goes out.",
    "What's changed since our last sync?",
]

# Shown when the LLM can't be reached or no company context exists. Mirrors
# the historical static subtitle that lived in the UI before this change.
_FALLBACK_SUBTITLE: str = (
    "Pick up where we left off — decisions to revisit, drafts to push "
    "forward, people to pull in."
)

# In-memory TTL cache. Single-process FastAPI deployments; bumped on every
# profile/session change via the cache key.
_SUGGESTED_PROMPTS_TTL_S = 600
_suggested_prompts_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _build_prompts_context(
    profile: Any, recent_titles: list[str], caller: Any = None
) -> tuple[str, str]:
    """Return (context_quality, user_content) for the utility-fast call.

    `context_quality` is one of "rich" | "thin" | "empty" — surfaced in the
    response so the client (and future analytics) can tell how grounded the
    suggestions are.

    `caller` is the resolved Person reading these prompts (or None). Naming
    them lets the model avoid suggesting the reader loop *themselves* in —
    nonsensical, and the canonical "pull in Jordan" bug when Jordan is the one
    looking at the cards. It does not affect `context_quality`.
    """
    has_profile = profile is not None and not profile.is_empty()
    quality = "rich" if has_profile and recent_titles else (
        "thin" if has_profile or recent_titles else "empty"
    )

    parts: list[str] = []
    if caller is not None:
        who = f"{caller.full_name} ({caller.role})" if caller.role else caller.full_name
        principal_tag = " — the principal / company owner" if caller.is_principal else ""
        parts.append(f"CURRENT USER (the person reading these prompts): {who}{principal_tag}.")
        parts.append("")
    if has_profile:
        parts.append("Company profile:")
        parts.append(profile.to_prompt_block())
    if recent_titles:
        parts.append("")
        parts.append("Recent chat topics (most recent first):")
        for t in recent_titles[:5]:
            parts.append(f"- {t}")
    if not parts:
        parts.append("(No company profile or chat history available.)")
    return quality, "\n".join(parts)


_PROMPTS_SYSTEM = (
    "You write the empty-state for a virtual executive's chat landing "
    "screen, grounded in the supplied company context.\n\n"
    "WHO THE EXECUTIVE IS: a peer on the user's executive team — a "
    "colleague who shares ownership of company outcomes, coordinates "
    "with the rest of the team across channels, watches what is "
    "happening on its own, and brings small calls to the user only "
    "when they need to decide. The executive helps the team think, "
    "decide, draft, prioritize, prepare for meetings, and "
    "pressure-test plans. The executive does NOT build, ship, sell, "
    "or operate the company's product — the company does that. A "
    "line like 'your executive can ship AI' or 'your executive can "
    "automate workflows' is WRONG, because the company ships those "
    "things, not the executive. The executive's job is to help the "
    "team RUN the company.\n\n"
    "Output ONLY a JSON object with exactly two keys — no prose, no "
    "markdown, no fences:\n"
    '  "subtitle": one sentence, 8-16 words, that opens a specific '
    "conversation the user is likely to want today. Pick ONE concrete "
    "priority, decision, metric, person, or recent topic from the "
    "context and lean into it — never a list of capabilities or "
    "disciplines, never a description of what the executive 'can do'. "
    "Read like a thoughtful colleague picking up a thread, not a "
    "marketing tagline or a service-desk greeting. Banned words/"
    "phrases: 'leverage', 'unlock', 'actually works', 'ship', "
    "'automate workflows', 'integrate your tools', 'how can I help', "
    "any three-item comma list. No greeting. No exclamation marks. "
    "End with a period or question mark.\n"
    '  "prompts": an array of exactly 4 starter phrases, each 4-12 '
    "words, written in the voice of a colleague picking up a "
    "thread — decisions to revisit, people to pull in, work to push "
    "forward, sync-style check-ins. Mix question and imperative "
    "forms (e.g. 'Where did we land on the Q3 plan?', 'Pull "
    "marketing in on this.', \"Let's tighten the hiring slate.\"). "
    "AVOID the canned-FAQ shape ('What should our top priorities "
    "be?', 'How do we think about pricing?'). Ground in the company "
    "context — name the actual priority, person, metric, or recent "
    "topic when the context supplies one. If recent chat topics are "
    "provided, lean toward fresh angles that build on them rather "
    "than repeating them verbatim.\n\n"
    "NEVER write a prompt (or subtitle) that suggests looping in, "
    "pulling in, DMing, messaging, following up with, or notifying the "
    "reader themselves. The context names the reader under 'CURRENT "
    "USER' — that person is who these prompts are FOR, so 'Loop "
    "<reader> in' or 'Pull <reader> into this' is nonsensical. You may "
    "suggest pulling in *other* named people or departments; never the "
    "reader."
)


def _cache_key(
    profile: Any,
    latest_session_id: str | None,
    caller_person_id: int | None,
) -> str:
    import hashlib
    import json as _json

    if profile is None or profile.is_empty():
        payload = ""
    else:
        payload = _json.dumps(
            {
                "name": profile.name,
                "industry": profile.industry,
                "stage": profile.stage,
                "priorities": profile.strategic_priorities.current_year,
                "north_star": profile.strategic_priorities.north_star_metric,
                "pain_points": profile.target_customer.pain_points,
                "competitors": profile.competitive_landscape.primary_competitors[:3],
            },
            sort_keys=True,
        )
    # Include caller in the key — recent_titles passed to the LLM are
    # user-scoped, so two users with the same profile must not share a
    # cached payload.
    raw = f"{payload}|{latest_session_id or ''}|{caller_person_id or ''}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


async def _fast_json_call(
    system: str, user_content: str, max_tokens: int, log_tag: str
) -> dict[str, Any] | None:
    """One utility-fast call that must answer with a JSON object.

    Returns the parsed object, or None on any failure (timeout, API error,
    malformed or non-object JSON) — callers fall back rather than raise.
    """
    from openexecutive.agents.utility_fast import get_fast_model
    from openexecutive.audit.usage import log_model_usage
    from openexecutive.config import get_settings
    from openexecutive.providers import get_provider

    try:
        model = get_fast_model()
        response = await asyncio.wait_for(
            get_provider(model).messages_create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user_content}],
            ),
            timeout=get_settings().utility_fast_timeout_s,
        )
        log_model_usage(response, model=model, actor=log_tag)
        text_blocks = [b for b in response.content if getattr(b, "type", "") == "text"]
        raw = text_blocks[0].text.strip() if text_blocks else ""
    except TimeoutError:
        # A slow fast model, not a fault: the caller falls back.
        logger.warning("%s: LLM call timed out", log_tag)
        return None
    except Exception:
        logger.exception("%s: LLM call failed", log_tag)
        return None
    data = _json_object(raw)
    if data is None:
        # The model's formatting slip, not a fault: the caller falls back.
        logger.warning("%s: no JSON object in the answer (%d chars)", log_tag, len(raw))
    return data


def _json_object(raw: str) -> dict[str, Any] | None:
    """The JSON object in a model's answer, or None. Tolerates what the
    model adds around it despite the prompt: ```json fences, a sentence
    before or after."""
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        data = json.loads(raw[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


async def _generate_prompts_via_llm(
    user_content: str,
) -> tuple[list[str], str] | None:
    """Returns (prompts, subtitle) on success, None on any failure.

    Both fields must validate: prompts >= 4 non-empty strings, subtitle a
    non-empty string. Any short-fall returns None so the caller can fall
    back rather than render a half-broken empty state.
    """
    data = await _fast_json_call(_PROMPTS_SYSTEM, user_content, 500, "suggested_prompts")
    if data is None:
        return None
    prompts_raw = data.get("prompts")
    subtitle_raw = data.get("subtitle")
    if not isinstance(prompts_raw, list) or not isinstance(subtitle_raw, str):
        return None
    prompts = [
        as_user_request(str(p).strip())
        for p in prompts_raw
        if isinstance(p, str) and p.strip()
    ]
    subtitle = subtitle_raw.strip()
    if len(prompts) < 4 or not subtitle:
        return None
    return prompts[:4], subtitle


# ---------------------------------------------------------------------------
# Suggested follow-up for the chat composer, shown after each reply.
# ---------------------------------------------------------------------------

_FOLLOWUP_SYSTEM = (
    "You suggest the user's next message in a conversation with their "
    "virtual executive — a peer on their executive team who helps them "
    "think, decide, draft, prioritize, and pull the right people in.\n\n"
    "Read the transcript and write the ONE message the user would most "
    "naturally send next, in the user's own voice (first person, "
    "addressed to the executive). Build on the executive's last reply: "
    "take the obvious next step it opens up — go deeper on one point, "
    "act on a recommendation, get a draft, pressure-test a claim, or "
    "decide between options it laid out. Name the concrete thing "
    "(the person, metric, draft, or decision) rather than saying 'this' "
    "or 'that'. Never repeat a question the user already asked. Never "
    "suggest looping in, messaging, or following up with the user "
    "themselves.\n\n"
    "The suggestion is what the USER types, never the executive's own "
    "words. When the last reply ends with an offer ('Should I draft a "
    "follow-up to Andrew?', 'Want me to book it?'), the user accepts it "
    "as a plain request: 'Draft a short follow-up to Andrew asking where "
    "things stand.' Never copy the executive's offer, and never start "
    "with 'Should I', 'Shall I', 'Want me to', 'Would you like me to' "
    "or 'I can'.\n\n"
    "Output ONLY a JSON object with exactly one key — no prose, no "
    "markdown, no fences:\n"
    '  "suggestion": one sentence, 4-14 words, no greeting, no '
    "exclamation marks, ending with a period or question mark."
)

# Per-message budget when building the transcript. The follow-up only
# needs the thread's gist, and the reply being followed up on can be long.
_FOLLOWUP_MAX_MESSAGES = 6
_FOLLOWUP_MAX_CHARS_PER_MESSAGE = 1500
_FOLLOWUP_MAX_WORDS = 24


def _build_followup_transcript(
    messages: list[dict[str, Any]],
    names: dict[int, str] | None = None,
    reader: int | None = None,
    owner: int | None = None,
) -> str:
    """The tail of the chat for the follow-up model. In a shared chat
    (``names``, everyone in it by person id) each person's line carries their
    name, and the transcript says it is a group chat and whose next message
    to write: ``reader``'s, who is asking. A line saved without a sender is
    ``owner``'s, as in ``_named_history``."""
    group = bool(names) and len(names or {}) > 1
    lines: list[str] = []
    for m in messages[-_FOLLOWUP_MAX_MESSAGES:]:
        if m.get("role") == "assistant":
            speaker = "EXECUTIVE"
        elif group:
            sender = m.get("sender_person_id")
            sender = owner if sender is None else sender
            speaker = (names or {}).get(sender, "") if isinstance(sender, int) else ""
            speaker = speaker or "SOMEONE IN THE CHAT"
        else:
            speaker = "USER"
        text = str(m.get("content") or "").strip()
        if len(text) > _FOLLOWUP_MAX_CHARS_PER_MESSAGE:
            text = text[:_FOLLOWUP_MAX_CHARS_PER_MESSAGE] + " […]"
        lines.append(f"{speaker}: {text}")
    body = "\n\n".join(lines)
    if not group:
        return body
    everyone = ", ".join((names or {}).values())
    who = (names or {}).get(reader, "") if reader is not None else ""
    header = f"This is a group chat with the executive. People in it: {everyone}."
    if who:
        header += (
            f" The USER is {who}: write {who}'s next message, in {who}'s own voice."
            f" Never suggest {who} message, loop in or ask {who}; another person"
            " in the chat is named, never called 'me'."
        )
    return f"{header}\n\n{body}"


async def _generate_followup_via_llm(transcript: str) -> str | None:
    """Returns one suggested next user message, or None on any failure."""
    data = await _fast_json_call(_FOLLOWUP_SYSTEM, transcript, 150, "followup_suggestion")
    if data is None:
        return None
    raw = data.get("suggestion")
    if not isinstance(raw, str):
        return None
    suggestion = " ".join(raw.split())
    # A runaway or empty answer is worse than no suggestion in the composer.
    if not suggestion or len(suggestion.split()) > _FOLLOWUP_MAX_WORDS:
        return None
    return as_user_request(suggestion, last_executive_reply=_last_executive_reply(transcript))


def _last_executive_reply(transcript: str) -> str:
    marker = "EXECUTIVE: "
    i = transcript.rfind(marker)
    return transcript[i + len(marker) :] if i >= 0 else ""


# Openers that can only be the executive offering to do something. The
# model sometimes copies the reply's closing offer into the composer as-is.
_OFFER_OPENERS = re.compile(
    r"^(?:(?:do you )?want me to|would you like me to|shall i)\s+",
    re.IGNORECASE,
)
# "Should I …?" is also how a user asks for advice ("Should I raise
# prices?"), so it is only an offer when the executive's reply made it.
_SHOULD_I = re.compile(r"^should i\s+", re.IGNORECASE)
# Executive-voice pronouns flip to the user's own once the offer is theirs:
# "Want me to remind you?" -> "Remind me."
_PRONOUN_FLIPS = {
    "you": "me",
    "your": "my",
    "yours": "mine",
    "yourself": "myself",
    "you're": "I'm",
    "you've": "I've",
    "you'll": "I'll",
    "you'd": "I'd",
}
_PRONOUN_RE = re.compile(
    r"\b(" + "|".join(sorted(map(re.escape, _PRONOUN_FLIPS), key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)


# "you" opening a clause is a subject: "check if you have time" needs "I",
# not "me".
_SUBJECT_YOU_RE = re.compile(
    r"\b(if|when|whether|that|so|until|before|after|while)\s+you\b(?!')",
    re.IGNORECASE,
)
# ...and so is "you" before a verb: "tell Sam you asked" -> "I asked". Not
# after a verb that takes "you" as its object, where the next word is a bare
# infinitive: "help you plan the offsite" -> "help me plan the offsite".
_YOU_BEFORE_VERB_RE = re.compile(
    r"\b(?:(\w+)\s+)?you(?=\s+(?:have|had|want|wanted|need|needed|asked|said|"
    r"mentioned|can|could|will|would|should|might|plan|planned|think|thought)\b)",
    re.IGNORECASE,
)
_OBJECT_YOU_VERBS = frozenset(
    {"help", "let", "make", "have", "see", "watch", "hear", "bid", "get", "remind", "ask", "tell"}
)


def _subject_you(m: re.Match[str]) -> str:
    before = m.group(1)
    if before and before.lower() in _OBJECT_YOU_VERBS:
        return m.group(0)
    return (before + " " if before else "") + "I"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", " ".join(text.lower().split()))


def as_user_request(text: str, *, last_executive_reply: str = "") -> str:
    """Turn an executive-voice offer into the user's own request.

    "Should I draft a short follow-up to Andrew?" (copied from the reply)
    becomes "Draft a short follow-up to Andrew." Anything that does not open
    with an offer is returned unchanged.
    """
    rest: str | None = None
    m = _OFFER_OPENERS.match(text)
    if m:
        rest = text[m.end() :]
    else:
        m = _SHOULD_I.match(text)
        if m and _norm(text.rstrip("?")) in _norm(last_executive_reply):
            rest = text[m.end() :]
    if not rest:
        return text
    rest = _SUBJECT_YOU_RE.sub(lambda p: p.group(1) + " I", rest)
    rest = _YOU_BEFORE_VERB_RE.sub(_subject_you, rest)
    rest = _PRONOUN_RE.sub(lambda p: _PRONOUN_FLIPS[p.group(1).lower()], rest)
    rest = rest.rstrip(" ?.!")
    if not rest:
        return text
    return rest[0].upper() + rest[1:] + "."


@router.get("/chat/suggested-prompts")
async def get_suggested_prompts(request: Request) -> dict[str, Any]:
    """Return 4 starter prompts + a contextual subtitle for the chat
    empty-state.

    Generated via the utility-fast model from the company profile + recent
    session titles (scoped to the calling user, so each user sees prompts
    personalized to their own history). Cached in-process for ~10 minutes
    per (profile, latest_session_id) pair. Always returns a usable 4-item
    list and a non-empty subtitle; falls back to a static set on any failure.
    """
    from openexecutive.memory.session_store import list_sessions
    from openexecutive.onboarding.profile_builder import load_or_create_profile

    try:
        profile = load_or_create_profile()
    except Exception:
        logger.exception("suggested_prompts: profile load failed")
        profile = None

    caller_person_id = _resolve_caller_person_id(request)
    caller = None
    if caller_person_id is not None:
        try:
            from openexecutive.people.store import get_person
            caller = get_person(caller_person_id)
        except Exception:
            logger.warning("suggested_prompts: caller lookup failed", exc_info=True)
    try:
        sessions = list_sessions(caller_person_id) if caller_person_id is not None else []
    except Exception:
        logger.exception("suggested_prompts: session list failed")
        sessions = []

    # Not a chat a host origin's page wrote in: its title is that page's
    # words, and a starter prompt is sent as the person's own.
    recent_titles = [
        s["title"] for s in sessions[:5]
        if s.get("title") and not _host_wrote_quietly(str(s.get("session_id") or ""))
    ]
    latest_session_id = sessions[0]["session_id"] if sessions else None

    key = _cache_key(profile, latest_session_id, caller_person_id)
    now = time.monotonic()
    hit = _suggested_prompts_cache.get(key)
    if hit is not None and (now - hit[0]) < _SUGGESTED_PROMPTS_TTL_S:
        return hit[1]

    quality, user_content = _build_prompts_context(profile, recent_titles, caller)

    if quality == "empty":
        # Deterministic fallback for a fresh install — safe to cache.
        payload = {
            "prompts": list(_FALLBACK_PROMPTS),
            "subtitle": _FALLBACK_SUBTITLE,
            "context_quality": "empty",
        }
        _suggested_prompts_cache[key] = (now, payload)
        return payload

    generated = await _generate_prompts_via_llm(user_content)
    if generated is None:
        # LLM failure (timeout, malformed JSON, transient API error). Return
        # the static set but DO NOT cache — a 10-minute stale fallback after
        # a one-off blip would mask recovery on the next request.
        return {
            "prompts": list(_FALLBACK_PROMPTS),
            "subtitle": _FALLBACK_SUBTITLE,
            "context_quality": "empty",
        }

    prompts, subtitle = generated
    payload = {
        "prompts": prompts,
        "subtitle": subtitle,
        "context_quality": quality,
    }
    _suggested_prompts_cache[key] = (now, payload)
    return payload
