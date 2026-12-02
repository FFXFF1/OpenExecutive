"""The research addendum honors a Council research_focus override but keeps
the shared contract fixed; the research path passes the resolved knobs."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

os.environ.setdefault("ANTHROPIC_API_KEY", "sk-test-not-used")

from openexecutive.agents import overrides as ov_mod  # noqa: E402
from openexecutive.monitoring.research import prompts as rp  # noqa: E402


@pytest.fixture
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "research_focus_test.db"
    monkeypatch.setattr(ov_mod, "DB_PATH", db)
    ov_mod.invalidate_cache()
    yield db
    ov_mod.invalidate_cache()


def test_addendum_uses_code_default_when_no_override(isolated_db: Path) -> None:
    addendum = rp.research_addendum_for("cso")
    # Shared contract present + the default CSO focus.
    assert "## TASK: RESEARCH FINDINGS" in addendum
    assert "Chief Strategy Officer" in addendum


def test_addendum_never_lets_a_specialist_guess_the_company_tools(isolated_db: Path) -> None:
    """A four-person company with no vendors in its profile got First week
    findings about a Microsoft 365 outage and a Stripe incident, "inferred
    from the likely stack". The contract grounds a vendor finding only in a
    vendor the context names, and keeps the source's own scope."""
    shared = rp.shared_research_addendum()
    assert "implied by the stack" not in shared
    assert "Never guess what the company uses" in shared
    assert "Describe the development exactly as the source does" in shared
    coo = rp.default_research_focus("coo")
    assert "dependencies in the stack" not in coo
    assert "No named vendor, no vendor finding" in coo


def test_addendum_uses_override_focus_when_set(isolated_db: Path) -> None:
    ov_mod.set_override(
        "cso",
        research_focus="\n\nCUSTOM FOCUS: only watch acme.com filings.",
        research_focus_set=True,
        db_path=isolated_db,
    )
    ov_mod.invalidate_cache()
    addendum = rp.research_addendum_for("cso")
    # Shared contract is ALWAYS present (not overridable).
    assert "## TASK: RESEARCH FINDINGS" in addendum
    assert "REQUIRED GROUNDING" in addendum
    # Custom focus replaces the code default.
    assert "CUSTOM FOCUS: only watch acme.com filings." in addendum
    assert "Chief Strategy Officer" not in addendum


def test_specialist_research_passes_resolved_knobs(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """research_one_specialist routes through the research model + deep-reasoning
    knobs and the override-aware addendum."""
    from openexecutive.monitoring.research import specialist_research as sr

    # Pin the research knobs via a Council override on the `research` agent.
    ov_mod.set_override(
        "research", model="claude-cheap-research", model_set=True, db_path=isolated_db
    )
    ov_mod.invalidate_cache()

    captured: dict = {}

    async def fake_analyze_with_tools(user_content: str, **kwargs: object) -> object:
        captured.update(kwargs)
        captured["user_content"] = user_content
        return SimpleNamespace(content=[])

    agent = SimpleNamespace(analyze_with_tools=AsyncMock(side_effect=fake_analyze_with_tools))
    # Web search off so the tool list is deterministic.
    monkeypatch.setattr(sr, "build_web_search_tool", lambda **_kw: None)

    asyncio.run(sr.research_one_specialist("cso", agent, "CONTEXT"))

    assert captured["model_override"] == "claude-cheap-research"
    assert captured["deep_reasoning_override"] is False
    assert "## TASK: RESEARCH FINDINGS" in captured["system_addendum"]


def test_specialist_research_uses_the_research_search_cap(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fan-out's web_search tool is capped by RESEARCH_WEB_SEARCH_MAX_USES,
    not the chat knob — the chat value is multiplied by seven here."""
    from openexecutive.monitoring.research import specialist_research as sr

    monkeypatch.setenv("WEB_SEARCH_MAX_USES", "8")
    monkeypatch.setenv("RESEARCH_WEB_SEARCH_MAX_USES", "2")
    seen: dict = {}

    def fake_build(**kwargs: object) -> dict:
        seen.update(kwargs)
        return {"type": "web_search_20250305", "name": "web_search", **kwargs}

    monkeypatch.setattr(sr, "build_web_search_tool", fake_build)
    tools_seen: dict = {}

    async def fake_analyze_with_tools(user_content: str, **kwargs: object) -> object:
        tools_seen.update(kwargs)
        return SimpleNamespace(content=[])

    agent = SimpleNamespace(analyze_with_tools=AsyncMock(side_effect=fake_analyze_with_tools))
    asyncio.run(sr.research_one_specialist("cfo", agent, "CONTEXT"))
    assert seen == {"max_uses": 2}
    assert any(t.get("name") == "web_search" and t.get("max_uses") == 2 for t in tools_seen["tools"])
