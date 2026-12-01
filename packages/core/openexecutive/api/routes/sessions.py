from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from openexecutive.api import (
    chat_live,
    path_ids,  # noqa: F401  (registers the {…:session} convertor)
)
from openexecutive.api.models import CarriedFrom, MovedOut, SessionSummary
from openexecutive.api.routes import chat as chat_route
from openexecutive.api.routes.chat import (
    _SSE_KEEPALIVE,
    _acquire_session_turn,
    _is_channel_namespaced,
    _release_session_turn,
    _resolve_caller_person_id,
    _session_access,
    _shared_member,
    chat_people,
    forget_session,
)
from openexecutive.memory import chat_branch, chat_export, chat_topics
from openexecutive.memory.session_store import (
    delete_session,
    get_session_metadata,
    get_session_owner,
    last_turn_sender,
    last_turn_span,
    leave_share,
    list_sessions,
    list_shared_with_person,
    load_messages,
    mark_one_reply_seen,
    mark_seen,
    rename_session,
    rewind_last_turn,
    search_sessions,
    session_mail_private,
    set_message_feedback,
    set_pinned,
    set_shares,
    shared_with,
    unread_chat_count,
)

logger = logging.getLogger(__name__)

router = APIRouter()


_MAX_QUERY_CHARS = 200


@router.get("/sessions", response_model=list[SessionSummary], response_model_exclude_none=True)
def get_sessions(request: Request, q: str = "") -> list[SessionSummary]:
    """The caller's chats, newest first. With ``q``, only those whose title
    or messages contain it, each with a snippet of the newest match."""
    caller_person_id = _resolve_caller_person_id(request)
    if caller_person_id is None:
        # Either a signed-in user whose email isn't in the roster, or no
        # principal is configured yet (fresh install). Either way they
        # have no chats to see — return empty rather than leaking the
        # legacy NULL-owner rows.
        return []
    query = q.strip()[:_MAX_QUERY_CHARS]
    if query:
        return [SessionSummary(**s) for s in search_sessions(caller_person_id, query)]
    return [SessionSummary(**s) for s in list_sessions(caller_person_id)]


def _require_session_access(request: Request, session_id: str) -> int | None:
    """404 unless the caller may use this session; returns the caller's id.

    Session ids are guessable (`slack:dm:<user id>`, `telegram:<chat id>`), so
    every per-session route checks ownership rather than trusting the id. An
    unknown session and someone else's answer the same, so the routes can't be
    used to probe which chats exist (as `/chat/stop` does for turn ids)."""
    caller = _resolve_caller_person_id(request)
    if _session_access(request, session_id, caller) != "allowed":
        raise HTTPException(status_code=404, detail="Session not found")
    return caller


def _require_chat_access(request: Request, session_id: str) -> tuple[int | None, bool]:
    """404 unless the caller may read and write in this chat; returns their
    id and whether they are in it because its owner shared it with them
    (``chat._shared_member``). Anyone who may use it
    (``_require_session_access``) is no member."""
    caller = _resolve_caller_person_id(request)
    if _session_access(request, session_id, caller) == "allowed":
        return caller, False
    if _shared_member(session_id, caller):
        return caller, True
    raise HTTPException(status_code=404, detail="Session not found")


def _require_owner(request: Request, session_id: str) -> int:
    """404 unless the caller owns this chat (the principal owns an ownerless
    legacy one); returns their id. Pinning, naming, sharing and redoing a
    turn are the owner's, not the principal's on someone else's chat."""
    caller = _require_session_access(request, session_id)
    exists, owner = get_session_owner(session_id)
    if caller is None or not exists:
        raise HTTPException(status_code=404, detail="Session not found")
    if owner == caller:
        return caller
    if owner is None and session_id not in chat_route._session_starters:
        # An ownerless legacy chat is the principal's, but not one someone
        # the roster can't resolve is talking in right now.
        from openexecutive.people.store import get_person

        person = get_person(caller)
        if person is not None and person.is_principal and not person.archived:
            return caller
    raise HTTPException(status_code=404, detail="Session not found")


def _owner_rows(session_id: str, owner: int | None) -> contextlib.AbstractContextManager[None]:
    """Audit rows about a chat stay as private as the chat: a teammate's own,
    or one that read its owner's mail, is its owner's alone, as every row its
    turns wrote is (``chat._session_access``)."""
    from openexecutive.audit.context import rows_for_person

    if chat_route._teammates_own(owner) or session_mail_private(session_id):
        return rows_for_person(owner)
    return contextlib.nullcontext()


def _person_name(person_id: int | None) -> str | None:
    if person_id is None:
        return None
    from openexecutive.people.store import get_person

    person = get_person(int(person_id))
    return person.full_name if person is not None else None


class ChatTopic(BaseModel):
    id: int
    name: str
    # How many of the caller's chats are filed under it.
    chat_count: int
    # The owner named, pinned or filed a chat under it: it shows even with
    # one chat, and the tidy never merges it away.
    kept: bool = False
    pinned_at: str | None = None
    # The broader matter it shares with related topics (one property, deal
    # or client): the Chats page shows them under one heading.
    area: str | None = None
    # When its newest chat was last active.
    updated_at: str | None = None
    # The caller made it a focus area: it stays with no chat in it, and its
    # chats read its notes, documents and people.
    focus: bool = False


class FocusFile(BaseModel):
    filename: str
    # The document is no longer in the company's documents: the chats can't
    # read it, so the page says so.
    missing: bool = False


class FocusPerson(BaseModel):
    id: int
    name: str
    role: str | None = None


class FocusArea(BaseModel):
    """One of the caller's focus areas, as its page shows it."""

    id: int
    name: str
    focus: bool
    notes: str
    files: list[FocusFile]
    people: list[FocusPerson]
    chat_count: int


class FocusAreaCreate(BaseModel):
    name: str = Field(min_length=1, max_length=chat_topics.MAX_TOPIC_CHARS)
    notes: str = Field(default="", max_length=chat_topics.MAX_NOTES_CHARS)


class FocusAreaUpdate(BaseModel):
    """Change one of the caller's focus areas. A field left out is left as
    it is; ``files`` and ``people`` replace the whole list. ``focus`` false
    makes it a plain topic again (its chats stay under it), true makes one of
    their topics a focus area."""

    name: str | None = Field(default=None, min_length=1, max_length=chat_topics.MAX_TOPIC_CHARS)
    # No length check here: notes joined in a merge can run over the limit,
    # and a save that shortens them must go through (set_notes caps it).
    notes: str | None = None
    files: list[str] | None = None
    people: list[int] | None = None
    focus: bool | None = None


class ChatTopics(BaseModel):
    topics: list[ChatTopic]
    # True while older chats are being filed in the background; list again
    # in a few seconds to see them under their topics.
    organizing: bool = False


class TopicUpdate(BaseModel):
    """Rename and / or pin a topic. A field left out is left as it is."""

    name: str | None = Field(default=None, min_length=1, max_length=chat_topics.MAX_TOPIC_CHARS)
    pinned: bool | None = None


class TopicMerge(BaseModel):
    into_id: int


class AreaRename(BaseModel):
    area: str = Field(min_length=1, max_length=chat_topics.MAX_TOPIC_CHARS)
    name: str = Field(min_length=1, max_length=chat_topics.MAX_TOPIC_CHARS)


class AreaUngroup(BaseModel):
    area: str = Field(min_length=1, max_length=chat_topics.MAX_TOPIC_CHARS)


def _require_caller(request: Request) -> int:
    caller = _resolve_caller_person_id(request)
    if caller is None:
        raise HTTPException(status_code=404, detail="Topic not found")
    return caller


def _topic_name(raw: str) -> str:
    name = chat_topics.clean_topic_name(raw)
    if not name:
        raise HTTPException(status_code=422, detail="A topic needs a name")
    return name


class UnreadChats(BaseModel):
    """How many of the caller's own chats have a reply they haven't read."""

    chats: int


@router.get("/sessions/unread", response_model=UnreadChats)
def get_unread(request: Request) -> UnreadChats:
    """The Chats badge: how many of the caller's own chats the Executive
    wrote in since they last opened them (a report back, a background turn).
    Only their own chats count."""
    caller = _resolve_caller_person_id(request)
    if caller is None:
        return UnreadChats(chats=0)
    return UnreadChats(chats=unread_chat_count(caller))


@router.get("/sessions/topics", response_model=ChatTopics, response_model_exclude_none=True)
async def get_topics(request: Request) -> ChatTopics:
    """The caller's chat topics. The first time, and whenever chats are
    waiting for one, it starts filing them in the background
    (``organizing``)."""
    from openexecutive.utils import chat_topics as topic_model

    caller = _resolve_caller_person_id(request)
    if caller is None:
        return ChatTopics(topics=[])
    topics = await asyncio.to_thread(chat_topics.list_topics, caller)
    organizing = topic_model.backfill_running(caller)
    if not organizing:
        waiting: bool = await asyncio.to_thread(chat_topics.has_untagged, caller) or await asyncio.to_thread(
            chat_topics.needs_areas, caller
        )
        if waiting:
            organizing = topic_model.start_backfill(caller)
    return ChatTopics(topics=[ChatTopic(**t) for t in topics], organizing=organizing)


@router.patch("/sessions/topics/{topic_id}", response_model=ChatTopic, response_model_exclude_none=True)
def update_topic(topic_id: int, body: TopicUpdate, request: Request) -> ChatTopic:
    """Rename or pin one of the caller's topics. Renaming to the name of
    another of their topics merges the two."""
    caller = _require_caller(request)
    if chat_topics.owned_topic(caller, topic_id) is None:
        raise HTTPException(status_code=404, detail="Topic not found")
    if body.name is not None:
        moved = chat_topics.rename_topic(caller, topic_id, _topic_name(body.name))
        topic_id = moved if moved is not None else topic_id
    if body.pinned is not None:
        chat_topics.pin_topic(caller, topic_id, body.pinned)
    for t in chat_topics.list_topics(caller):
        if t["id"] == topic_id:
            return ChatTopic(**t)
    raise HTTPException(status_code=404, detail="Topic not found")


def _company_doc_names() -> set[str]:
    from openexecutive.config import get_settings
    from openexecutive.knowledge.loader import list_company_docs

    docs_dir = get_settings().company_profile_path.parent / "docs"
    return {str(d["filename"]) for d in list_company_docs(docs_dir)}


def _focus_area_out(caller: int, topic_id: int) -> FocusArea:
    area = chat_topics.focus_area(caller, topic_id)
    if area is None:
        raise HTTPException(status_code=404, detail="Focus area not found")
    docs = _company_doc_names() if area["files"] else set()
    people: list[FocusPerson] = []
    for pid in area["people"]:
        person = chat_topics.person_for(caller, pid)
        if person is not None and person.id is not None:
            people.append(FocusPerson(id=person.id, name=person.full_name, role=person.role or None))
    return FocusArea(
        id=area["id"],
        name=area["name"],
        focus=area["focus"],
        notes=area["notes"],
        files=[FocusFile(filename=f, missing=f not in docs) for f in area["files"]],
        people=people,
        chat_count=area["chat_count"],
    )


class FocusAreas(BaseModel):
    areas: list[ChatTopic]


@router.get("/sessions/focus-areas", response_model=FocusAreas, response_model_exclude_none=True)
def list_focus_areas(request: Request) -> FocusAreas:
    """The caller's focus areas, in the order of their Chats page (pinned,
    then most recently active). Reading them files no older chat."""
    caller = _resolve_caller_person_id(request)
    if caller is None:
        return FocusAreas(areas=[])
    return FocusAreas(areas=[ChatTopic(**t) for t in chat_topics.list_topics(caller) if t.get("focus")])


@router.post(
    "/sessions/focus-areas",
    response_model=FocusArea,
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
)
def create_focus_area(body: FocusAreaCreate, request: Request) -> FocusArea:
    """Make the caller a focus area. Their topic of the same name becomes
    one, chats and all; otherwise a new, empty one is made."""
    caller = _require_caller(request)
    topic_id = chat_topics.make_focus_area(caller, _topic_name(body.name), body.notes)
    return _focus_area_out(caller, topic_id)


@router.get("/sessions/focus-areas/{topic_id}", response_model=FocusArea, response_model_exclude_none=True)
def get_focus_area(topic_id: int, request: Request) -> FocusArea:
    """One of the caller's focus areas (or topics) with its notes, documents
    and people."""
    return _focus_area_out(_require_caller(request), topic_id)


@router.patch("/sessions/focus-areas/{topic_id}", response_model=FocusArea, response_model_exclude_none=True)
def update_focus_area(topic_id: int, body: FocusAreaUpdate, request: Request) -> FocusArea:
    """Change one of the caller's focus areas: its name (a name another of
    their topics has joins the two), notes, documents, people (the team, and
    for the principal their contacts too), or whether it is a focus area at
    all."""
    caller = _require_caller(request)
    if chat_topics.owned_topic(caller, topic_id) is None:
        raise HTTPException(status_code=404, detail="Focus area not found")
    if body.files is not None:
        docs = _company_doc_names()
        # Only names being added: one already on the area may have left the
        # company documents since, and the page sends it back as it is.
        area = chat_topics.focus_area(caller, topic_id)
        current = set(area["files"]) if area else set()
        unknown = [f for f in body.files if f not in docs and f not in current]
        if unknown:
            raise HTTPException(status_code=422, detail=f"No company document named {unknown[0]}")
    if body.people is not None:
        for pid in body.people:
            if chat_topics.person_for(caller, pid) is None:
                raise HTTPException(status_code=422, detail="One of those people isn't on People")
    # Checked before any write, so a bad name changes nothing.
    name = _topic_name(body.name) if body.name is not None else None
    if body.focus is not None:
        chat_topics.set_focus(caller, topic_id, body.focus)
    if body.notes is not None:
        chat_topics.set_notes(caller, topic_id, body.notes)
    if body.files is not None:
        chat_topics.set_files(caller, topic_id, body.files)
    if body.people is not None:
        chat_topics.set_people(caller, topic_id, body.people)
    if name is not None:
        moved = chat_topics.rename_topic(caller, topic_id, name)
        topic_id = moved if moved is not None else topic_id
    return _focus_area_out(caller, topic_id)


@router.post("/sessions/topic-areas/rename", status_code=status.HTTP_204_NO_CONTENT)
def rename_area(body: AreaRename, request: Request) -> Response:
    """Rename one of the caller's areas. The name of another of their areas
    joins the two."""
    caller = _require_caller(request)
    if not chat_topics.rename_area(caller, body.area, _topic_name(body.name)):
        raise HTTPException(status_code=404, detail="Area not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/sessions/topic-areas/ungroup", status_code=status.HTTP_204_NO_CONTENT)
def ungroup_area(body: AreaUngroup, request: Request) -> Response:
    """Drop one of the caller's areas: its topics stand on their own."""
    caller = _require_caller(request)
    if not chat_topics.ungroup_area(caller, body.area):
        raise HTTPException(status_code=404, detail="Area not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/sessions/topics/{topic_id}/merge", status_code=status.HTTP_204_NO_CONTENT)
def merge_topic(topic_id: int, body: TopicMerge, request: Request) -> Response:
    """Move every chat under one of the caller's topics to another of theirs."""
    caller = _require_caller(request)
    if not chat_topics.merge_topics(caller, topic_id, body.into_id):
        raise HTTPException(status_code=404, detail="Topic not found")
    chat_topics.keep_topic(caller, body.into_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/sessions/topics/{topic_id}", status_code=status.HTTP_204_NO_CONTENT)
def ungroup_topic(topic_id: int, request: Request) -> Response:
    """Drop one of the caller's topics. Its chats go under no topic and stay
    there; none is deleted."""
    caller = _require_caller(request)
    if not chat_topics.ungroup_topic(caller, topic_id):
        raise HTTPException(status_code=404, detail="Topic not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/sessions/shared-with-me",
    response_model=list[SessionSummary],
    response_model_exclude_none=True,
)
def get_shared_sessions(request: Request) -> list[SessionSummary]:
    """Chats other people shared with the caller, newest first, each with who
    shared it (``shared_by``) and when (``shared_at``)."""
    caller = _resolve_caller_person_id(request)
    if caller is None:
        return []
    out: list[SessionSummary] = []
    for row in list_shared_with_person(caller):
        out.append(SessionSummary(
            session_id=row["session_id"],
            title=row["title"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            message_count=row["message_count"],
            shared_by=_person_name(row["owner_person_id"]) or "Someone on your team",
            shared_at=row["shared_at"],
            shared_with_you=True,
        ))
    return out


@router.get("/sessions/{session_id:session}", response_model=SessionSummary, response_model_exclude_none=True)
def get_session(session_id: str, request: Request) -> SessionSummary:
    _, member = _require_chat_access(request, session_id)
    meta = get_session_metadata(session_id)
    if meta is None:
        raise HTTPException(status_code=404, detail="Session not found")
    summary = SessionSummary(**meta)
    summary.answering = chat_route.turn_running(session_id)
    # The other chat of a move is named only to someone who can open it; a
    # member shared on one side keeps just the background, which lives here.
    caller = _resolve_caller_person_id(request) if member else None

    def _can_open(other: str | None) -> bool:
        if not member:
            return True
        return bool(other) and (
            _session_access(request, str(other), caller) == "allowed" or _shared_member(str(other), caller)
        )

    came = chat_branch.carried(session_id)
    if came is not None:
        if not _can_open(came.get("session_id")):
            came = {**came, "session_id": None, "title": None}
        summary.carried_from = CarriedFrom(**came)
    moved = [m for m in chat_branch.moves_out(session_id) if _can_open(m.get("session_id"))]
    if moved:
        summary.moved_out = [MovedOut(**m) for m in moved]
    if member:
        # Only the owner pins, so a member never sees the owner's pin.
        _, owner = get_session_owner(session_id)
        summary.pinned_at = None
        summary.topic_id = None
        summary.shared_with_you = True
        summary.shared_by = _person_name(owner) or "Someone on your team"
    return summary


@router.get("/sessions/{session_id:session}/messages")
def get_session_messages(
    session_id: str, request: Request, read: bool = True, reply: int | None = None
) -> list[dict]:
    """The chat's messages. In a shared chat each person's message also says
    who wrote it (``sender_person_id``, ``sender_name``). The last reply
    carries ``held_steps`` while what its turn held for an outside read still
    waits on the caller's go (``outside_content.pending_held``), and with
    them ``flags``, what the content check flagged in it, as their reason
    (``outside_content.pending_flags``)."""
    caller, member = _require_chat_access(request, session_id)
    meta = get_session_metadata(session_id)
    if meta is None:
        raise HTTPException(status_code=404, detail="Session not found")
    people = chat_people(session_id)
    names = {pid: name for pid, name, _ in people}
    owner_id = next((pid for pid, _, is_owner in people if is_owner), None)
    messages = load_messages(session_id, with_senders=bool(names))
    # Reading the chat is reading what it says: what was new to the caller
    # here no longer is (``mark_seen``), up to what this read returned. A page
    # only checking on a chat (``read=false``) leaves it new; one that shows a
    # single reply from it (``reply``, an ask's answer on its row) marks only
    # that (``mark_one_reply_seen``). A failed mark leaves it new too, and
    # never fails the read.
    if caller is not None and read:
        ids = {m["id"] for m in messages if isinstance(m.get("id"), int)}
        try:
            if reply is None:
                mark_seen(session_id, caller, max(ids, default=0))
            elif reply in ids:
                mark_one_reply_seen(session_id, caller, reply)
        except Exception:
            logger.exception("sessions: couldn't mark %s read", session_id)
    # A reply's steps that name the reader say "you" to them; they are saved
    # with names, so each person in a shared chat reads their own wording.
    from openexecutive.orchestrator.turn_timeline import for_reader
    from openexecutive.people.you import names_for

    reader = names_for(caller)
    for msg in messages:
        if reader and isinstance(msg.get("steps"), dict):
            msg["steps"] = for_reader(msg["steps"], reader)
        sender = msg.get("sender_person_id")
        if sender is None and msg.get("role") == "user" and owner_id is not None:
            # Written before anyone recorded who sent it: the owner's.
            sender = msg["sender_person_id"] = owner_id
        if sender in names:
            msg["sender_name"] = names[sender]
        if member:
            # The owner's ratings are theirs.
            msg.pop("feedback", None)
    if messages and messages[-1].get("role") == "assistant" and not member:
        from types import SimpleNamespace

        from openexecutive.orchestrator.outside_content import pending_flags, pending_held

        # A chat shared since its turn held nothing that a go would still
        # release (``outside_content._held_key``), so it shows no buttons.
        held = pending_held(
            SimpleNamespace(session_id=session_id, caller_person_id=caller, shared_chat=bool(people))
        )
        if held:
            messages[-1]["held_steps"] = list(held)
            # The flags are the held steps' reason, so only with them.
            flags = pending_flags(SimpleNamespace(session_id=session_id, caller_person_id=caller))
            if flags:
                messages[-1]["flags"] = list(flags)
    return messages


class ChatPerson(BaseModel):
    person_id: int
    full_name: str
    owner: bool


class ChatPeople(BaseModel):
    """Who is in a chat. ``people`` is empty for a chat nobody else is in."""

    you: int | None
    people: list[ChatPerson]


@router.get("/sessions/{session_id:session}/people", response_model=ChatPeople)
def get_session_people(session_id: str, request: Request) -> ChatPeople:
    """Everyone in the chat, its owner first, for anyone in it."""
    caller, _ = _require_chat_access(request, session_id)
    return ChatPeople(
        you=caller,
        people=[ChatPerson(person_id=pid, full_name=name, owner=owner) for pid, name, owner in chat_people(session_id)],
    )


@router.post("/sessions/{session_id:session}/typing", status_code=status.HTTP_204_NO_CONTENT)
def post_session_typing(session_id: str, request: Request) -> Response:
    """Tell the others in a shared chat that the caller is writing. Sent at
    most every couple of seconds while they type; a chat of one has nobody to
    tell."""
    caller, _ = _require_chat_access(request, session_id)
    if caller is not None and chat_live.watchers(session_id) > 1:
        name = _person_name(caller)
        if name:
            chat_live.typing(session_id, caller, name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# How often an open chat's stream says it is still there, and checks the
# caller may still see it. Under the proxies' idle timeouts.
_LIVE_KEEPALIVE_S = 20.0


def _still_in(request: Request, session_id: str, caller: int | None, member: bool) -> bool:
    if member:
        return _shared_member(session_id, caller)
    return _session_access(request, session_id, caller) == "allowed"


@router.get("/sessions/{session_id:session}/live")
async def live_session(session_id: str, request: Request) -> StreamingResponse:
    """The chat as it happens, for a page that has it open: someone's
    message and the reply as it is written, who is typing, and who joined
    or left (``chat_live``). It says ``ready`` first, with the turn running
    now if any; the page then reads the saved chat. 429 when too many pages
    have it open."""
    caller, member = await asyncio.to_thread(_require_chat_access, request, session_id)
    if not chat_live.admits(session_id, caller):
        raise HTTPException(status_code=429, detail="This chat is open in too many places.")

    async def stream() -> AsyncIterator[str]:
        # Registered here, not before the response: a page gone before the
        # body starts never runs this, and so leaves nothing registered.
        watcher = chat_live.subscribe(session_id, caller)
        if watcher is None:
            yield f"data: {json.dumps({'type': 'resync', 'session_id': session_id})}\n\n"
            return
        # Access is checked again this often, idle or not, so someone
        # archived mid-turn stops receiving it.
        next_check = time.monotonic() + _LIVE_KEEPALIVE_S
        try:
            ready = {"type": "ready", "session_id": session_id, "turn": chat_live.snapshot(session_id)}
            yield f"data: {json.dumps(ready)}\n\n"
            while True:
                try:
                    event: dict[str, Any] | None = await asyncio.wait_for(
                        watcher.queue.get(), timeout=_LIVE_KEEPALIVE_S
                    )
                except TimeoutError:
                    event = None
                if event is None or time.monotonic() >= next_check:
                    if await request.is_disconnected():
                        return
                    if not await asyncio.to_thread(_still_in, request, session_id, caller, member):
                        yield f"data: {json.dumps({'type': 'removed', 'session_id': session_id})}\n\n"
                        return
                    next_check = time.monotonic() + _LIVE_KEEPALIVE_S
                if event is None:
                    yield _SSE_KEEPALIVE
                    continue
                yield f"data: {json.dumps(event)}\n\n"
                if event.get("type") in ("removed", "deleted", "resync"):
                    return
        finally:
            chat_live.unsubscribe(watcher)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class SessionUpdate(BaseModel):
    """Rename, pin and / or file a chat. A field left out is left as it is.
    ``topic_id`` null files it under no topic; ``topic_name`` files it under
    the caller's topic of that name, made if new."""

    title: str | None = Field(default=None, min_length=1, max_length=120)
    pinned: bool | None = None
    topic_id: int | None = None
    topic_name: str | None = Field(default=None, min_length=1, max_length=chat_topics.MAX_TOPIC_CHARS)


@router.patch("/sessions/{session_id:session}", response_model=SessionSummary, response_model_exclude_none=True)
def update_session(session_id: str, body: SessionUpdate, request: Request) -> SessionSummary:
    """The owner names their chat (the automatic title never replaces it
    after) or pins it to the top of their list."""
    owner = _require_owner(request, session_id)
    # Everything is checked before anything is written, so a refused field
    # leaves the chat as it was.
    title = " ".join(body.title.split()) if body.title is not None else None
    if title == "":
        raise HTTPException(status_code=422, detail="A title can't be blank")
    topic_name = _topic_name(body.topic_name) if body.topic_name is not None else None
    if (
        topic_name is None
        and "topic_id" in body.model_fields_set
        and body.topic_id is not None
        and chat_topics.owned_topic(owner, body.topic_id) is None
    ):
        raise HTTPException(status_code=404, detail="Topic not found")
    if topic_name is not None:
        chat_topics.file_session(session_id, owner, name=topic_name)
    elif "topic_id" in body.model_fields_set:
        chat_topics.file_session(session_id, owner, topic_id=body.topic_id)
    if title is not None:
        rename_session(session_id, title)
    if body.pinned is not None:
        set_pinned(session_id, body.pinned)
    meta = get_session_metadata(session_id)
    if meta is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return SessionSummary(**meta)


class ShareEntry(BaseModel):
    person_id: int
    full_name: str
    shared_at: str


class SharesUpdate(BaseModel):
    """Everyone the chat should be shared with; anyone not listed is unshared."""

    person_ids: list[int] = Field(default_factory=list, max_length=100)


def _share_list(session_id: str) -> list[ShareEntry]:
    out: list[ShareEntry] = []
    for row in shared_with(session_id):
        name = _person_name(row["person_id"])
        if name is not None:
            out.append(ShareEntry(person_id=row["person_id"], full_name=name, shared_at=row["shared_at"]))
    return out


@router.get("/sessions/{session_id:session}/shares", response_model=list[ShareEntry])
def get_session_shares(session_id: str, request: Request) -> list[ShareEntry]:
    """Who the owner shared this chat with."""
    _require_owner(request, session_id)
    return _share_list(session_id)


@router.put("/sessions/{session_id:session}/shares", response_model=list[ShareEntry])
def put_session_shares(session_id: str, body: SharesUpdate, request: Request) -> list[ShareEntry]:
    """Share the chat with exactly these team members, who then read it and
    write in it with its owner. Only a chat started here: a chat app's
    conversation lives in that app.

    Team members only (not contacts, not archived, not the owner). A chat
    that read its owner's own mail (Act as me) is never shared: 409."""
    owner = _require_owner(request, session_id)
    person_ids = sorted(set(body.person_ids))
    if person_ids and _is_channel_namespaced(session_id):
        raise HTTPException(status_code=409, detail="Only a chat started here can be shared.")
    if person_ids and session_mail_private(session_id):
        raise HTTPException(
            status_code=409,
            detail="This chat read your own mail, so it stays yours alone.",
        )
    from openexecutive.people.store import get_person

    for pid in person_ids:
        person = get_person(pid)
        if person is None or person.archived or person.kind != "team" or pid == owner:
            raise HTTPException(status_code=422, detail=f"Can't share with person {pid}")
    added, removed = set_shares(session_id, person_ids, owner)
    if added or removed:
        from openexecutive.audit import log_event

        with _owner_rows(session_id, owner):
            log_event(
                "session_shared",
                f"Chat shared with {len(person_ids)} people (+{len(added)} -{len(removed)})",
                session_id=session_id,
                actor="user",
                details={"by_person_id": owner, "added": added, "removed": removed},
            )
        if removed:
            chat_live.end_for(session_id, set(removed), "removed")
        chat_live.publish(session_id, {"type": "people"})
    return _share_list(session_id)


@router.delete("/sessions/{session_id:session}/shares/me", status_code=status.HTTP_204_NO_CONTENT)
def leave_session(session_id: str, request: Request) -> Response:
    """Leave a chat someone shared with the caller. It goes from their list;
    its owner can add them again."""
    caller, member = _require_chat_access(request, session_id)
    if not member or caller is None or not leave_share(session_id, caller):
        raise HTTPException(status_code=404, detail="Session not found")
    from openexecutive.audit import log_event

    _, owner = get_session_owner(session_id)
    with _owner_rows(session_id, owner):
        log_event(
            "session_shared",
            "Left a shared chat",
            session_id=session_id,
            actor="user",
            details={"by_person_id": caller, "added": [], "removed": [caller]},
        )
    chat_live.end_for(session_id, {caller}, "removed")
    chat_live.publish(session_id, {"type": "people"})
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/sessions/{session_id:session}/export")
def export_session(session_id: str, request: Request) -> Response:
    """The chat as a Markdown file, for anyone in it."""
    _require_chat_access(request, session_id)
    meta = get_session_metadata(session_id)
    if meta is None:
        raise HTTPException(status_code=404, detail="Session not found")
    _, owner = get_session_owner(session_id)
    text = chat_export.to_markdown(meta, owner_person_id=owner)
    return Response(
        content=text,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{chat_export.file_name(meta["title"])}"'
        },
    )


class RewindRequest(BaseModel):
    """The id of the reply being replaced, which must still be the chat's last."""

    last_message_id: int


class RewindResponse(BaseModel):
    """The words of the turn just removed, to send again (Try again) or as
    the starting point of an edit."""

    message: str


@router.post("/sessions/{session_id:session}/rewind", response_model=RewindResponse)
async def rewind_session(session_id: str, body: RewindRequest, request: Request) -> RewindResponse:
    """Take back the chat's last turn so the owner can ask it again, as it
    was (Try again) or edited. The page then sends the message as a normal
    turn, through the same gates as any other.

    Web chats only: a Slack, Telegram or Discord conversation also lives in
    that app, where the reply can't be taken back. 409 while a turn is
    answering in this chat, or when the page's last reply is no longer the
    chat's last (another tab moved on)."""
    owner = _require_owner(request, session_id)
    if _is_channel_namespaced(session_id):
        raise HTTPException(status_code=409, detail="Only a chat started here can be redone.")
    # A message saved without a sender (before sharing) is the owner's.
    if chat_people(session_id) and last_turn_sender(session_id) not in (None, owner):
        # In a shared chat the last message may be someone else's words.
        raise HTTPException(status_code=409, detail="The last message is someone else's, so it can't be redone.")
    lock = await _acquire_session_turn(session_id, 0.5)
    if lock is None:
        raise HTTPException(status_code=409, detail="The Executive is still answering in this chat.")
    try:
        since, until = last_turn_span(session_id, body.last_message_id)
        asked = rewind_last_turn(session_id, body.last_message_id)
    finally:
        _release_session_turn(session_id, lock)
    if asked is None:
        raise HTTPException(status_code=409, detail="This chat has moved on. Reload it and try again.")
    # What the taken-back turn booked to go later and hasn't gone is taken
    # back with it, so the edited message (or asking again) books it once.
    from openexecutive.orchestrator import booked

    took_back = await booked.take_back(owner, session_id, _since(since), _since(until))
    from openexecutive.audit import log_event

    with _owner_rows(session_id, owner):
        log_event(
            "session_rewound",
            f"Last turn taken back (reply {body.last_message_id})",
            session_id=session_id,
            actor="user",
            details={
                "last_message_id": body.last_message_id, "messages": len(asked),
                **({"took_back": [b.booking for b in took_back]} if took_back else {}),
            },
        )
    # Anyone else with the chat open reads it again without the turn.
    chat_live.publish(session_id, {"type": "turn_ended", "turn_key": "rewind"})
    return RewindResponse(message="\n\n".join(asked))


def _since(iso: str | None) -> datetime | None:
    """A stored message time as an aware datetime, or None."""
    if not iso:
        return None
    try:
        when = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


@router.delete("/sessions/{session_id:session}", status_code=status.HTTP_204_NO_CONTENT)
def delete_session_route(session_id: str, request: Request) -> Response:
    _require_session_access(request, session_id)
    deleted = delete_session(session_id)
    # A chat whose row never persisted still counts: dropping its live state
    # is the delete the caller asked for.
    if not forget_session(session_id) and not deleted:
        raise HTTPException(status_code=404, detail="Session not found")
    chat_live.end_for(session_id, None, "deleted")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class MessageFeedback(BaseModel):
    """👍/👎 on one assistant reply; ``null`` clears it."""

    feedback: Literal["up", "down"] | None
    note: str | None = Field(default=None, max_length=500)


@router.post(
    "/sessions/{session_id:session}/messages/{message_id}/feedback",
    status_code=status.HTTP_204_NO_CONTENT,
)
def post_message_feedback(
    session_id: str, message_id: int, body: MessageFeedback, request: Request
) -> Response:
    """Record explicit feedback on an assistant reply.

    Only the session's own caller, or the principal, may rate it: feedback
    feeds per-person learning, so a rating left on someone else's session
    would be read as that person's reaction."""
    caller = _require_session_access(request, session_id)
    if not set_message_feedback(
        session_id, message_id, body.feedback, body.note, by_person_id=caller
    ):
        raise HTTPException(status_code=404, detail="Message not found")

    from openexecutive.audit import log_event

    log_event(
        "attunement",
        f"feedback={body.feedback or 'cleared'} message_id={message_id}",
        session_id=session_id,
        actor="user",
        details={
            "op": "feedback",
            "message_id": message_id,
            "feedback": body.feedback,
            "person_id": caller,
            "has_note": bool(body.note),
        },
    )
    if body.feedback == "down":
        # A thumbs-down is the clearest style signal there is: re-learn the
        # speaker's working style now rather than after the next N messages
        # (still paced and budgeted inside) — but only when they rated a reply
        # to their own message; anyone else's rating is not evidence about them.
        from openexecutive.attunement.style import rated_reply_speaker, schedule_style_pass

        if caller is not None and rated_reply_speaker(session_id, message_id) == caller:
            schedule_style_pass(caller, force=True, session_id=session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# (session_id, last assistant message id, reader in a shared chat) ->
# (monotonic ts, suggestion).
# Keyed on the reply being followed up on, so reopening a session or
# remounting the composer does not re-bill the fast model; a new reply is a
# new key. Single-process, like `_suggested_prompts_cache`.
_FOLLOWUP_TTL_S = 3600
_FOLLOWUP_CACHE_MAX = 512
_followup_cache: dict[tuple[str, int, int | None, tuple[int, ...]], tuple[float, str]] = {}


@router.get("/sessions/{session_id:session}/followup")
async def get_followup_suggestion(session_id: str, request: Request) -> dict[str, Any]:
    """One suggested next message for the chat composer.

    Grounded in the tail of the conversation. ``suggestion`` is null when the
    conversation does not end on a reply, or when the fast model fails — the
    composer then falls back to its static placeholder. Only someone in the
    chat may ask: the suggestion paraphrases the conversation.
    """
    caller, _ = _require_chat_access(request, session_id)

    # In a shared chat the suggestion is the reader's own next message, so
    # it knows who is in it and who is asking (and is kept per reader).
    people = chat_people(session_id)
    names = {pid: name for pid, name, _ in people}
    owner_id = next((pid for pid, _, is_owner in people if is_owner), None)
    messages = load_messages(session_id, with_senders=bool(names))
    last = messages[-1] if messages else None
    if last is None or last.get("role") != "assistant" or not last.get("id"):
        return {"suggestion": None}

    # Who is in the chat is part of the key: sharing or removing someone
    # changes who the suggestion may name, with no new reply.
    key = (session_id, int(last["id"]), caller if names else None, tuple(sorted(names)))
    now = time.monotonic()
    hit = _followup_cache.get(key)
    if hit is not None and (now - hit[0]) < _FOLLOWUP_TTL_S:
        return {"suggestion": hit[1]}

    transcript = chat_route._build_followup_transcript(messages, names, caller, owner_id)
    suggestion = await chat_route._generate_followup_via_llm(transcript)
    if suggestion is not None:
        # Failures are not cached: a transient blip should not pin the
        # static placeholder on this reply for an hour.
        if len(_followup_cache) >= _FOLLOWUP_CACHE_MAX:
            _followup_cache.clear()
        _followup_cache[key] = (now, suggestion)
    return {"suggestion": suggestion}


# A chat that changed topic can move on into a new chat (memory.chat_branch).
# Under the latest reply the web chat asks whether to (``branch-offer``); any
# of the owner's messages can be moved by hand (``move``).

_BRANCH_MAX_EARLIER = 8
_BRANCH_MAX_CHARS = 600
_BRANCH_TTL_S = 3600
# A reply is judged for a new topic only this soon after it was written.
_BRANCH_FRESH_S = 6 * 3600
_branch_cache: dict[tuple[str, int], tuple[float, dict[str, Any] | None]] = {}

_BRANCH_OFFER_SYSTEM = """You read the end of a chat between a person and their executive assistant and decide whether the person's LATEST message started a clearly new topic, one that would be better in a chat of its own.

Answer only with a JSON object: {"new_topic": true|false, "topic": "...", "from_topic": "..."}

new_topic is true only when ALL of these hold:
- The latest message is about a different subject from the EARLIER messages (a different system, matter, person or task), not another side of the same one.
- It makes sense on its own: it does not lean on earlier answers ("that one", "the third", "it", "those", "do the same for").
- The EARLIER messages were about one thing the person could come back to.

Otherwise new_topic is false. When in doubt, false.
topic: the new subject in one to three words, as the person would say it (e.g. "Stripe"). from_topic: what the earlier messages were about, the same way (e.g. "Sentry").
Never answer true for a topic listed under ALREADY OFFERED."""

_BRANCH_MOVE_SYSTEM = """A chat between a person and their executive assistant changed topic, and the MOVED messages are going into a new chat of their own. Write that new chat's title and the background it carries over from the EARLIER messages.

Answer only with a JSON object: {"title": "...", "background": ["...", "..."]}

title: two to five words naming what the MOVED messages are about, in sentence case, no quotes or trailing period (e.g. "Stripe paid subscriptions").
background: at most three short lines (each under 25 words) from the EARLIER messages that someone continuing the MOVED conversation should know. Facts only, plain words. Leave out anything that has nothing to do with the MOVED messages. An empty list is fine."""


def _branch_lines(messages: list[dict[str, Any]]) -> str:
    out: list[str] = []
    for m in messages:
        who = "EXECUTIVE" if m.get("role") == "assistant" else "PERSON"
        text = " ".join(str(m.get("content") or "").split())
        if len(text) > _BRANCH_MAX_CHARS:
            text = text[:_BRANCH_MAX_CHARS] + " […]"
        out.append(f"{who}: {text}")
    return "\n\n".join(out)


def _turn_start(messages: list[dict[str, Any]], reply_index: int) -> int:
    """Index of the first message of the turn answered by the reply at
    ``reply_index``: just after the reply before it (0 when none)."""
    for i in range(reply_index - 1, -1, -1):
        if messages[i].get("role") == "assistant":
            return i + 1
    return 0


class BranchOffer(BaseModel):
    """Start a new chat for this? ``reply_id`` is the reply it shows under,
    and what Move takes from."""

    reply_id: int
    topic: str
    from_topic: str


class BranchOfferResponse(BaseModel):
    offer: BranchOffer | None = None


@router.get("/sessions/{session_id:session}/branch-offer", response_model=BranchOfferResponse)
async def get_branch_offer(session_id: str, request: Request) -> BranchOfferResponse:
    """Whether the chat's latest turn started a clearly new topic, offered
    as a new chat under its reply. At most once per topic in a chat, never
    on the chat's first turn, and only to the chat's owner, who is the one
    who can move it. ``offer`` is null otherwise, and when the fast model
    fails."""
    _require_owner(request, session_id)
    if _is_channel_namespaced(session_id) or chat_route.turn_running(session_id):
        return BranchOfferResponse()
    messages = await asyncio.to_thread(load_messages, session_id)
    if not messages or messages[-1].get("role") != "assistant" or not messages[-1].get("id"):
        return BranchOfferResponse()
    reply_id = int(messages[-1]["id"])
    start = _turn_start(messages, len(messages) - 1)
    earlier = [m for m in messages[:start] if m.get("role") in ("user", "assistant")]
    if not any(m.get("role") == "assistant" for m in earlier):
        return BranchOfferResponse()
    saved = await asyncio.to_thread(chat_branch.saved_offer, session_id, reply_id)
    if saved is not None:
        return BranchOfferResponse(offer=BranchOffer(**saved))
    if await asyncio.to_thread(chat_branch.checked_reply, session_id) >= reply_id:
        # Already judged (offered and answered, or no new topic): an old
        # reply is never asked about again, nor offered weeks later.
        return BranchOfferResponse()
    written = await asyncio.to_thread(chat_branch.reply_written_at, reply_id)
    if written is None or (datetime.now(UTC) - written).total_seconds() > _BRANCH_FRESH_S:
        # Only a reply from just now: an old chat opened for the first time
        # since moves existed never gets an offer under a months-old reply.
        await asyncio.to_thread(chat_branch.note_checked, session_id, reply_id)
        return BranchOfferResponse()
    key = (session_id, reply_id)
    now = time.monotonic()
    hit = _branch_cache.get(key)
    if hit is not None and (now - hit[0]) < _BRANCH_TTL_S:
        return BranchOfferResponse(offer=BranchOffer(**hit[1]) if hit[1] else None)

    offered = await asyncio.to_thread(chat_branch.branch_topics, session_id)
    prompt = (
        f"EARLIER:\n{_branch_lines(earlier[-_BRANCH_MAX_EARLIER:])}\n\n"
        f"LATEST:\n{_branch_lines(messages[start:])}\n\n"
        f"ALREADY OFFERED: {', '.join(offered) if offered else 'none'}"
    )
    data = await chat_route._fast_json_call(_BRANCH_OFFER_SYSTEM, prompt, 120, "branch_offer")
    if data is None:
        # Not cached: a blip shouldn't hide the offer on this reply.
        return BranchOfferResponse()
    offer: dict[str, Any] | None = None
    topic = " ".join(str(data.get("topic") or "").split())[:40]
    from_topic = " ".join(str(data.get("from_topic") or "").split())[:40]
    if (
        data.get("new_topic") is True
        and topic
        and from_topic
        and topic.lower() not in offered
        and topic.lower() != from_topic.lower()
    ):
        offer = {"reply_id": reply_id, "topic": topic, "from_topic": from_topic}
        if not await asyncio.to_thread(chat_branch.note_offer, session_id, offer):
            offer = None  # answered meanwhile (another tab asked too)
    else:
        await asyncio.to_thread(chat_branch.note_checked, session_id, reply_id)
    if len(_branch_cache) >= 512:
        _branch_cache.clear()
    _branch_cache[key] = (now, offer)
    return BranchOfferResponse(offer=BranchOffer(**offer) if offer else None)


@router.post("/sessions/{session_id:session}/branch-offer/keep", status_code=status.HTTP_204_NO_CONTENT)
def keep_branch_offer(session_id: str, request: Request) -> Response:
    """Keep here: the offer goes away, and its topic isn't offered again in
    this chat."""
    _require_owner(request, session_id)
    chat_branch.close_offer(session_id)
    _drop_offer_cache(session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _drop_offer_cache(session_id: str) -> None:
    """Forget the chat's cached offers, once it was answered (kept, moved,
    or a move taken back), so a closed offer never comes back from it."""
    for key in [k for k in _branch_cache if k[0] == session_id]:
        _branch_cache.pop(key, None)


def _carry_turn_marks(from_id: str, to_id: str | None) -> None:
    """What the chat's last turn left waiting on a go, and its flags, belong
    to the moved turn, which is now the other chat's last: they go with it,
    so Approve there still runs them and the old chat never shows them. ``to_id`` None drops them."""
    from openexecutive.orchestrator import outside_content

    prefix = f"{from_id}|"
    for store in (outside_content._HELD, outside_content._FLAGS):
        for key in [k for k in store if k.startswith(prefix)]:
            value = store.pop(key, None)
            if value is not None and to_id is not None:
                store[f"{to_id}|{key[len(prefix):]}"] = value  # type: ignore[assignment]


class MoveRequest(BaseModel):
    """The reply whose turn the move starts at: that turn (the person's
    message and its answer) and everything after it go to the new chat."""

    from_reply_id: int


class MoveResponse(BaseModel):
    session_id: str
    title: str
    move_id: int
    message_count: int


def _fallback_title(messages: list[dict[str, Any]], topic: str | None) -> str:
    if topic:
        return topic[:1].upper() + topic[1:]
    first = next((m for m in messages if m.get("role") == "user"), None)
    words = " ".join(str((first or {}).get("content") or "").split()).split(" ")
    title = " ".join(words[:6]).strip(" ?.!,")
    return (title[:1].upper() + title[1:]) if title else "New chat"


@router.post("/sessions/{session_id:session}/move", response_model=MoveResponse)
async def move_to_new_chat(session_id: str, body: MoveRequest, request: Request) -> MoveResponse:
    """Move a turn and everything after it into a new chat of its own, with
    a short background of the earlier messages carried over and a note left
    behind saying where they went.

    Web chats only, like Try again: a Slack, Telegram or Discord
    conversation also lives in that app. 409 while a turn is answering here,
    or when the reply isn't the chat's or is its first (the move would take
    the whole chat)."""
    owner = _require_owner(request, session_id)
    if _is_channel_namespaced(session_id):
        raise HTTPException(status_code=409, detail="Only a chat started here can be moved.")
    messages = await asyncio.to_thread(load_messages, session_id)
    index = next(
        (i for i, m in enumerate(messages) if m.get("role") == "assistant" and m.get("id") == body.from_reply_id),
        None,
    )
    if index is None:
        raise HTTPException(status_code=409, detail="This chat has moved on. Reload it and try again.")
    start = _turn_start(messages, index)
    earlier, moving = messages[:start], messages[start:]
    if not earlier:
        raise HTTPException(status_code=409, detail="That's the start of the chat, so there's nothing to move it from.")

    if chat_route.turn_running(session_id):
        # Checked again under the lock; this only spares the model call.
        raise HTTPException(status_code=409, detail="The Executive is still answering in this chat.")
    offer = (
        await asyncio.to_thread(chat_branch.saved_offer, session_id, int(messages[-1].get("id") or 0))
        if messages
        else None
    )
    prompt = (
        f"EARLIER:\n{_branch_lines(earlier[-_BRANCH_MAX_EARLIER:])}\n\n"
        f"MOVED:\n{_branch_lines(moving[:_BRANCH_MAX_EARLIER])}"
    )
    data = await chat_route._fast_json_call(_BRANCH_MOVE_SYSTEM, prompt, 300, "branch_move") or {}
    title = " ".join(str(data.get("title") or "").split()).strip(" .\"'")[:80]
    # The offer's topic names only a move from the reply it was made under.
    topic = offer.get("topic") if offer and offer.get("reply_id") == body.from_reply_id else None
    title = title or _fallback_title(moving, topic)
    lines = data.get("background")
    background = [
        " ".join(str(line).split())[:200]
        for line in (lines if isinstance(lines, list) else [])
        if isinstance(line, str) and line.strip()
    ][:3]
    summary = "\n".join(f"- {line}" for line in background)

    lock = await _acquire_session_turn(session_id, 0.5)
    if lock is None:
        raise HTTPException(status_code=409, detail="The Executive is still answering in this chat.")
    import uuid

    new_id = str(uuid.uuid4())
    try:
        # The title and background were written from what the chat held
        # before the lock: a turn that ended meanwhile would move unsummarised.
        now_held = await asyncio.to_thread(load_messages, session_id)
        if not now_held or now_held[-1].get("id") != messages[-1].get("id"):
            raise HTTPException(status_code=409, detail="This chat has moved on. Reload it and try again.")
        moved = await asyncio.to_thread(
            chat_branch.move_turns, session_id, body.from_reply_id, new_id, title, summary, owner
        )
        if moved is not None:
            # The move is saved: the cached chats and held steps follow it
            # first, so nothing best-effort below can leave them behind.
            forget_session(session_id)
            forget_session(new_id)
            _carry_turn_marks(session_id, new_id)
            _drop_offer_cache(session_id)
            try:
                await asyncio.to_thread(chat_branch.close_offer, session_id)
                # A file sent or made earlier is still "the PDF I sent" there.
                from openexecutive.orchestrator import conversation_files

                await asyncio.to_thread(conversation_files.copy, session_id, new_id)
            except Exception:
                logger.warning("sessions.move_followup_failed session_id=%s", session_id, exc_info=True)
    finally:
        _release_session_turn(session_id, lock)
    if moved is None:
        raise HTTPException(status_code=409, detail="This chat has moved on. Reload it and try again.")

    from openexecutive.audit import log_event

    def _log_move() -> None:
        with _owner_rows(session_id, owner):
            log_event(
                "session_moved",
                f"Moved {moved['message_count']} messages to a new chat",
                session_id=session_id,
                actor="user",
                details={"to_session_id": new_id, "from_reply_id": body.from_reply_id, **moved},
            )

    await asyncio.to_thread(_log_move)
    chat_live.publish(session_id, {"type": "turn_ended", "turn_key": "move"})
    return MoveResponse(session_id=new_id, title=title, move_id=moved["move_id"], message_count=moved["message_count"])


class UndoMoveResponse(BaseModel):
    """The chat the messages went back to."""

    session_id: str


@router.post("/sessions/moves/{move_id}/undo", response_model=UndoMoveResponse)
async def undo_move_route(move_id: int, request: Request) -> UndoMoveResponse:
    """Put moved messages back where they were and remove the new chat. Only
    the person who made the move, while they still own the chat it came
    from; anyone else gets the same 404 as for an unknown move. 409 while
    either chat is answering, and once the new chat has moved on (a new
    message there)."""
    move = await asyncio.to_thread(chat_branch.get_move, move_id)
    caller = _resolve_caller_person_id(request)
    if move is None or caller is None or move.get("moved_by") != caller:
        raise HTTPException(status_code=404, detail="Session not found")
    owner = await asyncio.to_thread(_require_owner, request, str(move["from_session_id"]))
    to_id = str(move["to_session_id"])
    from_id = str(move["from_session_id"])
    lock = await _acquire_session_turn(to_id, 0.5)
    if lock is None:
        raise HTTPException(status_code=409, detail="The Executive is still answering in that chat.")
    try:
        back_lock = await _acquire_session_turn(from_id, 0.5)
        if back_lock is None:
            raise HTTPException(status_code=409, detail="The Executive is still answering in this chat.")
        try:
            # The moved turn's held steps go back only while it would be the
            # old chat's last turn again; once that chat moved on, a go
            # there is about its own last turn, so they are dropped.
            moved_on = await asyncio.to_thread(chat_branch.source_moved_on, move)
            back = await asyncio.to_thread(chat_branch.undo_move, move_id)
            if back is not None:
                if moved_on:
                    _carry_turn_marks(to_id, None)
                else:
                    _carry_turn_marks(to_id, back)
                forget_session(to_id)
                forget_session(back)
                # The rest of what a delete clears (files, reviews, repeat
                # asks kept for the new chat); its rows are already gone.
                await asyncio.to_thread(delete_session, to_id)
                _drop_offer_cache(back)
        finally:
            _release_session_turn(from_id, back_lock)
    finally:
        _release_session_turn(to_id, lock)
    if back is None:
        raise HTTPException(status_code=409, detail="That chat has moved on since, so its messages stay there.")
    from openexecutive.audit import log_event

    def _log_undo() -> None:
        with _owner_rows(back, owner):
            log_event(
                "session_move_undone",
                f"Put moved messages back (move {move_id})",
                session_id=back,
                actor="user",
                details={"move_id": move_id, "to_session_id": to_id},
            )

    await asyncio.to_thread(_log_undo)
    chat_live.end_for(to_id, None, "deleted")
    chat_live.publish(back, {"type": "turn_ended", "turn_key": "move"})
    return UndoMoveResponse(session_id=back)
