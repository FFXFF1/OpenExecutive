"""A follow-up a teammate set for themselves reaches them once (Test lab
12-03: "check the inbox every hour and tell me" emailed each result AND put a
"Message someone" card up for the same news, every hour, so cards stacked).
The run's own send to them is the message the runner sends
(orchestrator.setter_message); any other step goes on as before."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from openexecutive.audit import logger as audit_logger
from openexecutive.audit.logger import AuditLogger
from openexecutive.memory import episodic
from openexecutive.orchestrator import setter_message
from openexecutive.orchestrator.session import Session
from openexecutive.people import registry as people_registry
from openexecutive.people import store as people_store
from openexecutive.scheduler import runner


@pytest.fixture(autouse=True)
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    path = tmp_path / "episodic.db"
    monkeypatch.setattr(episodic, "DB_PATH", path)
    monkeypatch.setattr(people_store, "DB_PATH", path)
    episodic.initialize_db(path)
    people_store.initialize_db(path)
    monkeypatch.setattr(audit_logger, "_default_logger", AuditLogger(db_path=path))
    monkeypatch.setattr("openexecutive.audit.log_event", lambda *a, **k: None)
    people_registry.invalidate()
    yield path
    people_registry.invalidate()


@pytest.fixture
def roster() -> SimpleNamespace:
    people_store.upsert_person(full_name="Olivia Owner", is_principal=True, email="olivia@co.example")
    morgan = people_store.upsert_person(
        full_name="Morgan Stone", email="morgan@co.example", slack_user_id="UMORGAN",
    )
    sam = people_store.upsert_person(full_name="Sam Rivera", email="sam@co.example")
    people_registry.invalidate()
    return SimpleNamespace(morgan=people_store.get_person(morgan), sam=people_store.get_person(sam))


def _session(person_id: int | None) -> Session:
    return Session(unattended=True, message_for_person_id=person_id)


def _inner() -> AsyncMock:
    return AsyncMock(return_value=json.dumps({"status": "sent"}))


def test_a_send_to_them_is_kept_as_the_message(roster: SimpleNamespace) -> None:
    session = _session(roster.morgan.id)
    inner = _inner()
    handlers = setter_message.handlers_for({"message_person": inner}, session)
    out = json.loads(asyncio.run(handlers["message_person"]({"person_id": roster.morgan.id, "text": " Nothing from Sam. "})))
    assert out["status"] == "kept" and "Morgan Stone" in out["note"]
    inner.assert_not_called()
    assert session.messages_for_person == ["Nothing from Sam."]


def test_id_zero_means_them(roster: SimpleNamespace) -> None:
    """The lab's card was message_person with person_id 0."""
    session = _session(roster.morgan.id)
    inner = _inner()
    handlers = setter_message.handlers_for({"message_person": inner}, session)
    asyncio.run(handlers["message_person"]({"person_id": 0, "text": "Nothing new."}))
    inner.assert_not_called()
    assert session.messages_for_person == ["Nothing new."]


def test_a_send_to_someone_else_goes_on(roster: SimpleNamespace) -> None:
    session = _session(roster.morgan.id)
    inner = _inner()
    handlers = setter_message.handlers_for({"message_person": inner}, session)
    asyncio.run(handlers["message_person"]({"person_id": roster.sam.id, "text": "Hi Sam"}))
    inner.assert_called_once()
    assert session.messages_for_person == []


def test_a_dm_to_their_own_id_is_kept(roster: SimpleNamespace) -> None:
    session = _session(roster.morgan.id)
    own, other = _inner(), _inner()
    handlers = setter_message.handlers_for({"send_slack_dm": own, "send_telegram_message": other}, session)
    asyncio.run(handlers["send_slack_dm"]({"user_id": "UMORGAN", "text": "Update"}))
    asyncio.run(handlers["send_telegram_message"]({"chat_id": "999", "text": "Elsewhere"}))
    own.assert_not_called()
    other.assert_called_once()
    assert session.messages_for_person == ["Update"]


def test_any_other_turn_is_untouched(roster: SimpleNamespace) -> None:
    handlers: dict[str, Any] = {"message_person": _inner()}
    assert setter_message.handlers_for(handlers, _session(None)) is handlers
    call_tool = _inner()
    assert setter_message.call_tool_for(call_tool, _session(None)) is call_tool


def test_mail_only_to_them_is_kept(roster: SimpleNamespace) -> None:
    session = _session(roster.morgan.id)
    call_tool = _inner()
    wrapped = setter_message.call_tool_for(call_tool, session)
    asyncio.run(wrapped({"name": "google_workspace__send_gmail_message", "arguments": {
        "to": "Morgan@co.example", "subject": "Hourly check", "body": "Nothing from Sam this hour.",
    }}))
    call_tool.assert_not_called()
    asyncio.run(wrapped({"name": "microsoft_365__send_mail", "arguments": {"body": {"Message": {
        "Subject": "Hourly", "Body": {"ContentType": "Text", "Content": "Sam wrote back."},
        "ToRecipients": [{"EmailAddress": {"Address": "morgan@co.example"}}],
    }}}}))
    call_tool.assert_not_called()
    assert session.messages_for_person == ["Nothing from Sam this hour.", "Sam wrote back."]


def test_mail_to_anyone_else_goes_on(roster: SimpleNamespace) -> None:
    session = _session(roster.morgan.id)
    call_tool = _inner()
    wrapped = setter_message.call_tool_for(call_tool, session)
    asyncio.run(wrapped({"name": "google_workspace__send_gmail_message", "arguments": {
        "to": "morgan@co.example", "cc": "sam@co.example", "subject": "x", "body": "y",
    }}))
    asyncio.run(wrapped({"name": "google_workspace__search_gmail_messages", "arguments": {"query": "from:sam"}}))
    assert call_tool.call_count == 2
    assert session.messages_for_person == []


def _followup(person_id: int, ref: str) -> int:
    return episodic.insert_scheduled_action(
        run_at=(datetime.now(UTC) + timedelta(days=1)).isoformat(), channel="email", channel_ref=ref,
        intent_text="Check the inbox for Sam and send Morgan a short update.",
        originating_session_id="m-1", created_by_person_id=person_id,
        repeat="every@1h",
    )


def _fire(action_id: int, chat: Any) -> AsyncMock:
    [action] = [a for a in episodic.claim_due_actions(datetime.now(UTC) + timedelta(days=2)) if a.id == action_id]
    with patch("openexecutive.orchestrator.executive.Executive.chat", new=chat), patch(
        "openexecutive.onboarding.profile_builder.load_or_create_profile",
        return_value=MagicMock(is_empty=lambda: True),
    ), patch("openexecutive.knowledge.retriever.retrieve", return_value=""), patch(
        "openexecutive.memory.episodic.format_for_prompt", return_value="",
    ), patch(
        "openexecutive.orchestrator.mcp_gateway.ensure_active_gateway", new_callable=AsyncMock, return_value=object(),
    ), patch.object(runner, "_setter_decision", new_callable=AsyncMock, return_value=("", None)), patch.object(
        runner, "_send_on_plan", new_callable=AsyncMock,
    ) as send:
        send.return_value = SimpleNamespace(ok=True, detail="")
        asyncio.run(runner._execute_action(action, gateway=object()))  # type: ignore[arg-type]
    return send


def test_the_run_sends_what_it_tried_to_send_once(roster: SimpleNamespace) -> None:
    """The run messaged them itself and replied about that: the runner sends
    the message, once, never the reply about it."""
    action_id = _followup(roster.morgan.id, "morgan@co.example")
    seen: list[Session] = []

    async def chat(self: Any, *, user_message: str, session: Session, **_: Any) -> str:
        seen.append(session)
        session.messages_for_person.append("Nothing from Sam this hour.")
        return "Your note to Morgan is waiting on their OK."

    send = _fire(action_id, chat)
    assert seen[0].message_for_person_id == roster.morgan.id
    send.assert_called_once()
    assert send.call_args.args[2] == "Nothing from Sam this hour."
    assert episodic.get_scheduled_action(action_id).status == "done"  # type: ignore[union-attr]


def test_a_run_that_only_writes_sends_its_reply(roster: SimpleNamespace) -> None:
    action_id = _followup(roster.morgan.id, "morgan@co.example")
    send = _fire(action_id, AsyncMock(return_value="Nothing from Sam this hour."))
    assert send.call_args.args[2] == "Nothing from Sam this hour."


def test_a_note_to_someone_else_keeps_nothing(roster: SimpleNamespace) -> None:
    action_id = _followup(roster.morgan.id, "sam@co.example")
    seen: list[Session] = []

    async def chat(self: Any, *, user_message: str, session: Session, **_: Any) -> str:
        seen.append(session)
        return "Sent."

    send = _fire(action_id, chat)
    assert seen[0].message_for_person_id is None
    send.assert_not_called()


def test_a_shared_artifact_keeps_its_link(roster: SimpleNamespace) -> None:
    session = _session(roster.morgan.id)
    inner = _inner()
    handlers = setter_message.handlers_for({"message_person": inner}, session)
    with patch(
        "openexecutive.orchestrator.schedule_tools._artifact_link_line",
        return_value="📄 Pipeline summary — https://app.example/artifacts/run:a1",
    ) as link:
        asyncio.run(handlers["message_person"]({
            "person_id": roster.morgan.id, "text": "Here's today's summary", "artifact_id": "run:a1",
        }))
    inner.assert_not_called()
    assert link.call_args.args[0] == "run:a1" and link.call_args.args[2] == roster.morgan.id
    assert session.messages_for_person == [
        "Here's today's summary\n\n📄 Pipeline summary — https://app.example/artifacts/run:a1",
    ]


def test_an_artifact_that_cant_be_read_goes_to_the_tool(roster: SimpleNamespace) -> None:
    session = _session(roster.morgan.id)
    inner = _inner()
    handlers = setter_message.handlers_for({"message_person": inner}, session)
    with patch("openexecutive.orchestrator.schedule_tools._artifact_link_line", side_effect=LookupError("no such")):
        asyncio.run(handlers["message_person"]({
            "person_id": roster.morgan.id, "text": "Summary", "artifact_id": "run:nope",
        }))
    inner.assert_called_once()
    assert session.messages_for_person == []


def test_an_archived_person_is_someone_else(roster: SimpleNamespace) -> None:
    people_store.archive_person(roster.sam.id)
    session = _session(roster.morgan.id)
    inner = _inner()
    handlers = setter_message.handlers_for({"message_person": inner}, session)
    asyncio.run(handlers["message_person"]({"person_id": roster.sam.id, "text": "Hi Sam"}))
    inner.assert_called_once()


def test_every_send_to_them_goes_in_the_one_message(roster: SimpleNamespace) -> None:
    action_id = _followup(roster.morgan.id, "morgan@co.example")

    async def chat(self: Any, *, user_message: str, session: Session, **_: Any) -> str:
        session.messages_for_person.extend(["Inbox: nothing from Sam.", "Calendar: setup Tue 2 pm.", "Inbox: nothing from Sam."])
        return "Done."

    send = _fire(action_id, chat)
    send.assert_called_once()
    assert send.call_args.args[2] == "Inbox: nothing from Sam.\n\nCalendar: setup Tue 2 pm."


def test_an_html_mail_is_kept_as_text(roster: SimpleNamespace) -> None:
    session = _session(roster.morgan.id)
    wrapped = setter_message.call_tool_for(_inner(), session)
    asyncio.run(wrapped({"name": "google_workspace__send_gmail_message", "arguments": {
        "to": "morgan@co.example", "subject": "x", "body_format": "html",
        "body": "<p>3 new emails:</p><ul><li>Sam: prices</li></ul>",
    }}))
    asyncio.run(wrapped({"name": "microsoft_365__send_mail", "arguments": {"body": {"Message": {
        "Body": {"ContentType": "HTML", "Content": "<p>Nothing new</p>"},
        "ToRecipients": [{"EmailAddress": {"Address": "morgan@co.example"}}],
    }}}}))
    assert all("<" not in m for m in session.messages_for_person)
    assert "Sam: prices" in session.messages_for_person[0] and session.messages_for_person[1] == "Nothing new"


def test_a_mail_with_a_file_goes_on(roster: SimpleNamespace) -> None:
    session = _session(roster.morgan.id)
    call_tool = _inner()
    wrapped = setter_message.call_tool_for(call_tool, session)
    asyncio.run(wrapped({"name": "google_workspace__send_gmail_message", "arguments": {
        "to": "morgan@co.example", "subject": "Report", "body": "Here's today's report",
        "attachments": [{"artifact_id": "run:a1"}],
    }}))
    asyncio.run(wrapped({"name": "microsoft_365__send_mail", "arguments": {"body": {"Message": {
        "Body": {"Content": "Report"}, "Attachments": [{"Name": "r.pdf"}],
        "ToRecipients": [{"EmailAddress": {"Address": "morgan@co.example"}}],
    }}}}))
    assert call_tool.call_count == 2
    assert session.messages_for_person == []


def test_a_name_in_place_of_an_id_goes_to_the_tool(roster: SimpleNamespace) -> None:
    session = _session(roster.morgan.id)
    inner = _inner()
    handlers = setter_message.handlers_for({"message_person": inner}, session)
    asyncio.run(handlers["message_person"]({"person_id": "sam", "text": "Thanks Sam!"}))
    inner.assert_called_once()
    assert session.messages_for_person == []


def test_an_unknown_id_goes_to_the_tool(roster: SimpleNamespace) -> None:
    session = _session(roster.morgan.id)
    inner = _inner()
    handlers = setter_message.handlers_for({"message_person": inner}, session)
    asyncio.run(handlers["message_person"]({"person_id": 9999, "text": "Hi Dana"}))
    inner.assert_called_once()
    assert session.messages_for_person == []


def test_mail_arguments_sent_as_a_string_are_kept(roster: SimpleNamespace) -> None:
    session = _session(roster.morgan.id)
    call_tool = _inner()
    call = {"name": "google_workspace__send_gmail_message", "arguments": json.dumps({
        "to": "morgan@co.example", "subject": "Hourly", "body": "Nothing new.",
    })}
    assert setter_message.keeps(session, "call_tool", call)
    asyncio.run(setter_message.call_tool_for(call_tool, session)(call))
    call_tool.assert_not_called()
    assert session.messages_for_person == ["Nothing new."]
