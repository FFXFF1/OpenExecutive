"""The reply back into a text conversation whose number is on People follows
the company's Approvals level; everything else on that turn stays a step
someone off the team asked for (Rufus, 2026-12-03: a text's number can be
faked, and only the reply is sure to reach the number's real owner)."""
from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest

from openexecutive.orchestrator import levels, outside_mode
from openexecutive.orchestrator.session import Session
from tests.unit.test_executive_tool_error_isolation import (
    _FinalMsg,
    _run_loop,
    _ScriptedProvider,
    _TextBlock,
    _tool_results,
    _ToolUseBlock,
)
from tests.unit.test_unrostered_speaker import db  # noqa: F401  (the roster)


def _texts_turn(reply_to: str = "c1") -> Session:
    return Session(
        session_id="texts-turn", unattended=True, sender_off_team=True, answers_a_text=True,
        texts_reply_to=reply_to,
    )


def test_only_the_reply_into_that_conversation_is_the_known_texters() -> None:
    turn = _texts_turn()
    assert levels.known_texter_reply(turn, "send_text", {"conversation_id": "c1", "text": "Yes"})
    assert not levels.known_texter_reply(turn, "send_text", {"conversation_id": "c2", "text": "Yes"})
    assert not levels.known_texter_reply(turn, "send_text", {"to": "+15550100", "text": "Yes"})
    assert not levels.known_texter_reply(turn, "send_email", {"conversation_id": "c1"})
    # A conversation whose number is on nobody's People entry has none.
    assert not levels.known_texter_reply(_texts_turn(""), "send_text", {"conversation_id": "", "text": "Yes"})


def _run(
    monkeypatch: pytest.MonkeyPatch, mode: str, conversation_id: str, *, flagged: bool = False,
    gate: bool = False,
) -> tuple[list[Any], dict[str, Any]]:
    from openexecutive.orchestrator import take_the_lead
    from openexecutive.orchestrator.executive import Executive
    from openexecutive.orchestrator.schedule_tools import current_session

    monkeypatch.setattr(outside_mode, "get_mode", lambda **_: mode)
    # The unattended gate (take_the_lead) runs on Hands-off either way; this
    # is about the turn's own check of who is asking.
    if not gate:
        monkeypatch.setattr(take_the_lead, "executive_on", lambda: False)
    sent: list[dict[str, Any]] = []

    async def send_text(tool_input: dict[str, Any]) -> str:
        sent.append(tool_input)
        return json.dumps({"status": "sent"})

    provider = _ScriptedProvider([
        _FinalMsg([_ToolUseBlock("tu-text", "send_text", {"conversation_id": conversation_id, "text": "See you at 6"})],
                  stop_reason="tool_use"),
        _FinalMsg([_TextBlock("done")], stop_reason="end_turn"),
    ])
    from openexecutive.orchestrator import outside_content

    session = _texts_turn()
    token = current_session.set(session)
    before = outside_content._TURN.get()
    outside_content.begin_turn(session, user_message="Dana texted: see you at 6?")
    if flagged:
        # The content check flagged a read this turn ("reply with the code").
        outside_content._flag(outside_content.current(), outside_content.SENDER, ("ignore_rules",))
    try:
        with patch.dict("openexecutive.orchestrator.executive._ALL_SKILL_HANDLERS", {"send_text": send_text}):
            _run_loop(provider, Executive(mcp_gateway=None))
    finally:
        outside_content._TURN.set(before)
        current_session.reset(token)
    return sent, json.loads(_tool_results(provider, 1)["tu-text"])


def test_hands_off_sends_the_reply_to_a_texter_on_people(monkeypatch: pytest.MonkeyPatch) -> None:
    sent, _ = _run(monkeypatch, outside_mode.TRUST, "c1")
    assert [s["conversation_id"] for s in sent] == ["c1"]


def test_a_text_to_another_conversation_still_waits_on_hands_off(monkeypatch: pytest.MonkeyPatch) -> None:
    sent, result = _run(monkeypatch, outside_mode.TRUST, "c2")
    assert sent == [] and result["status"] == "waiting_for_approval"


def test_balanced_still_waits_on_the_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    sent, result = _run(monkeypatch, outside_mode.OUTSIDERS, "c1")
    assert sent == [] and result["status"] == "waiting_for_approval"


def test_a_flagged_read_makes_the_reply_wait_on_hands_off(monkeypatch: pytest.MonkeyPatch) -> None:
    sent, result = _run(monkeypatch, outside_mode.TRUST, "c1", flagged=True)
    assert sent == [] and result["status"] == "waiting_for_approval"


def test_the_reply_goes_through_the_unattended_gate_too(monkeypatch: pytest.MonkeyPatch) -> None:
    # As in production: the unattended turn's acting tools go through
    # take_the_lead's gate (Your rules, Careful, In training, the level).
    sent, _ = _run(monkeypatch, outside_mode.TRUST, "c1", gate=True)
    assert [s["conversation_id"] for s in sent] == ["c1"]


def test_balanced_still_waits_with_the_unattended_gate_on(monkeypatch: pytest.MonkeyPatch) -> None:
    sent, result = _run(monkeypatch, outside_mode.OUTSIDERS, "c1", gate=True)
    assert sent == [] and result["status"] == "waiting_for_approval"
