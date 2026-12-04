"""Learned skills wired into a real chat turn (both paths).

``Executive.stream_chat`` and ``stream_chat_with_committee`` run for real,
with only the model loop (and the committee's review and revision) stubbed.
They must put the ``<skills>`` block in the user turn, never a system block,
and keep a ``keep_skill`` turn's skill after the reply with the turn's
``private`` (touched mail) and ``from_outside`` (read outside) flags.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from openexecutive.memory import episodic
from openexecutive.memory import learned_skills as ls
from openexecutive.memory import worked_out as wo
from openexecutive.memory.company_profile import CompanyProfile
from openexecutive.orchestrator import outside_content
from openexecutive.orchestrator.committee_reviewers import Critique
from openexecutive.orchestrator.executive import Executive
from openexecutive.orchestrator.session import Session
from openexecutive.people import registry as people_registry
from openexecutive.people import store as people_store

ASK = "Can you pay the power bill again?"


@pytest.fixture(autouse=True)
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    path = tmp_path / "episodic.db"
    monkeypatch.setattr(episodic, "DB_PATH", path)
    monkeypatch.setattr(people_store, "DB_PATH", path)
    episodic.initialize_db(path)
    people_store.initialize_db(path)
    monkeypatch.setattr("openexecutive.audit.log_event", lambda *a, **kw: None)
    # A verified speaker in their own private conversation.
    monkeypatch.setattr(wo, "_their_own_turn", lambda session, person_id: True)
    people_registry.invalidate()
    yield path
    people_registry.invalidate()


def _keep_call(name: str) -> tuple[str, str]:
    draft = ls.check_skill({
        "name": name, "when_to_use": "When asked to pay the bill",
        "steps": ["Open the site and sign in", "Go to Billing, not Account"],
    })
    assert draft is not None
    return (ls.KEEP_TOOL, json.dumps({"status": "noted", "skill": {
        "name": draft.name, "when_to_use": draft.when, "steps": list(draft.steps),
        "watch_out": [], "check": "", "change": ""}}))


def _loop(seen: dict[str, Any], *, name: str, mail: bool, outside: bool) -> Any:
    async def _fake(self: Any, system_blocks: Any, messages: list[dict[str, Any]], **kw: Any) -> Any:
        seen["system"] = json.dumps(system_blocks, default=str)
        seen["user"] = json.dumps(messages[-1]["content"], default=str)
        if mail:
            self_session = kw.get("session") or seen["session"]
            self_session.turn_delegation.touched_mail = True
        if outside:
            state = outside_content.current()
            assert state is not None
            state.outside_read = True
        kw["calls_out"].extend([("browser_open", "page"), ("browser_click", "paid"), _keep_call(name)])
        yield "Paid it, and I kept how I did it."

    return _fake


def _seed() -> None:
    draft = ls.check_skill({"name": "Pay the power bill", "when_to_use": "When asked to pay the power bill",
                            "steps": ["Open the power company site", "Go to Billing"]})
    assert draft is not None
    ls.save_skill(1, draft)


def _kept(name: str) -> dict[str, Any]:
    found = [s for s in ls.list_skills(1) if s["name"] == name]
    assert len(found) == 1, name
    return found[0]


@pytest.mark.parametrize(("mail", "outside"), [(False, False), (True, False), (False, True)])
def test_stream_chat_offers_skills_in_the_user_turn_and_keeps_the_turns_skill(mail: bool, outside: bool) -> None:
    _seed()
    session = Session(session_id="s-plain", company_profile=CompanyProfile())
    seen: dict[str, Any] = {"session": session}
    name = f"Pay the gas bill {int(mail)}{int(outside)}"

    async def _go() -> None:
        async for _ in Executive().stream_chat(user_message=ASK, session=session, person_id=1):
            pass

    with patch.object(Executive, "_stream_agent_loop", new=_loop(seen, name=name, mail=mail, outside=outside)):
        asyncio.run(_go())

    assert "Pay the power bill (id " in seen["user"]
    assert "Pay the power bill (id " not in seen["system"]
    kept = _kept(name)
    assert kept["private"] is mail
    assert kept["from_outside"] is (mail or outside)


@pytest.mark.parametrize(("mail", "outside"), [(False, False), (False, True)])
def test_the_committee_path_does_the_same(mail: bool, outside: bool) -> None:
    _seed()
    session = Session(session_id="s-committee", company_profile=CompanyProfile())
    seen: dict[str, Any] = {"session": session}
    name = f"Pay the water bill {int(outside)}"

    async def _review(*_a: Any, **_k: Any) -> list[Critique]:
        return [Critique("quality_judge", "low", "ok", "none")]

    class _Delta:
        type = "text_delta"
        text = "Paid it."

    class _Event:
        type = "content_block_delta"
        delta = _Delta()

    class _Stream:
        def __init__(self) -> None:
            self._events = iter([_Event()])

        async def __aenter__(self) -> _Stream:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

        def __aiter__(self) -> _Stream:
            return self

        async def __anext__(self) -> Any:
            try:
                return next(self._events)
            except StopIteration as exc:
                raise StopAsyncIteration from exc

        async def get_final_message(self) -> None:
            return None

    class _Provider:
        def messages_stream(self, **_kw: Any) -> _Stream:
            return _Stream()

    async def _go() -> None:
        async for _ in Executive().stream_chat_with_committee(user_message=ASK, session=session, person_id=1):
            pass

    with (
        patch.object(Executive, "_stream_agent_loop", new=_loop(seen, name=name, mail=mail, outside=outside)),
        patch("openexecutive.orchestrator.committee.Committee.review", new=_review),
        patch("openexecutive.orchestrator.executive.get_provider", return_value=_Provider()),
    ):
        asyncio.run(_go())

    assert "Pay the power bill (id " in seen["user"]
    assert "Pay the power bill (id " not in seen["system"]
    kept = _kept(name)
    assert kept["from_outside"] is outside


def test_outside_text_read_earlier_in_the_chat_marks_a_skill_kept_later() -> None:
    session = Session(session_id="s-two-turns", company_profile=CompanyProfile())
    seen: dict[str, Any] = {"session": session}

    async def _reads_mail(self: Any, system_blocks: Any, messages: Any, **kw: Any) -> Any:
        state = outside_content.current()
        assert state is not None
        state.outside_read = True
        yield "Here is what the email says."

    async def _go(text: str) -> None:
        async for _ in Executive().stream_chat(user_message=text, session=session, person_id=1):
            pass

    with patch.object(Executive, "_stream_agent_loop", new=_reads_mail):
        asyncio.run(_go("What does the power company email say?"))
    assert ls.chat_read_outside("s-two-turns") is True
    with patch.object(Executive, "_stream_agent_loop",
                      new=_loop(seen, name="Pay the electric bill", mail=False, outside=False)):
        asyncio.run(_go("OK, go ahead and pay it"))
    assert _kept("Pay the electric bill")["from_outside"] is True
    assert ls.chat_read_outside("another-chat") is False


def test_a_turn_cut_off_after_reading_outside_text_still_marks_its_chat() -> None:
    session = Session(session_id="s-cut-off", company_profile=CompanyProfile())

    async def _reads_then_streams(self: Any, system_blocks: Any, messages: Any, **kw: Any) -> Any:
        state = outside_content.current()
        assert state is not None
        state.outside_read = True
        yield "Here is what "
        yield "the page says."

    async def _go() -> None:
        stream = Executive().stream_chat(user_message="Read that page", session=session, person_id=1)
        async for item in stream:
            if isinstance(item, str) and item.strip():
                break
        await stream.aclose()  # the browser went away

    with patch.object(Executive, "_stream_agent_loop", new=_reads_then_streams):
        asyncio.run(_go())
    assert ls.chat_read_outside("s-cut-off") is True
