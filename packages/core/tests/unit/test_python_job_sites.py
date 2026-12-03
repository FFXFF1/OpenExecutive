"""A Python job that names sites reaches outside (levels.JOB_SITES): Careful
puts it on an Approve card that keeps the chat it was asked in, Balanced and
Hands-off run it, and a job that names none runs as before."""
from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest

from openexecutive.orchestrator import levels, outside_mode
from openexecutive.orchestrator.session import Session
from openexecutive.workflows import python_job
from tests.unit.test_executive_tool_error_isolation import (
    _FinalMsg,
    _run_loop,
    _ScriptedProvider,
    _TextBlock,
    _tool_results,
    _ToolUseBlock,
)
from tests.unit.test_unrostered_speaker import db  # noqa: F401  (the roster)

pytestmark = pytest.mark.usefixtures("db")


def _turn(
    monkeypatch: pytest.MonkeyPatch, mode: str, job: dict[str, Any], *, web: bool = True,
) -> tuple[list, list, dict[str, Any]]:
    from openexecutive.orchestrator.executive import Executive
    from openexecutive.orchestrator.schedule_tools import current_session

    monkeypatch.setattr(outside_mode, "get_mode", lambda **_: mode)
    monkeypatch.setattr(python_job, "available", lambda: True)
    monkeypatch.setenv("PYTHON_JOB_RUNNER_URL", "https://runner.example.com/run")
    monkeypatch.setenv("PYTHON_JOB_RUNNER_KEY", "k-123")
    monkeypatch.setenv("PYTHON_JOB_RUNNER_SITES", "true")
    ran: list[dict[str, Any]] = []
    held: list[tuple[str, dict[str, Any], str]] = []

    async def run_job(tool_input: dict[str, Any]) -> str:
        ran.append(tool_input)
        return json.dumps({"result": "ok"})

    def hold(tool: str, tool_input: dict[str, Any], *, mcp: bool, reason: str, session: Any = None) -> str:
        held.append((tool, tool_input, reason))
        return json.dumps({"status": "waiting_for_approval", "decision_instance_id": 1})

    monkeypatch.setattr(levels, "hold", hold)
    provider = _ScriptedProvider([
        _FinalMsg([_ToolUseBlock("tu-job", python_job.TOOL_NAME, job)], stop_reason="tool_use"),
        _FinalMsg([_TextBlock("done")], stop_reason="end_turn"),
    ])
    from openexecutive.people.store import find_principal_person

    owner = find_principal_person()
    assert owner is not None
    token = current_session.set(Session(session_id="chat-5", from_web_chat=web, caller_person_id=owner.id))
    try:
        with patch.dict(
            "openexecutive.orchestrator.executive._ALL_SKILL_HANDLERS", {python_job.TOOL_NAME: run_job},
        ):
            _run_loop(provider, Executive(mcp_gateway=None))
    finally:
        current_session.reset(token)
    return ran, held, json.loads(_tool_results(provider, 1)["tu-job"])


def test_careful_puts_a_job_that_reaches_sites_on_a_card_for_its_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    # The model's own _chat is never the one kept.
    job = {"code": "1", "sites": ["api.example.com"], "_chat": "someone-elses"}
    ran, held, result = _turn(monkeypatch, outside_mode.ASK, job)
    assert ran == [] and result["status"] == "waiting_for_approval"
    [(tool, kept, reason)] = held
    assert tool == python_job.TOOL_NAME and reason == levels.JOB_SITES
    assert kept["_chat"] == "chat-5" and kept["sites"] == ["api.example.com"]


def test_a_job_held_outside_a_web_chat_keeps_no_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    """A chat app shows no post made later: tapped, the job runs and
    answers on the card instead."""
    # The owner on their own verified chat app.
    monkeypatch.setattr("openexecutive.orchestrator.executive.principal_only_withheld", lambda session: frozenset())
    job = {"code": "1", "sites": ["api.example.com"], "_chat": "someone-elses"}
    ran, held, result = _turn(monkeypatch, outside_mode.ASK, job, web=False)
    [(tool, kept, reason)] = held
    assert tool == python_job.TOOL_NAME and reason == levels.JOB_SITES and "_chat" not in kept


@pytest.mark.parametrize("mode", [outside_mode.OUTSIDERS, outside_mode.TRUST])
def test_balanced_and_hands_off_run_it(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    ran, held, result = _turn(monkeypatch, mode, {"code": "1", "sites": ["api.example.com"]})
    assert held == [] and result == {"result": "ok"} and len(ran) == 1


def test_a_job_with_no_sites_runs_on_careful(monkeypatch: pytest.MonkeyPatch) -> None:
    ran, held, result = _turn(monkeypatch, outside_mode.ASK, {"code": "1"})
    assert held == [] and result == {"result": "ok"}


def test_the_card_says_which_sites() -> None:
    from openexecutive.orchestrator import take_the_lead

    title = take_the_lead.summarize(
        python_job.TOOL_NAME, {"code": "1", "sites": ["API.example.com", "www.shop.com"]}, mcp=False,
    )
    assert title == "Run a job that reaches api.example.com, www.shop.com"


def test_a_job_that_reaches_sites_reads_the_web(monkeypatch: pytest.MonkeyPatch) -> None:
    """What it prints came from those sites: the turn has read outside
    content, as a web read does, so its later steps are checked for it."""
    monkeypatch.setenv("PYTHON_JOB_RUNNER_URL", "https://runner.example.com/run")
    monkeypatch.setenv("PYTHON_JOB_RUNNER_KEY", "k-123")
    monkeypatch.setenv("PYTHON_JOB_RUNNER_SITES", "true")
    from openexecutive.orchestrator import outside_content

    job = {"code": "1", "sites": ["api.example.com"]}
    assert outside_content.source_of(python_job.TOOL_NAME, job) == outside_content.WEB
    assert outside_content.source_of(python_job.TOOL_NAME, {"code": "1"}) is None


def test_after_a_mail_or_outside_read_a_job_that_reaches_sites_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A job with no network carries on after the owner's mail or an outside
    read; one that reaches sites could carry what was read to them, so the
    mail and outside rules notice it and the level decides."""
    monkeypatch.setenv("PYTHON_JOB_RUNNER_URL", "https://runner.example.com/run")
    monkeypatch.setenv("PYTHON_JOB_RUNNER_KEY", "k-123")
    monkeypatch.setenv("PYTHON_JOB_RUNNER_SITES", "true")
    from openexecutive.delegation import lockdown
    from openexecutive.orchestrator import outside_content

    job = {"code": "1", "text_files": {"m.txt": "mail"}}
    assert not lockdown.mail_touched_withholds(python_job.TOOL_NAME, job)
    assert lockdown.mail_touched_withholds(python_job.TOOL_NAME, {**job, "sites": ["api.example.com"]})
    assert outside_content.outside_withholds(python_job.TOOL_NAME, {**job, "sites": ["api.example.com"]})
