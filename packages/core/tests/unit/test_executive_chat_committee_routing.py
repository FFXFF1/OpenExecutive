"""``Executive.chat(committee_review=...)`` must pick the right stream method.

Non-HTTP callers (the channel adapters, the eval harness) use ``chat()``
rather than going through the SSE route. The flag has to be honored at this
level so a caller that opts in gets the revised response; the default must
stay ``False`` because the channel adapters (Slack, Discord, email) rely on
it — committee review is a per-request opt-in on ``/chat``.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import patch

import pytest

from openexecutive.memory.company_profile import CompanyProfile
from openexecutive.orchestrator.executive import Executive
from openexecutive.orchestrator.session import Session


def _session() -> Session:
    return Session(session_id="s", company_profile=CompanyProfile())


def test_chat_routes_to_stream_chat_when_committee_review_false() -> None:
    captured: dict[str, bool] = {"plain": False, "committee": False}

    async def _plain(self: Executive, **_kwargs: Any) -> AsyncIterator[str]:
        captured["plain"] = True
        yield "plain reply"

    async def _committee(self: Executive, **_kwargs: Any) -> AsyncIterator[str]:
        captured["committee"] = True
        yield "should not run"

    with (
        patch.object(Executive, "stream_chat", new=_plain),
        patch.object(Executive, "stream_chat_with_committee", new=_committee),
    ):
        result = asyncio.run(
            Executive().chat(user_message="hi", session=_session())
        )
    assert result == "plain reply"
    assert captured["plain"] is True
    assert captured["committee"] is False


def test_chat_routes_to_stream_chat_with_committee_when_flag_set() -> None:
    captured: dict[str, bool] = {"plain": False, "committee": False}

    async def _plain(self: Executive, **_kwargs: Any) -> AsyncIterator[str]:
        captured["plain"] = True
        yield "should not run"

    async def _committee(self: Executive, **_kwargs: Any) -> AsyncIterator[Any]:
        captured["committee"] = True
        # Mimic the real method emitting non-text dicts plus the revised text.
        yield {"type": "phase", "phase": "drafting"}
        yield "revised "
        yield "reply"

    with (
        patch.object(Executive, "stream_chat", new=_plain),
        patch.object(Executive, "stream_chat_with_committee", new=_committee),
    ):
        result = asyncio.run(
            Executive().chat(
                user_message="hi",
                session=_session(),
                committee_review=True,
            )
        )
    # Only string chunks (not dicts) make it into the accumulated result.
    assert result == "revised reply"
    assert captured["committee"] is True
    assert captured["plain"] is False


def test_chat_hands_its_inbox_to_the_turn_and_closes_it_after() -> None:
    # A caller with no stream of its own (a chat app) passes what the person
    # sends meanwhile the same way the web chat does.
    from openexecutive.orchestrator.turn_inbox import TurnInbox

    inbox = TurnInbox()
    seen: dict[str, Any] = {}

    async def _plain(self: Executive, **kwargs: Any) -> AsyncIterator[str]:
        seen["inbox"] = kwargs.get("inbox")
        assert inbox.add("m1", "Make it Friday instead.")
        seen["took"] = [m.text for m in kwargs["inbox"].take()]
        yield "Moved to Friday."

    with patch.object(Executive, "stream_chat", new=_plain):
        result = asyncio.run(Executive().chat(user_message="hi", session=_session(), inbox=inbox))
    assert result == "Moved to Friday."
    assert seen["inbox"] is inbox and seen["took"] == ["Make it Friday instead."]
    assert inbox.taken_texts() == ["Make it Friday instead."]
    # Too late for this turn: the caller sends it as the next one.
    assert inbox.closed and not inbox.add("m2", "And invite Sam.")


def test_chat_hands_its_inbox_to_a_reviewed_turn_too() -> None:
    from openexecutive.orchestrator.turn_inbox import TurnInbox

    inbox = TurnInbox()
    seen: dict[str, Any] = {}

    async def _committee(self: Executive, **kwargs: Any) -> AsyncIterator[Any]:
        seen["inbox"] = kwargs.get("inbox")
        seen["open"] = not kwargs["inbox"].closed
        yield "reviewed"

    with patch.object(Executive, "stream_chat_with_committee", new=_committee):
        result = asyncio.run(
            Executive().chat(
                user_message="hi", session=_session(), committee_review=True, inbox=inbox
            )
        )
    assert result == "reviewed"
    assert seen["inbox"] is inbox and seen["open"]
    assert inbox.closed


def test_chat_without_an_inbox_passes_none_on() -> None:
    seen: dict[str, Any] = {}

    async def _plain(self: Executive, **kwargs: Any) -> AsyncIterator[str]:
        seen.update(kwargs)
        yield "ok"

    with patch.object(Executive, "stream_chat", new=_plain):
        asyncio.run(Executive().chat(user_message="hi", session=_session()))
    assert "inbox" not in seen


def test_chat_closes_its_inbox_when_the_turn_fails() -> None:
    from openexecutive.orchestrator.turn_inbox import TurnInbox

    inbox = TurnInbox()

    async def _plain(self: Executive, **_kwargs: Any) -> AsyncIterator[str]:
        raise RuntimeError("the model went away")
        yield ""

    with patch.object(Executive, "stream_chat", new=_plain), pytest.raises(RuntimeError):
        asyncio.run(Executive().chat(user_message="hi", session=_session(), inbox=inbox))
    assert inbox.closed


def test_chat_closes_its_inbox_when_it_fails_before_the_turn_starts() -> None:
    from openexecutive.orchestrator.turn_inbox import TurnInbox
    from openexecutive.people import reach

    inbox = TurnInbox()
    session = _session()
    session.origin_channel = "slack"

    def _locked(_session: Session) -> None:
        raise RuntimeError("database is locked")

    with patch.object(reach, "note_talked", new=_locked), pytest.raises(RuntimeError):
        asyncio.run(Executive().chat(user_message="hi", session=session, inbox=inbox))
    # A follow-up is refused, so the caller sends it as the next turn.
    assert inbox.closed and not inbox.add("m1", "And invite Sam.")
