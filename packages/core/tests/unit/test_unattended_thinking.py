"""A run nobody is watching (a scheduled Executive turn: department work,
follow-ups, nudges) thinks as hard as ``UNATTENDED_EFFORT`` says, and each
round's thinking goes back with its tool calls, as a tool loop with thinking
on must. A turn someone is in, or the setting left empty, sends no thinking
fields, as before."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from openexecutive.orchestrator.executive import Executive
from openexecutive.orchestrator.schedule_tools import current_session
from openexecutive.orchestrator.session import Session
from openexecutive.providers import registry
from tests.unit.test_reading import _FinalMsg, _ScriptedProvider, _TextBlock, _ToolUseBlock


@pytest.fixture(autouse=True)
def _no_audit_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("openexecutive.orchestrator.executive.audit_log", lambda *_a, **_k: None)


class _ThinkingBlock:
    type = "thinking"

    def model_dump(self, exclude_none: bool = False) -> dict[str, Any]:
        return {"type": "thinking", "thinking": "", "signature": "sig-1"}


def _effort(monkeypatch: pytest.MonkeyPatch, level: str) -> None:
    monkeypatch.setattr(registry, "get_settings", lambda: SimpleNamespace(unattended_effort=level))


def _run(provider: _ScriptedProvider, session: Session) -> None:
    async def _look(*_a: Any, **_k: Any) -> str:
        return "nothing new"

    async def go() -> None:
        token = current_session.set(session)
        try:
            with patch("openexecutive.orchestrator.executive.get_provider", return_value=provider), patch.dict(
                "openexecutive.orchestrator.executive._ALL_SKILL_HANDLERS", {"look_around": _look},
            ):
                async for _ in Executive()._stream_agent_loop(
                    system_blocks=[], messages=[{"role": "user", "content": "the morning's work"}],
                    model="claude-haiku-5-5",
                ):
                    pass
        finally:
            current_session.reset(token)

    asyncio.run(go())


def _two_rounds() -> _ScriptedProvider:
    return _ScriptedProvider(
        [
            _FinalMsg([_ThinkingBlock(), _ToolUseBlock("t1", "look_around", {})], "tool_use"),
            _FinalMsg([_TextBlock("Done.")], "end_turn"),
        ]
    )


def test_an_unattended_turn_thinks_and_sends_its_thinking_back(monkeypatch: pytest.MonkeyPatch) -> None:
    _effort(monkeypatch, "high")
    provider = _two_rounds()
    _run(provider, Session(session_id="dept:ops", unattended=True))

    assert len(provider.calls) == 2
    for call in provider.calls:
        assert call["thinking"] == {"type": "adaptive"}
        assert call["output_config"] == {"effort": "high"}
    assistant = provider.calls[1]["messages"][-2]
    assert assistant["role"] == "assistant"
    assert assistant["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig-1"}
    assert assistant["content"][1]["type"] == "tool_use"


@pytest.mark.parametrize(("unattended", "level"), [(False, "high"), (True, "")])
def test_a_watched_turn_or_the_setting_off_sends_no_thinking(
    monkeypatch: pytest.MonkeyPatch, unattended: bool, level: str
) -> None:
    _effort(monkeypatch, level)
    provider = _two_rounds()
    _run(provider, Session(session_id="web:1", unattended=unattended))

    for call in provider.calls:
        assert "thinking" not in call and "output_config" not in call


def test_a_round_cut_off_while_thinking_does_not_send_the_cut_thought_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _effort(monkeypatch, "max")
    provider = _ScriptedProvider(
        [
            _FinalMsg([_ThinkingBlock()], "max_tokens"),
            _FinalMsg([_TextBlock("Done.")], "end_turn"),
        ]
    )
    _run(provider, Session(session_id="dept:ops", unattended=True))

    assert len(provider.calls) == 2
    # The round after one that only thought still thinks, but briefly.
    assert provider.calls[0]["output_config"] == {"effort": "max"}
    assert provider.calls[1]["output_config"] == {"effort": "low"}
    sent = provider.calls[1]["messages"]
    assert not any(
        isinstance(b, dict) and b.get("type") == "thinking"
        for m in sent if isinstance(m["content"], list) for b in m["content"]
    )


def test_a_call_before_a_cut_thought_runs_and_the_thought_is_not_sent_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _effort(monkeypatch, "high")
    looked: list[bool] = []

    async def _look(*_a: Any, **_k: Any) -> str:
        looked.append(True)
        return "nothing new"

    provider = _ScriptedProvider(
        [
            _FinalMsg([_ThinkingBlock(), _ToolUseBlock("t1", "look_around", {}), _ThinkingBlock()], "max_tokens"),
            _FinalMsg([_TextBlock("Done.")], "end_turn"),
        ]
    )

    async def go() -> None:
        token = current_session.set(Session(session_id="dept:ops", unattended=True))
        try:
            with patch("openexecutive.orchestrator.executive.get_provider", return_value=provider), patch.dict(
                "openexecutive.orchestrator.executive._ALL_SKILL_HANDLERS", {"look_around": _look},
            ):
                async for _ in Executive()._stream_agent_loop(
                    system_blocks=[], messages=[{"role": "user", "content": "the morning's work"}],
                    model="claude-haiku-5-5",
                ):
                    pass
        finally:
            current_session.reset(token)

    asyncio.run(go())
    assert looked == [True]
    assistant = provider.calls[1]["messages"][-2]
    assert [b["type"] for b in assistant["content"]] == ["thinking", "tool_use"]
