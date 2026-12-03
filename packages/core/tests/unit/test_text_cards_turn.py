"""Texts held in one round of a turn (executive.py): a text written twice to
one person is one card for its last version, the earlier call answers that it
was replaced, and texts to different people stay on cards of their own."""

from __future__ import annotations

import json
from typing import Any

import pytest

from openexecutive.audit import logger as audit_logger
from openexecutive.orchestrator import take_the_lead

from ._agent_loop_fakes import ToolUseBlock
from .test_mail_touched_lockdown import (  # noqa: F401  (fixtures)
    _careful_holds_no_asked_step,
    _tool_results,
    _turn,
    db,
    quiet,
)


@pytest.fixture
def cards(monkeypatch: pytest.MonkeyPatch) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Every text waits on a card (a Waits rule), and each card is recorded."""
    held: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []

    def asked_wait(tool: str, tool_input: dict[str, Any], *, mcp: bool) -> take_the_lead.Hit | None:
        return take_the_lead.Hit("rule", "a rule says to wait") if tool == "send_text" else None

    def hold(tool: str, tool_input: dict[str, Any], hit: Any, *, source: str, mcp: bool,
             more: list[dict[str, Any]] | None = None, **_: Any) -> int:
        held.append((tool_input, list(more or [])))
        return 100 + len(held)

    monkeypatch.setattr(take_the_lead, "asked_wait", asked_wait)
    monkeypatch.setattr(take_the_lead, "hold", hold)
    return held


DRAFT = {"conversation_id": "c1", "text": "Just saw it. No fix until next summer, letters go out Dec 11-15."}
REWRITE = {"conversation_id": "c1", "text": "Just saw it. Ford doesn't expect a fix until Aug 2027, letters go out Dec 11-15."}


def test_a_text_written_twice_is_one_card_of_its_last_version(cards: list[Any]) -> None:
    _, calls = _turn([ToolUseBlock("t1", "send_text", DRAFT), ToolUseBlock("t2", "send_text", REWRITE)],
                     message="text Curt about the recall")
    assert cards == [(REWRITE, [])]
    results = _tool_results(calls[1])
    assert json.loads(results["t1"])["status"] == "replaced" and "card 101" in json.loads(results["t1"])["note"]
    assert json.loads(results["t2"])["decision_instance_id"] == 101
    # The earlier version is in the audit trail as replaced, with no card.
    rows = [r for r in audit_logger._default_logger.query(event_type="tool_invocation", limit=50)
            if (r.details or {}).get("replaced")]
    assert len(rows) == 1 and rows[0].private and rows[0].details["card"] is False


def test_texts_to_different_people_or_times_keep_their_own_cards(cards: list[Any]) -> None:
    other = {"conversation_id": "c2", "text": "Running late."}
    later = {**DRAFT, "at": "2026-12-04T09:00:00-05:00"}
    _, calls = _turn([
        ToolUseBlock("t1", "send_text", DRAFT),
        ToolUseBlock("t2", "send_text", other),
        ToolUseBlock("t3", "send_text", later),
    ], message="text Curt and Dana")
    assert sorted(c[0]["text"] for c in cards) == sorted([DRAFT["text"], other["text"], later["text"]])
    assert all(more == [] for _, more in cards)
    results = _tool_results(calls[1])
    assert len({json.loads(results[t])["decision_instance_id"] for t in ("t1", "t2", "t3")}) == 3


@pytest.fixture
def level_cards(monkeypatch: pytest.MonkeyPatch) -> list[list[dict[str, Any]]]:
    """Every text waits on a card through ``levels`` (a reason a feature
    noticed: here, text read from outside this turn), and each card is
    recorded with the steps it holds."""
    from openexecutive.orchestrator import levels, outside_content

    held: list[list[dict[str, Any]]] = []

    def hold_many(tool: str, tool_inputs: list[dict[str, Any]], *, mcp: bool, reason: str, **_: Any) -> str:
        held.append(list(tool_inputs))
        return levels.waiting_result(200 + len(held), "it read something from outside")

    monkeypatch.setattr(outside_content, "read_outside", lambda: True)
    monkeypatch.setattr(outside_content, "outside_withholds", lambda tool, tool_input, **_: tool == "send_text")
    monkeypatch.setattr(levels, "outside_step", lambda *a, **kw: (levels.OUTSIDE, None))
    monkeypatch.setattr(levels, "decide", lambda reason, **kw: levels.CARD)
    monkeypatch.setattr(levels, "carriable", lambda *a, **kw: True)
    monkeypatch.setattr(levels, "hold_many", hold_many)
    return held


def test_a_text_written_twice_and_held_by_the_level_is_one_card(level_cards: list[Any]) -> None:
    _, calls = _turn([ToolUseBlock("t1", "send_text", DRAFT), ToolUseBlock("t2", "send_text", REWRITE)],
                     message="text Curt about the recall")
    assert level_cards == [[REWRITE]]
    results = _tool_results(calls[1])
    assert json.loads(results["t1"])["status"] == "replaced" and "card 201" in json.loads(results["t1"])["note"]
    assert json.loads(results["t2"])["decision_instance_id"] == 201


def test_texts_to_two_people_held_by_the_level_keep_their_own_cards(level_cards: list[Any]) -> None:
    other = {"conversation_id": "c2", "text": "Running late."}
    _, calls = _turn([ToolUseBlock("t1", "send_text", DRAFT), ToolUseBlock("t2", "send_text", other)],
                     message="text Curt and Dana")
    assert level_cards == [[DRAFT], [other]]
    results = _tool_results(calls[1])
    assert {json.loads(results[t])["decision_instance_id"] for t in ("t1", "t2")} == {201, 202}
