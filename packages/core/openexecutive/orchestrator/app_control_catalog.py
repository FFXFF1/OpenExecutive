"""What chat can do in the app (``app_control``): chats, topics, documents,
files, alerts, watch suggestions, workflows, memory, departments, skills,
the person's own settings and the three checks (Approvals, Your rules, In
training), plus links to screens.

Each action calls the route its button calls (see ``app_control``), so this
file is wiring: which route, what to send it, what to say after. An action
whose route checks nothing about the caller (its page is the principal's) is
``principal_only``. The one gate decides what waits
(``take_the_lead.in_app``); an action only names its topic, a delete or a
share (``topic``). A change to the checks that holds more (a lower level, a
Waits rule, In training on) goes by the gate like any action, so Careful or In
training holds it too; a route that lets more go on its own (a higher level, a Goes rule, removing a Waits rule, leaving
training) wants the person's own signed request, so it leaves the card their
tap answers.

Not here on purpose: the person's notes ("Keep track of what happens") are
private and read only through ``recall_history``, which marks the chat
private first; account, sign-in, billing and company settings stay on their
screens.
"""
from __future__ import annotations

import asyncio
import inspect
import weakref
from collections.abc import Callable
from functools import partial
from typing import Any

from openexecutive.memory import workspace_settings
from openexecutive.memory.chat_topics import MAX_NOTES_CHARS as _NOTES_MAX
from openexecutive.orchestrator.app_control import (
    Action,
    Item,
    Kind,
    Refused,
    register_action,
    register_kind,
    register_screen,
    with_body,
)


async def _call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Call a route function: await an async one, run a plain one off the
    event loop (FastAPI runs those in its threadpool too)."""
    if inspect.iscoroutinefunction(fn):
        return await fn(*args, **kwargs)
    return await asyncio.to_thread(fn, *args, **kwargs)


def _q(text: str) -> str:
    return f"“{text}”" if text else "it"


def _on(value: str) -> bool:
    v = value.strip().lower()
    if v in ("on", "true", "yes", "enable", "enabled", "1"):
        return True
    if v in ("off", "false", "no", "disable", "disabled", "0"):
        return False
    raise Refused("Say on or off.")


# --------------------------------------------------------------------------- #
# Chats
# --------------------------------------------------------------------------- #


async def _find_chats(request: Any) -> list[Item]:
    from openexecutive.api.routes import sessions

    rows = await _call(sessions.get_sessions, request)
    return [
        Item(
            id=s.session_id, title=s.title or "Untitled chat", detail="pinned" if s.pinned_at else "",
            private=True,
        )
        for s in rows
    ]


async def _chat_title(request: Any, session_id: str) -> str:
    from openexecutive.api.routes import sessions

    summary = await _call(sessions.get_session, session_id, request)
    return str(summary.title or "")


async def _pin_chat(request: Any, session_id: str, pinned: bool) -> str:
    from openexecutive.api.routes import sessions

    summary = await _call(sessions.update_session, session_id, sessions.SessionUpdate(pinned=pinned), request)
    return f"{'Pinned' if pinned else 'Unpinned'} {_q(summary.title)}"


async def _rename_chat(request: Any, session_id: str, value: str) -> str:
    from openexecutive.api.routes import sessions

    summary = await _call(sessions.update_session, session_id, sessions.SessionUpdate(title=value), request)
    return f"Renamed the chat {_q(summary.title)}"


async def _file_chat(request: Any, session_id: str, value: str) -> str:
    from openexecutive.api.routes import sessions

    summary = await _call(
        sessions.update_session, session_id, sessions.SessionUpdate(topic_name=value), request,
    )
    from openexecutive.memory import chat_topics

    # By the id it was filed under (the route cleans the name), read straight
    # from the store: listing topics would start the backfill's model calls.
    caller = sessions._require_caller(request)
    topic = (
        await asyncio.to_thread(chat_topics.owned_topic, caller, summary.topic_id)
        if summary.topic_id is not None else None
    )
    kind = "focus area" if topic is not None and topic["focus"] else "topic"
    return f"Moved {_q(summary.title)} to the {kind} {_q(topic['name'] if topic else value)}"


async def _unfile_chat(request: Any, session_id: str, value: str) -> str:
    from openexecutive.api.routes import sessions
    from openexecutive.memory.session_store import get_session_metadata

    meta = await asyncio.to_thread(get_session_metadata, session_id)
    if meta is not None and meta.get("topic_id") is None:
        raise Refused(f"{_q(str(meta.get('title') or ''))} isn't under a topic or focus area.")

    summary = await _call(
        sessions.update_session, session_id, sessions.SessionUpdate(topic_id=None), request,
    )
    return f"Took {_q(summary.title)} out of its topic"


async def _delete_chat(request: Any, session_id: str, value: str) -> str:
    from openexecutive.api.routes import sessions

    title = await _chat_title(request, session_id)
    await _call(sessions.delete_session_route, session_id, request)
    return f"Deleted the chat {_q(title)}"


def _teammate(name: str) -> Any:
    """The one active team member ``name`` names (full name, first name or
    email), or Refused."""
    from openexecutive.people.store import list_people

    wanted = " ".join(name.lower().split())
    team = [p for p in list_people() if p.kind == "team" and not p.archived and p.id is not None]
    exact = [p for p in team if p.full_name.lower() == wanted or (p.email or "").lower() == wanted]
    found = exact or [p for p in team if wanted and wanted in p.full_name.lower()]
    if not found:
        raise Refused(f"There's nobody on the team called {_q(name)}.")
    if len(found) > 1:
        raise Refused(f"More than one person matches {_q(name)}: {', '.join(p.full_name for p in found[:5])}. Say which.")
    return found[0]


async def _shared_ids(request: Any, session_id: str) -> list[int]:
    from openexecutive.api.routes import sessions

    return [s.person_id for s in await _call(sessions.get_session_shares, session_id, request)]


async def _share_chat(request: Any, session_id: str, value: str) -> str:
    from openexecutive.api.routes import sessions

    person = _teammate(value)
    ids = sorted({*await _shared_ids(request, session_id), person.id})
    await _call(sessions.put_session_shares, session_id, sessions.SharesUpdate(person_ids=ids), request)
    return f"Shared {_q(await _chat_title(request, session_id))} with {person.full_name}"


async def _unshare_chat(request: Any, session_id: str, value: str) -> str:
    from openexecutive.api.routes import sessions

    person = _teammate(value)
    current = await _shared_ids(request, session_id)
    if person.id not in current:
        raise Refused(f"This chat isn't shared with {person.full_name}.")
    ids = [i for i in current if i != person.id]
    await _call(sessions.put_session_shares, session_id, sessions.SharesUpdate(person_ids=ids), request)
    return f"Stopped sharing {_q(await _chat_title(request, session_id))} with {person.full_name}"


# --------------------------------------------------------------------------- #
# Topics and areas
# --------------------------------------------------------------------------- #


async def _topics(request: Any) -> list[Any]:
    from openexecutive.api.routes import sessions

    return list((await sessions.get_topics(request)).topics)


async def _find_topics(request: Any) -> list[Item]:
    return [
        Item(id=str(t.id), title=t.name, detail=", ".join(
            x for x in (
                ("focus area" if t.focus else ""),
                (f"in {t.area}" if t.area else ""),
                ("pinned" if t.pinned_at else ""),
            ) if x
        ), private=True)
        for t in await _topics(request)
    ]


async def _topic_id(request: Any, topic_id: str) -> int:
    try:
        return int(topic_id)
    except ValueError:
        raise Refused("That isn't a topic id. Look it up with find_in_app.") from None


async def _topic_name(request: Any, topic_id: int) -> str:
    return next((t.name for t in await _topics(request) if t.id == topic_id), "")


async def _rename_topic(request: Any, topic_id: str, value: str) -> str:
    from openexecutive.api.routes import sessions

    tid = await _topic_id(request, topic_id)
    topic = await _call(sessions.update_topic, tid, sessions.TopicUpdate(name=value), request)
    return f"Renamed the topic {_q(topic.name)}"


async def _pin_topic(request: Any, topic_id: str, pinned: bool) -> str:
    from openexecutive.api.routes import sessions

    tid = await _topic_id(request, topic_id)
    topic = await _call(sessions.update_topic, tid, sessions.TopicUpdate(pinned=pinned), request)
    return f"{'Pinned' if pinned else 'Unpinned'} the topic {_q(topic.name)}"


async def _merge_topic(request: Any, topic_id: str, value: str) -> str:
    from openexecutive.api.routes import sessions

    tid = await _topic_id(request, topic_id)
    wanted = value.strip().lower()
    topics = await _topics(request)
    into = [t for t in topics if t.id != tid and (str(t.id) == wanted or t.name.lower() == wanted)]
    if len(into) != 1:
        raise Refused(f"There's no other topic called {_q(value)}.")
    name = await _topic_name(request, tid)
    await _call(sessions.merge_topic, tid, sessions.TopicMerge(into_id=into[0].id), request)
    return f"Moved the chats in {_q(name)} into {_q(into[0].name)}"


async def _remove_topic(request: Any, topic_id: str, value: str) -> str:
    from openexecutive.api.routes import sessions

    tid = await _topic_id(request, topic_id)
    name = await _topic_name(request, tid)
    await _call(sessions.ungroup_topic, tid, request)
    return f"Removed the topic {_q(name)}. Its chats are still there"


# Focus areas: a topic the person made one (memory.chat_topics), with notes,
# documents and people its chats keep in mind. Each action calls the route the
# focus area's page calls, so it is the caller's own, as there.


async def _make_focus_area(request: Any, item_id: str, value: str) -> str:
    from openexecutive.api.routes import sessions
    from openexecutive.memory.chat_topics import MAX_TOPIC_CHARS

    if len(value) > MAX_TOPIC_CHARS:
        raise Refused(f"A focus area's name is at most {MAX_TOPIC_CHARS} characters. Pick a shorter one.")
    area = await _call(sessions.create_focus_area, sessions.FocusAreaCreate(name=value), request)
    return f"Made the focus area {_q(area.name)}"


async def _set_focus(request: Any, topic_id: str, focus: bool) -> str:
    from openexecutive.api.routes import sessions

    tid = await _topic_id(request, topic_id)
    area = await _call(sessions.update_focus_area, tid, sessions.FocusAreaUpdate(focus=focus), request)
    if focus:
        return f"Made {_q(area.name)} a focus area"
    return f"Made {_q(area.name)} a plain topic again"


# A turn runs its tool calls together, so "add Ben and Alice" is two calls at
# once: each add or remove reads the list and writes it back under its topic's
# lock, or one would overwrite the other.
# Weak: a lock lives only while a call holds or waits on it. Per event loop:
# the chat apps' bots run their own, and a lock can only be awaited on one.
_FOCUS_LOCKS: weakref.WeakValueDictionary[tuple[int, str], asyncio.Lock] = weakref.WeakValueDictionary()


def _focus_lock(topic_id: str) -> asyncio.Lock:
    topic = topic_id.strip()
    topic = str(int(topic)) if topic.isdigit() else topic
    key = (id(asyncio.get_running_loop()), topic)
    lock = _FOCUS_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _FOCUS_LOCKS[key] = lock
    return lock


async def _focus_area(request: Any, topic_id: str) -> Any:
    from openexecutive.api.routes import sessions

    return await _call(sessions.get_focus_area, await _topic_id(request, topic_id), request)


async def _update_focus_area(request: Any, area: Any, promote: bool = False, **change: Any) -> Any:
    """One PATCH, so a refused input changes nothing. ``promote``: notes,
    documents and people are what a focus area is, so adding them to a plain
    topic makes it one, in the same write, so its chats read them. Taking
    something off never does."""
    from openexecutive.api.routes import sessions

    if promote and not area.focus:
        change["focus"] = True
    return await _call(sessions.update_focus_area, area.id, sessions.FocusAreaUpdate(**change), request)


async def _add_focus_notes(request: Any, topic_id: str, value: str) -> str:
    async with _focus_lock(topic_id):
        return await _add_focus_notes_locked(request, topic_id, value)


async def _add_focus_notes_locked(request: Any, topic_id: str, value: str) -> str:
    area = await _focus_area(request, topic_id)
    from openexecutive.memory import chat_topics

    notes = "\n\n".join(n for n in (area.notes.strip(), value.strip()) if n)
    # set_notes cuts at the limit, which would drop what was just added.
    if len(notes) > max(chat_topics.MAX_NOTES_CHARS, len(area.notes)):
        raise Refused(
            f"The notes on {_q(area.name)} have no room for that. Ask the person what to cut, or show "
            "them a shorter version and replace the notes (replace_focus_area_notes) once they agree."
        )
    await _update_focus_area(request, area, promote=True, notes=notes)
    return f"Added notes to {_q(area.name)}"


async def _set_focus_notes(request: Any, topic_id: str, value: str) -> str:
    async with _focus_lock(topic_id):
        area = await _focus_area(request, topic_id)
        await _update_focus_area(request, area, promote=True, notes=value)
    return f"Changed the notes on {_q(area.name)}"


def _focus_person(request: Any, name: str) -> Any:
    """The one person ``name`` names whom the caller may put on a focus area
    (the team, and for the principal their contacts: ``person_for``), or
    Refused. Nobody else is named back, matched or not."""
    from openexecutive.api.routes import sessions
    from openexecutive.memory import chat_topics
    from openexecutive.people.store import list_people

    caller = sessions._require_caller(request)
    wanted = " ".join(name.lower().split())
    named = [
        p for p in list_people(include_contacts=True)
        if p.id is not None and not p.archived
        and (wanted == (p.email or "").lower() or (wanted and wanted in p.full_name.lower()))
    ]
    # Who they may see is checked only for the few the name matched.
    seen = [p for p in named if p.id is not None and chat_topics.person_for(caller, p.id) is not None]
    exact = [p for p in seen if p.full_name.lower() == wanted or (p.email or "").lower() == wanted]
    found = exact or seen
    if not found:
        raise Refused(f"There's nobody on People called {_q(name)}.")
    if len(found) > 1:
        raise Refused(f"More than one person matches {_q(name)}: {', '.join(p.full_name for p in found[:5])}. Say which.")
    return found[0]


async def _add_focus_person(request: Any, topic_id: str, value: str) -> str:
    async with _focus_lock(topic_id):
        return await _add_focus_person_locked(request, topic_id, value)


async def _add_focus_person_locked(request: Any, topic_id: str, value: str) -> str:
    area = await _focus_area(request, topic_id)
    person = await asyncio.to_thread(_focus_person, request, value)
    ids = [p.id for p in area.people]
    if person.id not in ids or not area.focus:
        await _update_focus_area(request, area, promote=True, people=sorted({*ids, person.id}))
    return f"Added {person.full_name} to {_q(area.name)}"


async def _remove_focus_person(request: Any, topic_id: str, value: str) -> str:
    async with _focus_lock(topic_id):
        return await _remove_focus_person_locked(request, topic_id, value)


async def _remove_focus_person_locked(request: Any, topic_id: str, value: str) -> str:
    area = await _focus_area(request, topic_id)
    wanted = " ".join(value.lower().split())
    gone = [p for p in area.people if p.name.lower() == wanted] or [p for p in area.people if wanted in p.name.lower()]
    if len(gone) != 1:
        on = ", ".join(p.name for p in area.people) or "nobody"
        raise Refused(f"Say which person to take off {_q(area.name)}. It has {on}.")
    ids = [p.id for p in area.people if p.id != gone[0].id]
    await _update_focus_area(request, area, people=ids)
    return f"Took {gone[0].name} off {_q(area.name)}"


async def _add_focus_file(request: Any, topic_id: str, value: str) -> str:
    async with _focus_lock(topic_id):
        return await _add_focus_file_locked(request, topic_id, value)


def _same_name(a: str) -> str:
    return " ".join(a.lower().split())


def _stored_name(value: str, names: Any) -> str:
    """The stored file name ``value`` means, matched as the model writes it
    (case and spacing aside); ``value`` itself when none matches."""
    return next((n for n in names if _same_name(n) == _same_name(value)), value)


async def _add_focus_file_locked(request: Any, topic_id: str, value: str) -> str:
    from openexecutive.api.routes import sessions

    area = await _focus_area(request, topic_id)
    files = [f.filename for f in area.files]
    value = _stored_name(value, [*files, *await asyncio.to_thread(sessions._company_doc_names)])
    if value not in files or not area.focus:
        # The route checks it is one of the company's documents before it
        # writes anything.
        await _update_focus_area(request, area, promote=True, files=[*files, value] if value not in files else files)
    return f"Added {_q(value)} to {_q(area.name)}"


async def _remove_focus_file(request: Any, topic_id: str, value: str) -> str:
    async with _focus_lock(topic_id):
        return await _remove_focus_file_locked(request, topic_id, value)


async def _remove_focus_file_locked(request: Any, topic_id: str, value: str) -> str:
    area = await _focus_area(request, topic_id)
    files = [f.filename for f in area.files]
    value = _stored_name(value, files)
    if value not in files:
        raise Refused(f"{_q(area.name)} has no document called {_q(value)}. It has {', '.join(files) or 'none'}.")
    await _update_focus_area(request, area, files=[f for f in files if f != value])
    return f"Took {_q(value)} off {_q(area.name)}"


async def _not_a_focus_area(request: Any, topic_id: str, value: str) -> str:
    """Before any card: a focus area goes with its notes, documents and
    people, which is a delete (``delete_focus_area``), so the one gate weighs
    it as one."""
    area = await _focus_area(request, topic_id)
    if area.focus:
        raise Refused(f"{_q(area.name)} is a focus area. Use delete_focus_area: it removes its notes too.")
    return value


async def _plain_keeps_it(request: Any, topic_id: str, value: str) -> str:
    """Before any card: a focus area with no chat, made plain, is dropped with
    its notes the next time topics are listed, so that is delete_focus_area."""
    area = await _focus_area(request, topic_id)
    if area.focus and area.chat_count == 0:
        raise Refused(
            f"{_q(area.name)} has no chats, so as a plain topic it would go with its notes. "
            "Use delete_focus_area for that."
        )
    return value


async def _remove_plain_topic(request: Any, topic_id: str, value: str) -> str:
    # Checked again at the run: a card tapped later may find it a focus area now.
    await _not_a_focus_area(request, topic_id, value)
    return await _remove_topic(request, topic_id, value)


async def _make_plain(request: Any, topic_id: str, value: str) -> str:
    await _plain_keeps_it(request, topic_id, value)
    return await _set_focus(request, topic_id, False)


async def _delete_focus_area(request: Any, topic_id: str, value: str) -> str:
    from openexecutive.api.routes import sessions

    area = await _focus_area(request, topic_id)
    await _call(sessions.ungroup_topic, area.id, request)
    return f"Deleted the focus area {_q(area.name)}. Its chats are still there"


async def _find_areas(request: Any) -> list[Item]:
    areas = sorted({t.area for t in await _topics(request) if t.area})
    return [Item(id=a, title=a, private=True) for a in areas]


async def _rename_area(request: Any, area: str, value: str) -> str:
    from openexecutive.api.routes import sessions

    await _call(sessions.rename_area, sessions.AreaRename(area=area, name=value), request)
    return f"Renamed the area {_q(area)} to {_q(value)}"


async def _ungroup_area(request: Any, area: str, value: str) -> str:
    from openexecutive.api.routes import sessions

    await _call(sessions.ungroup_area, sessions.AreaUngroup(area=area), request)
    return f"Took the topics out of {_q(area)}"


# --------------------------------------------------------------------------- #
# Made for you (the /artifacts page) and uploaded files
# --------------------------------------------------------------------------- #


async def _find_documents(request: Any) -> list[Item]:
    from openexecutive.api.routes import artifacts

    active = (await artifacts.list_artifacts(request, limit=200, archived=False))["artifacts"]
    archived = (await artifacts.list_artifacts(request, limit=100, archived=True))["artifacts"]
    return [Item(id=a.id, title=a.title, detail=a.format_label) for a in active] + [
        Item(id=a.id, title=a.title, detail="archived") for a in archived
    ]


async def _document_title(request: Any, composite_id: str) -> str:
    from openexecutive.api.routes import artifacts

    return str((await artifacts.get_artifact(composite_id, request)).title)


async def _archive_document(request: Any, composite_id: str, value: str) -> str:
    from openexecutive.api.routes import artifacts

    title = await _document_title(request, composite_id)
    await artifacts.archive_artifact(composite_id, request)
    return f"Archived {_q(title)}"


async def _restore_document(request: Any, composite_id: str, value: str) -> str:
    from openexecutive.api.routes import artifacts

    title = await _document_title(request, composite_id)
    await artifacts.restore_artifact(composite_id, request)
    return f"Restored {_q(title)}"


async def _delete_document(request: Any, composite_id: str, value: str) -> str:
    from openexecutive.api.routes import artifacts

    title = await _document_title(request, composite_id)
    await artifacts.delete_artifact(composite_id, request)
    return f"Deleted {_q(title)}"


async def _find_files(request: Any) -> list[Item]:
    from openexecutive.api.routes import documents

    docs = (await documents.list_documents(request))["documents"]
    return [Item(id=d["filename"], title=d["filename"]) for d in docs]


async def _delete_file(request: Any, filename: str, value: str) -> str:
    from openexecutive.api.routes import documents

    await documents.delete_document(filename, request)
    return f"Deleted the file {_q(filename)}"


_SOURCES = {"drive": "Google Drive", "onedrive": "OneDrive", "notion": "Notion"}


async def _find_sources(request: Any) -> list[Item]:
    from openexecutive.api.routes import documents

    return [Item(id=s, title=label) for s, label in _SOURCES.items() if documents._source_enabled(s)]


async def _sync_source(request: Any, source: str, value: str) -> str:
    from openexecutive.api.routes import documents

    if source not in _SOURCES:
        raise Refused("That isn't a connected source.")
    await documents.sync_source(source)  # type: ignore[arg-type]
    return f"Started syncing {_SOURCES[source]}"


# --------------------------------------------------------------------------- #
# Alerts: only the cards the server showed or found this turn (ack_alert's rule)
# --------------------------------------------------------------------------- #


def _trusted_alert_ids() -> set[int]:
    from openexecutive.orchestrator.schedule_tools import current_session

    session = current_session.get()
    return {int(i) for i in (getattr(session, "trusted_alert_ids", None) or set())}


async def _find_alerts(request: Any) -> list[Item]:
    from openexecutive.alerts import store

    items = []
    for alert_id in sorted(_trusted_alert_ids()):
        alert = store.get_alert(alert_id)
        if alert is not None and alert.status in ("unread", "read"):
            items.append(Item(id=str(alert_id), title=alert.headline))
    return items


async def _snooze_alert(request: Any, alert_id: str, value: str) -> str:
    from openexecutive.api.routes import alerts

    try:
        aid = int(alert_id)
    except ValueError:
        raise Refused("That isn't an alert id.") from None
    if aid not in _trusted_alert_ids():
        raise Refused("I can only snooze a card you were shown here. Look it up with find_alerts first.")
    until = workspace_settings.company_time(value)
    if until is None:
        raise Refused("Give the time as a date and time in the company's time zone, e.g. 2026-10-20T09:00.")
    alert = await _call(alerts.snooze_alert, aid, alerts.SnoozeBody(until=until), request)
    local = until.astimezone(workspace_settings.get_user_timezone())
    when = f"{local:%b} {local.day}, {local:%H:%M} ({local.tzname()})"
    return f"Snoozed {_q(alert.headline)} until {when}"


async def _prepare_clear_all(request: Any, item_id: str, value: str) -> str:
    ids = sorted(_trusted_alert_ids())
    if not ids:
        raise Refused("There are no cards in front of us to clear. Open Today first.")
    return ",".join(str(i) for i in ids[:500])


async def _clear_alerts(request: Any, item_id: str, value: str) -> str:
    from openexecutive.api.routes import alerts

    ids = [int(i) for i in value.split(",") if i.strip().isdigit()]
    if not ids:
        raise Refused("There are no cards to clear.")
    done = await _call(alerts.bulk_ack_alerts, alerts.BulkAckBody(status="ack", alert_ids=ids), request)
    return f"Cleared {done.count} card{'' if done.count == 1 else 's'}"


# --------------------------------------------------------------------------- #
# Watch suggestions (the principal's watch list)
# --------------------------------------------------------------------------- #


async def _find_watch_suggestions(request: Any) -> list[Item]:
    from openexecutive.api.routes import watchlist

    out = []
    for w in await _call(watchlist.list_watchlist, request):
        try:
            watchlist._pending_suggestion_or_409(w.slug)
        except Exception:
            continue
        out.append(Item(id=w.slug, title=w.target, detail=(w.notes or "")[:120]))
    return out


async def _approve_watch(request: Any, slug: str, value: str) -> str:
    from openexecutive.api.routes import watchlist

    item = await _call(watchlist.approve_watchlist_suggestion, slug)
    return f"Now watching {_q(item.target)}"


async def _decline_watch(request: Any, slug: str, value: str) -> str:
    from openexecutive.api.routes import watchlist

    await _call(watchlist.decline_watchlist_suggestion, slug, None)
    return f"Declined watching {_q(slug)}"


# --------------------------------------------------------------------------- #
# Workflows and their runs
# --------------------------------------------------------------------------- #


async def _find_workflows(request: Any) -> list[Item]:
    from openexecutive.api.routes import workflows

    defs = (await workflows.list_custom_workflows(request))["definitions"]
    return [
        Item(id=d["name"], title=d.get("title") or d["name"], detail="on" if d.get("is_active") else "off")
        for d in defs
    ]


async def _workflow_title(name: str) -> str:
    from openexecutive.workflows import workflow_label

    return workflow_label(name)


async def _turn_workflow(request: Any, name: str, on: bool) -> str:
    from openexecutive.api.routes import workflows

    defn = await workflows.activate_custom_workflow(name, with_body(request, {"is_active": on}))
    title = defn.get("title") or name
    return f"Turned {_q(title)} {'on' if on else 'off'}"


async def _change_workflow(request: Any, name: str, value: str) -> str:
    from openexecutive.orchestrator import workflow_change

    return await workflow_change.run(request, name, value)


async def _prepare_delete_workflow(request: Any, name: str, value: str) -> str:
    """Refuse before a card is made: only its creator or the principal deletes it."""
    from openexecutive.api.routes import workflows

    if not workflows._may_delete(name, request):
        raise Refused("Only the person who created this workflow or the principal can delete it.")
    return value


async def _delete_workflow(request: Any, name: str, value: str) -> str:
    from openexecutive.api.routes import workflows

    title = await _workflow_title(name)
    await workflows.delete_custom_workflow(name, request)
    return f"Deleted the workflow {_q(title)}"


async def _find_runs(request: Any) -> list[Item]:
    from openexecutive.api.routes import workflows

    runs = (await workflows.list_workflow_runs(request, limit=50))["runs"]
    return [
        Item(id=r["run_id"], title=r.get("title") or r.get("workflow_name") or r["run_id"], detail=str(r.get("status") or ""))
        for r in runs
    ]


async def _run_title(request: Any, run_id: str) -> str:
    from openexecutive.api.routes import workflows

    run = await workflows.get_workflow_run(run_id, request)
    return str(run.get("title") or run.get("workflow_name") or run_id)


async def _rerun(request: Any, run_id: str, value: str) -> str:
    from openexecutive.api.routes import workflows

    title = await _run_title(request, run_id)
    await _call(workflows.rerun_workflow_run, run_id, request)
    return f"Started {_q(title)} again"


async def _decide_run(request: Any, run_id: str, decision: str) -> str:
    from openexecutive.api.routes import workflows

    title = await _run_title(request, run_id)
    await workflows.decide_workflow_run(run_id, with_body(request, {"decision": decision}))
    return f"{'Approved' if decision == 'approve' else 'Turned down'} the waiting step in {_q(title)}"


async def _delete_run(request: Any, run_id: str, value: str) -> str:
    from openexecutive.api.routes import workflows

    title = await _run_title(request, run_id)
    await workflows.delete_workflow_run(run_id, request)
    return f"Deleted the run {_q(title)}"


# --------------------------------------------------------------------------- #
# Memory: past decisions, initiatives and advice; suggested facts
# --------------------------------------------------------------------------- #


async def _find_memories(request: Any) -> list[Item]:
    from openexecutive.api.routes import episodic
    from openexecutive.api.routes.today import _Owners

    items = [
        Item(id=f"decision:{d.id}", title=d.summary[:120], detail="decision", private=bool(d.private))
        for d in await _call(episodic.get_decisions, request)
    ]
    items += [
        Item(id=f"initiative:{i.id}", title=i.title[:120], detail=f"initiative, {i.status}")
        for i in await _call(episodic.get_initiatives)
    ]
    # Advice from someone's own chat is theirs (``api.own_rows``): only they see it.
    owners = _Owners()
    items += [
        Item(
            id=f"advice:{a.id}", title=(a.query_summary or a.advice_summary)[:120], detail="advice",
            private=owners.of_session(a.session_id or None, department=a.department or None) is not None,
        )
        for a in await _call(episodic.get_advice_list, request)
    ]
    return items


def _memory_ref(ref: str) -> tuple[str, int]:
    kind, _, raw = ref.partition(":")
    if kind not in ("decision", "initiative", "advice") or not raw.isdigit():
        raise Refused("That isn't a memory id. Look it up with find_in_app.")
    return kind, int(raw)


async def _edit_memory(request: Any, ref: str, value: str) -> str:
    from openexecutive.api.routes import episodic

    kind, mid = _memory_ref(ref)
    if kind == "decision":
        await _call(episodic.patch_decision, mid, episodic.DecisionUpdate(summary=value), request)
    elif kind == "initiative":
        await _call(episodic.patch_initiative, mid, episodic.InitiativeUpdate(summary=value), request)
    else:
        await _call(episodic.patch_advice, mid, episodic.AdviceUpdate(advice_summary=value), request)
    return f"Updated the {kind}"


async def _delete_memory(request: Any, ref: str, value: str) -> str:
    from openexecutive.api.routes import episodic

    kind, mid = _memory_ref(ref)
    if kind == "decision":
        await _call(episodic.remove_decision, mid, request)
    elif kind == "advice":
        await _call(episodic.remove_advice, mid, request)
    else:
        await _call(episodic.remove_initiative, mid, request)
    return f"Deleted the {kind} from memory"


async def _find_decisions(request: Any) -> list[Item]:
    """The decisions the speaker can share or take back: their own."""
    from openexecutive.api.routes import episodic

    return [
        Item(
            id=str(d.id), title=d.summary[:120],
            detail="private to you" if d.private else "shared with the team",
            private=bool(d.private),
        )
        for d in await _call(episodic.get_decisions, request)
        if d.can_share or d.can_make_private
    ]


async def _share_decision(request: Any, item_id: str, shared: bool) -> str:
    from openexecutive.api.routes import episodic

    if not item_id.isdigit():
        raise Refused("That isn't a decision id. Look it up with find_in_app.")
    await _call(
        episodic.share_decision_route, int(item_id), episodic.DecisionShare(shared=shared), request
    )
    if not shared:
        return "Made the decision private: only they see it now"
    return "Shared the decision with the team"


async def _find_suggested_facts(request: Any) -> list[Item]:
    from openexecutive.api.routes import episodic

    page = await _call(episodic.get_facts, request, include_inactive=True, limit=200)
    return [
        Item(id=str(f.id), title=f"{f.subject}: {f.statement}"[:160], detail="waiting for your OK")
        for f in page.facts if f.status == "proposed"
    ]


async def _review_fact(request: Any, fact_id: str, approve: bool) -> str:
    from openexecutive.api.routes import episodic

    if not fact_id.isdigit():
        raise Refused("That isn't a fact id.")
    if approve:
        fact = await _call(episodic.approve_standing_fact, int(fact_id), request)
        return f"Approved the fact {_q(fact.subject)}"
    fact = await _call(episodic.decline_standing_fact, int(fact_id), request, None)
    return f"Declined the fact {_q(fact.subject)}"


# --------------------------------------------------------------------------- #
# Departments and skills
# --------------------------------------------------------------------------- #


async def _find_departments(request: Any) -> list[Item]:
    from openexecutive.api.routes import departments

    return [Item(id=d.config.slug, title=d.config.title) for d in await _call(departments.list_departments)]


async def _add_department(request: Any, item_id: str, value: str) -> str:
    from openexecutive.api.routes import departments

    made = await _call(departments.create_department, departments.DepartmentCreate(title=value))
    return f"Added the department {_q(made.config.title)}"


async def _rename_department(request: Any, slug: str, value: str) -> str:
    from openexecutive.api.routes import departments

    await _call(departments.patch_department, slug, departments.DepartmentPatch(title=value))
    return f"Renamed the department {_q(value)}"


async def _delete_department(request: Any, slug: str, value: str) -> str:
    from openexecutive.api.routes import departments

    title = (await _call(departments.get_department, slug)).config.title
    await _call(departments.delete_department, slug)
    return f"Deleted the department {_q(title)}"


async def _find_skills(request: Any) -> list[Item]:
    from openexecutive.api.routes import skills

    listed = await skills.list_all_skills(include_hidden=True)
    return [Item(id=s.name, title=s.name, detail="hidden" if s.hidden else s.source) for s in listed.skills]


async def _delete_skill(request: Any, name: str, value: str) -> str:
    from openexecutive.api.routes import skills

    await skills.delete_skill_endpoint(name, request)
    return f"Removed the skill {_q(name)}"


async def _restore_skill(request: Any, name: str, value: str) -> str:
    from openexecutive.api.routes import skills

    await skills.restore_skill_endpoint(name, request)
    return f"Restored the skill {_q(name)}"


# --------------------------------------------------------------------------- #
# The person's own settings
# --------------------------------------------------------------------------- #

# id → what the person calls it
_SETTINGS: dict[str, str] = {
    "quiet_hours": "Quiet hours",
    "delivery": "How messages arrive (instant or digest)",
    "urgent_through": "Let urgent things through quiet hours",
    "act_as_me": "As you",
    "inbox_drafts": "Draft replies to your inbox",
    "as_me_training": "In training",
}


async def _find_settings(request: Any) -> list[Item]:
    from openexecutive.api.routes import delegation, notifications

    items = []
    try:
        n = await _call(notifications.get_notifications, request)
        q = n.quiet_hours
        items += [
            Item(id="quiet_hours", title=_SETTINGS["quiet_hours"], detail=f"{q.start}-{q.end}" if q.enabled else "off"),
            Item(id="delivery", title=_SETTINGS["delivery"], detail=n.delivery),
            Item(id="urgent_through", title=_SETTINGS["urgent_through"], detail="on" if n.urgent_through else "off"),
        ]
    except Exception:
        pass
    try:
        d = await delegation.get_delegation(request)
        state = d.model_dump()
        items.append(Item(id="act_as_me", title=_SETTINGS["act_as_me"], detail="on" if state.get("enabled") else "off"))
        items.append(Item(id="inbox_drafts", title=_SETTINGS["inbox_drafts"]))
    except Exception:
        pass
    try:
        from openexecutive.api.routes import take_the_lead as lead_route

        lead = await _call(lead_route.get_take_the_lead, request)
        items.append(Item(id="as_me_training", title=_SETTINGS["as_me_training"],
                          detail="on" if lead.training else "off"))
    except Exception:
        pass
    return items


def _quiet_hours(value: str, current: Any) -> Any:
    from openexecutive.people.notifications import QuietHours

    v = value.strip().lower()
    if v in ("off", "none", "no"):
        return current.model_copy(update={"enabled": False})
    start, sep, end = v.replace(" to ", "-").replace("–", "-").partition("-")
    if not sep:
        raise Refused("Give quiet hours as start-end in 24-hour time, e.g. 22:00-07:00, or off.")
    try:
        return QuietHours(enabled=True, start=start.strip(), end=end.strip(), days=current.days)
    except ValueError:
        raise Refused("Give quiet hours as start-end in 24-hour time, e.g. 22:00-07:00, or off.") from None


async def _change_setting(request: Any, setting: str, value: str) -> str:
    from openexecutive.api.routes import delegation, notifications

    label = _SETTINGS.get(setting)
    if label is None:
        raise Refused("That isn't a setting I can change.")
    if setting in ("quiet_hours", "delivery", "urgent_through"):
        n = await _call(notifications.get_notifications, request)
        quiet, delivery, urgent = n.quiet_hours, n.delivery, n.urgent_through
        if setting == "quiet_hours":
            quiet = _quiet_hours(value, quiet)
            said = f"{quiet.start}-{quiet.end}" if quiet.enabled else "off"
        elif setting == "delivery":
            if value.strip().lower() not in ("instant", "digest"):
                raise Refused("Say instant or digest.")
            delivery = value.strip().lower()
            said = delivery
        else:
            urgent = _on(value)
            said = "on" if urgent else "off"
        await _call(notifications.update_notifications, request, notifications.NotificationsUpdate(
            quiet_hours=quiet, delivery=delivery, urgent_through=urgent, timezone=n.timezone,
        ))
        return f"Set {label} to {said}"
    on = _on(value)
    if on and setting in _AS_YOU:
        # Why it couldn't work is said now, so no card is left that can only fail.
        if await _call(delegation.check_can_turn_on, request, inbox=setting == "inbox_drafts"):
            return f"{label} is already on"
        _own_tap(f"Turning {label} on takes your tap.")
    if setting == "act_as_me":
        await delegation.update_delegation(request, delegation.DelegationUpdate(enabled=on))
    elif setting == "inbox_drafts":
        await delegation.update_delegation_inbox(request, delegation.InboxUpdate(enabled=on))
    else:
        from openexecutive.api.routes import take_the_lead as lead_route

        await _signed(lead_route.update_take_the_lead, request, lead_route.LeadUpdate(training=on))
    return f"Turned {label} {'on' if on else 'off'}"


# Turning these on lets the Executive write, or reply, as the person.
_AS_YOU = frozenset({"act_as_me", "inbox_drafts"})


def _own_tap(message: str) -> None:
    """From a chat turn, say in the words ``app_control`` reads as "leave a
    card" that this takes the person's own signed request, as raising
    Approvals does. Their tap on the card is that request; outside a chat
    turn it does nothing."""
    from fastapi import HTTPException

    from openexecutive.delegation.verified import SIGNING_REQUIRED, in_chat_turn

    if in_chat_turn():
        raise HTTPException(status_code=409, detail={"code": SIGNING_REQUIRED, "message": message})


async def _signed(fn: Callable[..., Any], *args: Any) -> Any:
    """Call a route that lets more go only for a signed request. From a chat
    turn it refuses (``verified.from_chat``); say so in the words
    ``app_control`` reads as "leave a card", so the person's tap does it."""
    from fastapi import HTTPException

    from openexecutive.delegation.verified import SIGNING_REQUIRED, in_chat_turn

    try:
        return await _call(fn, *args)
    except HTTPException as exc:
        # Only the route's refusal for want of a signed request: a 409 for
        # anything else (a rule already there, a full list) says so as is.
        signing = SIGNING_REQUIRED in str(exc.detail) or "signed sign-in" in str(exc.detail)
        if exc.status_code == 409 and signing and in_chat_turn():
            raise HTTPException(status_code=409, detail={"code": SIGNING_REQUIRED, "message": exc.detail}) from None
        raise


# --------------------------------------------------------------------------- #
# Approvals and Your rules (Delegate, Approvals): the level and the rules
# that decide what goes on its own (orchestrator.levels, take_the_lead)
# --------------------------------------------------------------------------- #

# The level's id → what the person calls it, from holding most to least.
_LEVELS: dict[str, str] = {"ask": "Careful", "outsiders": "Balanced", "trust": "Hands-off"}
APPROVALS_ID = "approvals"


def _level_of(value: str) -> str:
    v = " ".join(value.strip().lower().replace("-", " ").split())
    for mode, name in _LEVELS.items():
        if v in (mode, name.lower().replace("-", " ")):
            return mode
    raise Refused("Say Careful, Balanced or Hands-off.")


async def _find_approvals(request: Any) -> list[Item]:
    from openexecutive.api.routes import executive

    out = await _call(executive.get_outside_content, request)
    return [Item(id=APPROVALS_ID, title="Approvals", detail=_LEVELS.get(out.mode, out.mode))]


async def _prepare_level(request: Any, item_id: str, value: str) -> str:
    """The level's name, so the card says it plainly; Refused for anything else."""
    return _LEVELS[_level_of(value)]


async def _set_level(request: Any, item_id: str, value: str) -> str:
    from openexecutive.api.routes import executive
    from openexecutive.orchestrator import outside_mode

    mode = _level_of(value)
    order = list(_LEVELS)
    if order.index(mode) > order.index(outside_mode.stored_mode()):
        # Letting more go is the owner's tap, never the turn: a turn that
        # began on Hands-off (or a level lowered since it began) would
        # otherwise raise it again on its own.
        _own_tap("Raising Approvals takes your tap.")
    await _call(executive.set_outside_content, request, executive.OutsideContentIn.model_validate({"mode": mode}))
    return f"Set Approvals to {_LEVELS[mode]}"


_RULE_KINDS = {"person": "person", "domain": "domain", "words": "words", "amount": "amount", "topic": "topic"}


def _rule_parts(value: str) -> tuple[str, str]:
    """``person: Dana``, ``domain: acme.com``, ``words: invoice``,
    ``amount: 500``, ``topic: share`` → (kind, what), as the rule stores it."""
    from openexecutive.orchestrator import take_the_lead

    kind, sep, what = value.partition(":")
    kind = kind.strip().lower()
    if not sep or kind not in _RULE_KINDS or not what.strip():
        raise Refused(
            "Give the rule as person: <name or email>, domain: <example.com>, words: <words>, amount: <number> "
            "or topic: <money, contracts, people_decisions, delete, share, someone_new or big_send>."
        )
    try:
        return _RULE_KINDS[kind], take_the_lead.clean_rule(_RULE_KINDS[kind], what)
    except take_the_lead.RuleError as exc:
        raise Refused(str(exc)) from None


async def _prepare_rule(request: Any, item_id: str, value: str) -> str:
    """The rule as it will be stored, so the card shows what a tap adds."""
    kind, what = _rule_parts(value)
    return f"{kind}: {what}"


async def _prepare_goes_rule(request: Any, item_id: str, value: str) -> str:
    kind, what = _rule_parts(value)
    if kind == "words":
        raise Refused("A words rule can only wait for you.")
    return f"{kind}: {what}"


async def _find_rules(request: Any) -> list[Item]:
    from openexecutive.api.routes import take_the_lead as lead_route
    from openexecutive.orchestrator import take_the_lead

    out = await _call(lead_route.get_take_the_lead, request)
    return [
        Item(
            id=str(r.id),
            # What it does is in the title, so a card to remove it says
            # which of two rules about the same thing goes.
            title=take_the_lead.rule_text(take_the_lead.Rule(
                id=r.id, scope=take_the_lead.SCOPE_COMPANY, kind=r.kind, value=r.value, created_at="",
                effect=r.effect,
            )) + (" goes on its own" if r.effect == take_the_lead.EFFECT_GO else " always waits"),
        )
        for r in out.rules
    ]


async def _add_rule(request: Any, item_id: str, value: str, *, effect: str) -> str:
    from openexecutive.api.routes import take_the_lead as lead_route
    from openexecutive.orchestrator import take_the_lead

    kind, what = _rule_parts(value)
    await _signed(lead_route.add_company_rule, request, lead_route.RuleIn(kind=kind, value=what, effect=effect))
    rule = take_the_lead.Rule(id=0, scope=take_the_lead.SCOPE_COMPANY, kind=kind, value=what, created_at="",
                              effect=effect)
    said = take_the_lead.rule_text(rule)
    return f"Added a rule: {said} {'goes on its own' if effect == take_the_lead.EFFECT_GO else 'always waits'}"


async def _remove_rule(request: Any, rule_id: str, value: str) -> str:
    from openexecutive.api.routes import take_the_lead as lead_route

    try:
        number = int(rule_id)
    except ValueError as exc:
        raise Refused("That isn't one of your rules.") from exc
    await _signed(lead_route.delete_company_rule, request, number)
    return "Removed the rule"


async def _check_inbox(request: Any, item_id: str, value: str) -> str:
    from openexecutive.api.routes import delegation

    await delegation.check_delegation_inbox(request)
    return "Started checking your inbox"


# --------------------------------------------------------------------------- #
# Standing jobs (Delegate, As me): things the owner asked it to keep doing
# --------------------------------------------------------------------------- #


async def _find_jobs(request: Any) -> list[Item]:
    from openexecutive.api.routes import take_the_lead as lead_route

    out = await _call(lead_route.get_take_the_lead, request)
    # A person's standing jobs are theirs alone.
    return [Item(id=str(j.id), title=j.text, detail=j.this_week, private=True) for j in out.jobs]


async def _add_job(request: Any, item_id: str, value: str) -> str:
    from openexecutive.api.routes import take_the_lead as lead_route

    await _call(lead_route.add_job, request, lead_route.JobIn(text=value))
    return f"Added to standing work: {_q(' '.join(value.split()))}"


async def _stop_job(request: Any, job_id: str, value: str) -> str:
    from openexecutive.api.routes import take_the_lead as lead_route

    try:
        number = int(job_id)
    except ValueError as exc:
        raise Refused("That isn't on the standing work list.") from exc
    await _call(lead_route.stop_job, request, number)
    return "Stopped that standing work"


# --------------------------------------------------------------------------- #
# Registration
# --------------------------------------------------------------------------- #


def _fixed(fn: Callable[..., Any], *extra: Any) -> Any:
    async def run(request: Any, item_id: str, value: str) -> str:
        return await fn(request, item_id, *extra)  # type: ignore[no-any-return]

    return run


async def _nothing(request: Any) -> list[Item]:
    return []


# Company memory, synced sources (a connection) and the whole Today board are
# administration: the owner's alone. Everything else is open to anyone on the
# team, and Approvals decides whether a change runs or waits.
_KINDS = (
    Kind("chat", "chat", _find_chats),
    Kind("topic", "chat topic or focus area", _find_topics),
    Kind("new_focus_area", "new focus area", _nothing, no_item=True),
    Kind("topic_area", "topic area", _find_areas),
    Kind("document", "document", _find_documents),
    Kind("file", "uploaded file", _find_files),
    Kind("source", "synced source", _find_sources, principal_only=True),
    Kind("alert", "card on Today", _find_alerts),
    Kind("alert_board", "the cards on Today", _nothing, principal_only=True, no_item=True),
    Kind("watch_suggestion", "suggested watch", _find_watch_suggestions),
    Kind("workflow", "workflow", _find_workflows),
    Kind("workflow_run", "workflow run", _find_runs),
    Kind("memory", "memory (decision, initiative or advice)", _find_memories, principal_only=True),
    Kind("suggested_fact", "suggested fact", _find_suggested_facts, principal_only=True),
    Kind("decision", "decision you made (private to you, or one you shared)", _find_decisions),
    Kind("department", "department", _find_departments),
    Kind("new_department", "new department", _nothing, no_item=True),
    Kind("skill", "skill", _find_skills),
    Kind("setting", "setting", _find_settings),
    Kind("approvals", "Approvals (the level for what goes on its own)", _find_approvals),
    Kind("rule", "rule in Your rules", _find_rules),
    Kind("new_rule", "new rule in Your rules", _nothing, no_item=True),
    Kind("inbox", "inbox", _nothing, no_item=True),
    Kind("standing_job", "standing work (something As me keeps doing)", _find_jobs),
    Kind("new_standing_job", "new standing work", _nothing, no_item=True),
)

_ACTIONS = (
    # Chats
    Action("pin_chat", "chat", "Pin a chat to the top of the chat list", _fixed(_pin_chat, True)),
    Action("unpin_chat", "chat", "Unpin a chat", _fixed(_pin_chat, False)),
    Action("rename_chat", "chat", "Rename a chat", _rename_chat, value="the new name"),
    Action("move_chat_to_topic", "chat",
           "File a chat under a topic or focus area (a new name makes a plain topic: make a focus area first)",
           _file_chat, value="the topic's or focus area's name"),
    Action("remove_chat_from_topic", "chat", "Take a chat out of its topic or focus area", _unfile_chat),
    Action("delete_chat", "chat", "Delete a chat for good", _delete_chat, topic="delete",
           card="Delete the chat {title}"),
    Action("share_chat", "chat", "Share a chat with a team member, who can then read and write in it",
           _share_chat, topic="share", value="the person's name", card="Share the chat {title} with {value}"),
    Action("unshare_chat", "chat", "Stop sharing a chat with someone", _unshare_chat, value="the person's name"),
    # Topics
    Action("rename_topic", "topic", "Rename a chat topic", _rename_topic, value="the new name"),
    Action("pin_topic", "topic", "Pin a chat topic", _fixed(_pin_topic, True)),
    Action("unpin_topic", "topic", "Unpin a chat topic", _fixed(_pin_topic, False)),
    Action("merge_topic", "topic", "Move every chat in a topic into another topic", _merge_topic,
           value="the other topic's name"),
    Action("remove_topic", "topic", "Remove a topic (not a focus area); its chats stay, under no topic",
           _remove_plain_topic, prepare=_not_a_focus_area),
    # Focus areas (a topic the person made one; rename, pin and merge are the topic's)
    Action("make_focus_area", "new_focus_area",
           "Make a focus area: chats in it keep its notes, documents and people in mind. A topic of the "
           "same name becomes one, chats and all (use id \"new\")",
           _make_focus_area, value="the focus area's name"),
    Action("make_topic_a_focus_area", "topic", "Make a topic a focus area, chats and all", _fixed(_set_focus, True)),
    Action("make_focus_area_a_topic", "topic", "Make a focus area with chats a plain topic again; its chats stay",
           _make_plain, prepare=_plain_keeps_it),
    Action("delete_focus_area", "topic", "Delete a focus area with its notes, documents and people; its chats stay",
           _delete_focus_area, topic="delete", card="Delete the focus area {title} and its notes"),
    Action("add_focus_area_notes", "topic",
           "Add to a focus area's notes, what its chats keep in mind (a plain topic becomes a focus area)",
           _add_focus_notes, value="the notes to add", long_value=_NOTES_MAX),
    Action("replace_focus_area_notes", "topic",
           "Replace a focus area's notes with what the person asked for (their old notes are gone)", _set_focus_notes,
           value="the whole new notes", long_value=_NOTES_MAX,
           topic="delete", card="Replace the notes on {title} with: {value}"),
    Action("add_person_to_focus_area", "topic", "Add someone on People to a focus area", _add_focus_person,
           value="the person's name"),
    Action("remove_person_from_focus_area", "topic", "Take someone off a focus area", _remove_focus_person,
           value="the person's name"),
    Action("add_document_to_focus_area", "topic", "Add a company document to a focus area", _add_focus_file,
           value="the document's file name"),
    Action("remove_document_from_focus_area", "topic", "Take a document off a focus area", _remove_focus_file,
           value="the document's file name"),
    Action("rename_topic_area", "topic_area", "Rename an area that groups topics", _rename_area,
           value="the new name"),
    Action("ungroup_topic_area", "topic_area", "Take the topics out of an area", _ungroup_area),
    # Documents and files
    Action("archive_document", "document", "Archive a document (it can be restored)", _archive_document),
    Action("restore_document", "document", "Restore an archived document", _restore_document),
    Action("delete_document", "document", "Delete a document for good", _delete_document, topic="delete",
           card="Delete the document {title}"),
    Action("delete_file", "file", "Delete an uploaded file and what was learned from it", _delete_file,
           topic="delete", card="Delete the uploaded file {title}"),
    Action("sync_source", "source", "Sync a connected source now", _sync_source),
    # Alerts
    Action("snooze_alert", "alert", "Hide a card on Today until a time, when it comes back", _snooze_alert,
           value="when it comes back, in the company's time zone (2026-10-20T09:00), at most 30 days out"),
    Action("clear_all_alerts", "alert_board", "Clear every card shown on Today", _clear_alerts, topic="delete",
           card="Clear every card on Today", prepare=_prepare_clear_all),
    # Watch suggestions
    Action("approve_watch", "watch_suggestion", "Start a suggested watch", _approve_watch),
    Action("decline_watch", "watch_suggestion", "Decline a suggested watch", _decline_watch),
    # Workflows
    Action("turn_on_workflow", "workflow", "Turn a workflow on so it runs on its schedule",
           _fixed(_turn_workflow, True), card="Turn on the workflow {title}"),
    Action("turn_off_workflow", "workflow", "Turn a workflow off", _fixed(_turn_workflow, False)),
    Action("delete_workflow", "workflow", "Delete a workflow for good", _delete_workflow, topic="delete",
           card="Delete the workflow {title}", prepare=_prepare_delete_workflow),
    # Only a card save_workflow stages runs it (orchestrator.workflow_change).
    Action("change_workflow", "workflow", "Save a change to a workflow", _change_workflow,
           card="Change the workflow {title}", hidden=True),
    Action("rerun_workflow_run", "workflow_run", "Run a failed scheduled run again", _rerun),
    Action("approve_workflow_step", "workflow_run", "Approve a run's step that is waiting for a yes",
           _fixed(_decide_run, "approve"), card="Approve the waiting step in {title}"),
    Action("reject_workflow_step", "workflow_run", "Turn down a run's step that is waiting for a yes",
           _fixed(_decide_run, "reject")),
    Action("delete_workflow_run", "workflow_run", "Delete a run and what it made", _delete_run, topic="delete",
           card="Delete the run {title}"),
    # Memory
    Action("edit_memory", "memory", "Change what a past decision, initiative or advice says", _edit_memory,
           value="what it should say now"),
    Action("delete_memory", "memory", "Delete a past decision, initiative or advice from memory", _delete_memory,
           topic="delete", card="Delete from memory: {title}"),
    Action("share_decision", "decision", "Share a decision that is private to the speaker with the team",
           _fixed(_share_decision, True), topic="share", card="Share with the team: {title}"),
    Action("unshare_decision", "decision", "Make a decision the speaker shared private to them again",
           _fixed(_share_decision, False)),
    Action("approve_fact", "suggested_fact", "Approve a fact a teammate suggested", _fixed(_review_fact, True)),
    Action("decline_fact", "suggested_fact", "Decline a fact a teammate suggested", _fixed(_review_fact, False)),
    # Departments
    Action("add_department", "new_department", "Add a department (use id \"new\")", _add_department,
           value="its name"),
    Action("rename_department", "department", "Rename a department", _rename_department, value="the new name"),
    Action("delete_department", "department", "Delete a department", _delete_department, topic="delete",
           card="Delete the department {title}"),
    # Skills
    Action("delete_skill", "skill", "Delete a company skill, undo a change to one, or hide a built-in one",
           _delete_skill, topic="delete", card="Remove the skill {title}"),
    Action("restore_skill", "skill", "Bring back a hidden built-in skill", _restore_skill),
    # Settings
    Action("change_setting", "setting",
           "Change one of the person's own settings: quiet_hours (start-end or off), delivery "
           "(instant or digest), urgent_through, act_as_me, inbox_drafts, "
           "as_me_training (In training, on or off)",
           _change_setting, value="the new value", card="Set {title} to {value}"),
    # Approvals and Your rules: holding more is done now, letting more go waits.
    Action("set_approvals_level", "approvals",
           "Set Approvals, the one level for what goes on its own (use id \"approvals\")",
           _set_level, value="Careful, Balanced or Hands-off",
           card="Set {title} to {value}", prepare=_prepare_level),
    Action("add_waits_rule", "new_rule",
           "Add a rule in Your rules that always waits for the person (use id \"new\")",
           partial(_add_rule, effect="wait"), prepare=_prepare_rule, holds_more=True,
           card="Add a rule that always waits: {value}",
           value=(
               "person: <name or email>, domain: <example.com>, words: <words>, amount: <number> "
               "or topic: <money, contracts, people_decisions, delete, share, someone_new or big_send>"
           )),
    Action("add_goes_rule", "new_rule",
           "Add a rule in Your rules that lets something go on its own (use id \"new\"; not for words)",
           partial(_add_rule, effect="go"), prepare=_prepare_goes_rule,
           value=(
               "person: <name or email>, domain: <example.com>, amount: <number> "
               "or topic: <money, contracts, people_decisions, delete, share, someone_new or big_send>"
           ),
           card="Add a rule that goes on its own: {value}"),
    Action("remove_rule", "rule", "Remove a rule from Your rules", _remove_rule,
           card="Remove the rule {title}"),
    # Standing jobs: each step for one still goes through Approvals.
    Action("add_standing_job", "new_standing_job",
           "Give As me standing work, something to keep doing in its own name (use id \"new\")",
           _add_job, value="what to keep doing, in the person's words",
           card="Give As me this standing work: {value}"),
    Action("stop_standing_job", "standing_job", "Stop some standing work", _stop_job),
    Action("check_inbox_now", "inbox", "Check the person's inbox for emails to draft replies to now (use id \"inbox\")",
           _check_inbox),
)

# Where a link from chat can go (the web app's own paths).
_SCREENS = (
    ("today", "/today", "Today"),
    ("chats", "/chats", "all chats"),
    ("settings", "/settings", "Settings"),
    ("notifications", "/settings/notifications", "Settings, Notifications"),
    ("act_as_me", "/settings/act-as-me", "Handled, Your email"),
    ("as_me", "/delegate#as-me", "Handled, Keeping things moving"),
    ("standing", "/delegate#standing", "Handled, Standing work"),
    ("approvals", "/delegate#approvals", "Handled, When it asks you first"),
    ("memory_settings", "/settings/memory", "Settings, Memory"),
    ("people", "/people", "People"),
    ("departments", "/departments", "Departments"),
    ("goals", "/goals", "Goals"),
    ("watchlist", "/watchlist", "Watch list"),
    ("texts", "/texts", "Texts (your own texts, when on)"),
    ("documents", "/artifacts", "Work, Made for you"),
    ("knowledge", "/knowledge", "Knowledge (uploaded files)"),
    ("memories", "/memories", "Memory"),
    ("skills", "/skills", "Skills"),
    ("workflows", "/jobs", "Workflows"),
    ("guide", "/guide", "User guide"),
)


def install() -> None:
    """Add this repo's kinds, actions and screens (once)."""
    from openexecutive.orchestrator.app_control import CATALOG

    if "chat" in CATALOG.kinds:
        return
    for kind in _KINDS:
        register_kind(kind)
    for action in _ACTIONS:
        register_action(action)
    for name, path, label in _SCREENS:
        register_screen(name, path, label)


install()
