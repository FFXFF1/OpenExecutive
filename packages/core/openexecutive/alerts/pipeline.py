from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from openexecutive.alerts import dispatcher, preferences, store
from openexecutive.alerts.models import (
    PERSONAL_SOURCES,
    PRIVATE_ALERT_TAG,
    TEAM_RAISED_SOURCE,
    AlertChannel,
    AlertEvent,
    AlertSeverity,
    TriageDecision,
    is_one_persons,
)

if TYPE_CHECKING:
    from openexecutive.people.models import Person

logger = logging.getLogger(__name__)

# Hold strong references to in-flight background tasks so GC cannot cancel them
# mid-flight (mirrors memory.episodic._background_tasks).
_background_tasks: set[asyncio.Task[Any]] = set()

# Simple rolling-window pacing of event evaluations (``_wait_for_slot``).
# Cost guard against runaway cost from a misbehaving integration: a burst
# waits its turn, a flood past ``_MAX_WAITING`` is dropped. Single-process only.
_RATE_LIMIT_PER_MIN = 60
_recent_event_ts: deque[float] = deque(maxlen=_RATE_LIMIT_PER_MIN)
_rate_lock = threading.Lock()

# Where a personal card (``PERSONAL_SOURCES``) may go: to its person only.
# Not WEB: ``dispatch_web`` pushes the whole card to every open browser
# (``_make_private`` leaves it out for the same reason).
_PERSONAL_CHANNELS = frozenset({AlertChannel.PERSISTED, AlertChannel.SLACK_DM})


# Severities that justify re-dispatching a coalesced alert (a repeat that
# escalated the open situation into "look now" territory).
_REDISPATCH_SEVERITIES = frozenset({"high", "urgent"})


def _person_id_from_event(event: AlertEvent) -> int | None:
    """Routing target: ONLY the explicit ``routed_to_person_id`` field.

    ``event.user`` is deliberately not parsed: integrations fill it with a
    sender's self-chosen display name (Telegram, Google Chat), so a
    ``person:<id>`` there would let an outsider pick the routing target.
    The create_alert tool sets the explicit field itself.
    """
    return event.routed_to_person_id


def _with_department_tag(tags: list[str], channel: str | None) -> list[str]:
    """Carry a ``department:<slug>`` routing hint into the row's tags.

    Accepts the bare slug (``AlertEvent.department``) or the legacy
    ``department:<slug>`` channel form."""
    chan = (channel or "").strip()
    if chan.startswith("department:"):
        chan = chan.split(":", 1)[1]
    slug = chan.strip().lower()
    if not slug:
        return list(tags)
    tag = f"department:{slug}"
    return list(tags) if tag in tags else [*tags, tag]


def _take_slot() -> float:
    """Take one of the minute's evaluations: 0 when taken, else the seconds
    until one frees up."""
    now = time.monotonic()
    with _rate_lock:
        cutoff = now - 60.0
        while _recent_event_ts and _recent_event_ts[0] < cutoff:
            _recent_event_ts.popleft()
        if len(_recent_event_ts) >= _RATE_LIMIT_PER_MIN:
            return max(_recent_event_ts[0] - cutoff, 0.01)
        _recent_event_ts.append(now)
        return 0.0


# Evaluations past the cap that may wait for the next minutes' room; past
# that, a runaway source is dropped (the cost guard).
_MAX_WAITING = 2 * _RATE_LIMIT_PER_MIN
_waiting = 0


async def _wait_for_slot(*, bounded: bool = True) -> bool:
    """Pace evaluations to ``_RATE_LIMIT_PER_MIN``: a burst past the cap
    waits for the next minute's room, as a dropped event never comes back
    (its source has marked it handed over: an email watch's email, a watch's
    change). False, dropped, only when ``_MAX_WAITING`` already wait: a
    flood (a looping bot) still costs at most a few minutes of triage.
    Not ``bounded``: a source that limits itself (an email watch tells at
    most ``PER_POLL`` a poll) always waits, never dropped."""
    global _waiting
    if (wait := _take_slot()) <= 0:
        return True
    with _rate_lock:
        if bounded and _waiting >= _MAX_WAITING:
            return False
        _waiting += 1
    try:
        while wait > 0:
            await asyncio.sleep(wait)
            wait = _take_slot()
        return True
    finally:
        with _rate_lock:
            _waiting -= 1


def _make_private(
    topic_tags: list[str], dedup_key: str
) -> tuple[list[str], int | None, str, list[AlertChannel]]:
    """An alert only the principal may see: tagged, routed to the principal,
    stored but never pushed live or broadcast, and deduplicated only against
    other private alerts (coalescing into a shared card would copy its body
    there)."""
    principal_id: int | None = None
    try:
        from openexecutive.people.store import find_principal_person

        principal = find_principal_person()
        principal_id = principal.id if principal is not None else None
    except Exception:
        logger.exception("alerts.pipeline: principal lookup failed for a private alert")
    tags = [t for t in topic_tags if t != PRIVATE_ALERT_TAG] + [PRIVATE_ALERT_TAG]
    # Stored for the principal's /today only: no live push to every open
    # browser (dispatch_web), no email, no team-room broadcast.
    persisted_only: list[AlertChannel] = [AlertChannel.PERSISTED]
    return tags, principal_id, f"private:{dedup_key}", persisted_only


def _ground_decision(
    decision: TriageDecision, event: AlertEvent, initiatives: list[Any],
) -> TriageDecision:
    """``decision`` with any headline / body sentence / suggested action that
    names a person or figure absent from the event dropped (see
    ``briefing.grounding``). Unchanged when grounded, and on any error."""
    from openexecutive.briefing.grounding import (
        ground_alert_text,
        profile_sources,
        sources_from_text,
    )

    event_text = "\n".join(
        part for part in (
            event.subject, event.from_ or "", event.title or "", event.body,
        ) if part
    )
    sources = (
        sources_from_text(event_text, "Event", "event")
        + sources_from_text("\n".join(str(i) for i in initiatives), "Initiatives", "init")
        + profile_sources()
    )
    headline, body, action, changed = ground_alert_text(
        decision.headline, decision.body, decision.suggested_action,
        sources=sources,
        fallback_headline=event.subject or event.title or "",
        fallback_body=event.body,
        surface="alert triage",
        private=event.private,
    )
    if not changed:
        return decision
    # A step the check rewrote no longer matches its button's words.
    label = decision.action_label if action == decision.suggested_action else ""
    return decision.model_copy(
        update={"headline": headline, "body": body, "suggested_action": action, "action_label": label}
    )


def _raised_label(name: str) -> str:
    """How a card a team member raised opens: who raised it."""
    return f"Raised by {name}."


def _label_team_raised(decision: TriageDecision, name: str) -> TriageDecision:
    """``decision`` with its body led by who raised it, so a card a team
    member raised from chat never reads as news from anywhere else."""
    label = _raised_label(name)
    body = decision.body.strip()
    if body.startswith(label):
        return decision
    return decision.model_copy(update={"body": f"{label} {body}".strip()})


async def _triage(event: AlertEvent, path: Path) -> TriageDecision:
    """The triage model's decision on ``event``, mute-checked and grounded
    in what the event (or the profile, or the initiatives) supports."""
    from openexecutive.agents.triage import TriageAgent
    from openexecutive.memory.episodic import get_active_initiatives

    # Cheap pre-checks: load context for the triage prompt + post-decision mute.
    mutes = [m.pattern for m in store.list_mutes(db_path=path)]
    recent = [
        {
            "headline": a.headline,
            "severity": a.severity,
            "dedup_key": a.dedup_key,
            "topic_tags": a.topic_tags,
        }
        # Never anyone's drafted documents or personal cards: they are their
        # owners' alone (``models.visible_alert``).
        for a in store.recent_alerts(limit=20, db_path=path, exclude_source="artifact")
        if not is_one_persons(a)
    ]
    try:
        initiatives = get_active_initiatives()
    except Exception:
        initiatives = []

    agent = TriageAgent()
    decision = await agent.triage(
        event,
        recent_alerts=recent,
        mute_patterns=mutes,
        active_initiatives=initiatives,
    )

    # Post-decision mute check: triage may have produced a tag we mute.
    if decision.alert and preferences.matches_mute(decision.topic_tags, mutes):
        logger.info(
            "alerts.pipeline post-mute suppressing event source=%s ext_id=%s tags=%s",
            event.source,
            event.external_id,
            decision.topic_tags,
        )
        decision = decision.model_copy(
            update={"alert": False, "reason_if_suppressed": "muted_post_triage"}
        )

    if not decision.alert:
        # We still persist a low-severity record so the UI can show "23 events
        # triaged, 1 surfaced" if we ever want it. For now keep it simple:
        # only persist when the decision says alert=true.
        return decision

    # Triage rewrote the event into a headline and body nobody reads before
    # dispatch: keep only what the event itself (or the profile, or the
    # initiatives triage was shown) supports.
    return _ground_decision(decision, event, initiatives)


def _as_written_decision(event: AlertEvent) -> TriageDecision:
    """A card for a message passed on to one person: its subject and body
    as written, with no model call. Triage would rewrite them with the
    recent cards and initiatives in view, adding to the message things its
    sender never asked to pass on. The same text to the same person again
    folds into their open card; to someone else it is a card of its own.
    Mute patterns don't apply: they silence topics triage tags, and this
    is a message for one person, not a topic."""
    import hashlib

    text = f"{_person_id_from_event(event)}\n{event.subject}\n{event.body}"
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return TriageDecision(
        alert=True,
        severity=AlertSeverity.MEDIUM,
        channels=[AlertChannel.WEB, AlertChannel.PERSISTED],
        headline=event.subject,
        body=event.body,
        dedup_key=f"message:{digest}",
    )


# Told which card an event ended up on: the new card, or the open one it
# folded into. Not called when no card holds it.
OnCard = Callable[[int], None]
# Told how an evaluation ended: the decision, and the card the event is on
# (None when no card holds it).
AfterEvaluation = Callable[[TriageDecision, int | None], None]


async def evaluate_and_dispatch(
    event: AlertEvent,
    db_path: Path | None = None,
    *,
    on_card: OnCard | None = None,
) -> tuple[TriageDecision, int | None]:
    """Run triage on a single event and dispatch the alert.

    Returns (decision, alert_id). alert_id is None when the alert is
    suppressed or a duplicate. ``on_card`` hears the id of the card the
    event is on, a new one or an open one it folded into, so its producer
    can say where it went (a watch's find: ``monitoring.pipeline``).
    """
    path = db_path or store.DB_PATH

    def _landed(card_id: int | None) -> None:
        if on_card is None or card_id is None:
            return
        try:
            on_card(card_id)
        except Exception:
            logger.exception("alerts.pipeline: on_card failed for alert=%s", card_id)

    if not await _wait_for_slot(bounded=event.source not in PERSONAL_SOURCES):
        logger.warning(
            "alerts.pipeline rate-limited: dropping event source=%s ext_id=%s",
            event.source,
            event.external_id,
        )
        return (
            TriageDecision(
                alert=False,
                dedup_key=f"rate-limited-{event.source}-{event.external_id}",
                reason_if_suppressed="rate_limited",
            ),
            None,
        )

    prefs = preferences.get_preferences(db_path=path)
    if event.as_written:
        decision = _as_written_decision(event)
    else:
        triaged = await _triage(event, path)
        if not triaged.alert:
            return triaged, None
        # Whether a card is the principal's alone is the producer's to say
        # (``event.private``), never triage's: it reads words from outside
        # (an email's subject, a web page), which must not route a card.
        decision = triaged.model_copy(update={
            "topic_tags": [t for t in triaged.topic_tags if t != PRIVATE_ALERT_TAG],
        })
    if event.raised_by:
        decision = _label_team_raised(decision, event.raised_by)

    effective_channels = preferences.resolve_channels(
        decision.channels, decision.severity, prefs
    )
    if event.raised_by:
        # People and departments only: a company-wide post stays with the
        # owner, whatever triage made of what the team member wrote.
        effective_channels = [
            c for c in effective_channels if c != AlertChannel.COMPANY_BROADCAST
        ]
    if event.source in PERSONAL_SOURCES or event.own_watch_of is not None:
        # A card that is one person's alone (an email watch's sender and
        # subject, or a card from a watch they set up for themselves) reaches
        # only them: their page, their own DM. Never a
        # room, and never the Executive's own mailbox, whatever triage made
        # of its words.
        effective_channels = [c for c in effective_channels if c in _PERSONAL_CHANNELS]

    # A producer that knows the stable identity of the situation (a watch
    # slug) wins over the model's free-text key.
    dedup_key = event.dedup_hint or decision.dedup_key
    topic_tags = _with_department_tag(
        decision.topic_tags, event.department or event.channel,
    )
    routed_to = _person_id_from_event(event)
    if event.raised_by:
        # One team member's alert never folds into another's card, nor into
        # one of theirs for someone else: it shows only to them and whom it
        # is for (``models._team_card_reader``).
        for_whom = routed_to if routed_to is not None else ",".join(
            sorted(t for t in topic_tags if t.startswith("department:"))
        )
        dedup_key = f"raised_by:{(event.from_ or event.raised_by).lower()}:{for_whom}:{dedup_key}"
    if event.own_watch_of is not None:
        # Someone's own watch never folds into a card others can see (a
        # company watch that once had the same slug), nor theirs into one of
        # another person's: the owner is part of the key.
        dedup_key = f"{dedup_key}#own:{event.own_watch_of}"
    if event.private:
        topic_tags, routed_to, dedup_key, effective_channels = _make_private(
            topic_tags, dedup_key
        )

    # A replay of the SAME upstream event (webhook retry, re-poll) is a
    # no-op, exactly as before: the (source, external_id) row already exists.
    replayed = store.get_alert_by_external(event.source, event.external_id, db_path=path) if event.external_id else None
    if replayed is not None:
        logger.info(
            "alerts.pipeline duplicate suppressed source=%s ext_id=%s",
            event.source, event.external_id,
        )
        # Already on that card: say so to whoever sent it.
        if replayed.id is not None:
            _landed(replayed.id)
        return decision, None

    # Coalesce a repeat of an open alert into the existing row instead of
    # stacking another card — and stay quiet unless the repeat is graver
    # (a 2% move followed by a 10% crash must still ping).
    coalesced = store.coalesce_alert(
        source=event.source,
        dedup_key=dedup_key,
        severity=decision.severity.value,
        body=decision.body,
        append=event.follow_up,
        needs=event.needs,
        question=event.question,
        choices=event.choices,
        db_path=path,
    )
    if coalesced is not None:
        existing_id, raised = coalesced
        logger.info(
            "alerts.pipeline coalesced source=%s ext_id=%s into alert=%d raised=%s",
            event.source, event.external_id, existing_id, raised,
        )
        _landed(existing_id)
        if not (raised and decision.severity.value in _REDISPATCH_SEVERITIES):
            return decision, None
        alert = store.get_alert(existing_id, db_path=path)
        if alert is None:
            return decision, None
        await dispatcher.dispatch_all(
            alert,
            effective_channels,
            db_path=path,
            department_slug=decision.department_slug,
            broadcast_integration=decision.broadcast_integration,
        )
        return decision, existing_id

    from openexecutive.alerts import one_card

    # Every card a turn raises takes part in the one card per topic check. A
    # message passed on to one person keeps its words and joins the open card
    # of an earlier message from the same chat to the same person, so a
    # correction lands under what it corrects rather than beside it. A
    # teammate's own message joins only that way: never a card the Executive
    # wrote on the same turn.
    own_words = event.as_written and bool(event.raised_by)
    conversation = one_card.chat_conversation(own_words=own_words) if event.as_written else ""
    with one_card.about(
        thread=conversation or one_card.mail_thread(event.mail_thread), joins=event.joins_alert_id, raised=True,
        own_words=own_words,
        label=_raised_label(event.raised_by) if event.raised_by else "",
        person=one_card.mail_person(event.mail_from) if event.mail_thread else "",
    ):
        alert_id = _insert(event, decision, topic_tags, dedup_key, routed_to, path)
    if alert_id is None:
        logger.info(
            "alerts.pipeline duplicate suppressed source=%s ext_id=%s",
            event.source,
            event.external_id,
        )
        raced = store.get_alert_by_external(event.source, event.external_id, db_path=path) if event.external_id else None
        if raced is not None and raced.id is not None:
            _landed(raced.id)
        return decision, None

    alert = store.get_alert(alert_id, db_path=path)
    if alert is None:
        logger.error("alerts.pipeline could not re-read alert id=%s", alert_id)
        _landed(alert_id)
        return decision, alert_id
    _landed(alert.superseded_by_alert_id or alert_id)
    from openexecutive.alerts import card_talk

    if alert.superseded_by_alert_id is not None:
        # It joined an open card on its topic (alerts.one_card). A grave one
        # (a fraud warning), or a message passed on to its reader, still
        # reaches them, on the card it joined.
        logger.info("alerts.pipeline alert=%d joined alert=%d", alert_id, alert.superseded_by_alert_id)
        survivor = store.get_alert(alert.superseded_by_alert_id, db_path=path)
        if survivor is not None and survivor.id is not None:
            # The card it joined may now show the newer subject: its title
            # line is written again, whether or not anyone is told.
            card_talk.fill_new(survivor.id, db_path=path)
        # A workflow's later run on the card an earlier run made (an hourly
        # check still blocked) shows it as new on Home without telling them
        # again; one that asks something, or a grave one, is told.
        quiet = survivor is not None and one_card.quiet(alert, survivor, db_path=path)
        notify = (event.as_written and not quiet) or decision.severity.value in _REDISPATCH_SEVERITIES
        if not notify or survivor is None:
            return decision, alert_id
        alert = survivor

    # A card about something that came in goes out under its title line
    # (alerts.card_talk), not the subject it was made from.
    alert = await card_talk.titled(alert, db_path=path)
    await dispatcher.dispatch_all(
        alert,
        effective_channels,
        db_path=path,
        # Shift 3: thread the broadcast-routing context through so the
        # DEPARTMENT_CHANNEL / COMPANY_BROADCAST dispatchers can resolve
        # the right room. Empty strings when triage picked per-person
        # channels only — those dispatchers ignore the kwargs.
        department_slug=decision.department_slug,
        broadcast_integration=decision.broadcast_integration,
    )
    return decision, alert_id


def _insert(
    event: AlertEvent, decision: TriageDecision, topic_tags: list[str], dedup_key: str,
    routed_to: int | None, path: Path,
) -> int | None:
    return store.insert_alert(
        source=event.source,
        external_id=event.external_id,
        severity=decision.severity.value,
        headline=decision.headline or (event.subject or event.title or event.source),
        body=decision.body,
        suggested_action=decision.suggested_action,
        action_label=decision.action_label,
        # Only an extension's own code files a document in its collection
        # (orchestrator/extensions.py): a triaged alert never claims one.
        topic_tags=[t for t in topic_tags if not t.startswith("collection:")],
        dedup_key=dedup_key,
        routed_to_person_id=routed_to,
        # A card a team member raised is theirs and its reader's
        # (``models.visible_alert``): who raised it is kept beside whom it is for.
        # A card from someone's own watch is theirs alone (``models.own_watch_owner``).
        owner_person_id=event.raised_by_person_id if event.source == TEAM_RAISED_SOURCE else event.own_watch_of,
        needs=event.needs,
        question=event.question,
        choices=event.choices,
        db_path=path,
    )


def schedule_chat_message_evaluation(
    *,
    source: str,
    external_id: str,
    body: str,
    sender: Person | None,
    fallback_name: str,
    channel: str | None = None,
) -> None:
    """Triage one inbound chat-app message, naming the sender as the roster does.

    A chat app's own name for the sender is whatever they typed into it, so
    a linked person is named by their People record instead: otherwise the
    principal writing from an account called something else reads to triage
    (and then to their own brief) as a stranger. ``fallback_name`` is used
    only when nobody on the roster matched.

    The principal's own messages to their Executive are a conversation with
    it, not news for their brief, so they are not triaged at all.
    """
    if sender is not None and sender.is_principal:
        return
    name = sender.full_name if sender is not None else fallback_name
    schedule_evaluation(
        AlertEvent(
            source=source,
            external_id=external_id,
            body=body,
            channel=channel,
            user=name or None,
        )
    )


def schedule_evaluation(event: AlertEvent, *, then: AfterEvaluation | None = None) -> None:
    """Fire-and-forget evaluation. Safe to call from sync or async context.

    ``then`` hears how it ended, once: the decision and the card the event
    is on (None when none holds it, or when the evaluation itself failed).

    Mirrors memory.episodic.schedule_extraction's GC-safe pattern, including
    its audit-context snapshot: the triage model call happens in a task that
    starts after the caller's ``with set_turn(...)`` has exited, so without
    carrying the ids explicitly every triage row records with
    ``session_id=NULL``. The thread branch needs it even more — a new thread
    starts from an empty context and inherits nothing.

    A caller with no turn bound (the scheduler, an external-monitor sweep)
    snapshots ``(None, None)`` and is unchanged: those really are
    out-of-turn calls.
    """
    from openexecutive.audit.context import get_active_ids

    audit_sid, audit_tid = get_active_ids()
    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(_evaluate_in_turn(event, audit_sid, audit_tid, then))
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
    except RuntimeError:
        threading.Thread(
            target=lambda: asyncio.run(
                _evaluate_in_turn(event, audit_sid, audit_tid, then)
            ),
            daemon=True,
        ).start()


async def _evaluate_in_turn(
    event: AlertEvent,
    audit_session_id: str | None,
    audit_turn_id: str | None,
    then: AfterEvaluation | None = None,
) -> None:
    """Re-bind the scheduling caller's audit ids, then evaluate. ``then``
    hears how it ended, a failed evaluation too (no card), so its producer
    never reads an event as on a card it never reached."""
    from openexecutive.audit.context import get_active_ids, set_turn

    # Per-field fallback — see memory.episodic.extract_and_store for why a
    # half-empty snapshot must not erase the ambient counterpart.
    ambient_session, ambient_turn = get_active_ids()
    effective_session = audit_session_id if audit_session_id is not None else ambient_session
    effective_turn = audit_turn_id if audit_turn_id is not None else ambient_turn

    landed: list[int] = []
    on_card = landed.append if then is not None else None
    decision: TriageDecision | None = None
    try:
        if (effective_session, effective_turn) == (ambient_session, ambient_turn):
            decision, _ = await evaluate_and_dispatch(event, on_card=on_card)
        else:
            with set_turn(session_id=effective_session, turn_id=effective_turn):
                decision, _ = await evaluate_and_dispatch(event, on_card=on_card)
    except Exception:
        if then is None:
            raise
        logger.exception(
            "alerts.pipeline: evaluation failed source=%s ext_id=%s", event.source, event.external_id,
        )
    if then is None:
        return
    try:
        then(
            decision or TriageDecision(alert=False, dedup_key="", reason_if_suppressed="triage_error"),
            landed[-1] if landed else None,
        )
    except Exception:
        logger.exception("alerts.pipeline: after-evaluation hook failed")
