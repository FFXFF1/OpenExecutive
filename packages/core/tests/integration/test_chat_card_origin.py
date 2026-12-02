"""The web chat route decides which turns count as someone's ask
(``alerts.origin``): a card a person's own turn makes keeps their words and
chat; a turn the app wrote for them (a briefing hand-off, Approve) leaves
none, and nothing outlives the turn."""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openexecutive.alerts import store as alerts_store
from openexecutive.alerts.origin import from_turn
from openexecutive.api.routes import chat as chat_route
from openexecutive.memory import episodic, session_store
from openexecutive.memory.company_profile import CompanyProfile
from openexecutive.orchestrator.schedule_tools import set_session

ME = 1


@pytest.fixture(autouse=True)
def _reset_route_state() -> None:
    chat_route._sessions.clear()


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    db_path = Path("./episodic_memory.db").resolve()
    monkeypatch.setattr(episodic, "DB_PATH", db_path)
    monkeypatch.setattr(session_store, "DB_PATH", db_path)
    monkeypatch.setattr(alerts_store, "DB_PATH", db_path)
    episodic.initialize_db(db_path)
    alerts_store.initialize_db(db_path)
    return db_path


@pytest.fixture()
def made(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """An Executive whose turn raises one card, as draft_artifact would, and
    keeps the session it ran on."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    from openexecutive.knowledge import retriever
    from openexecutive.onboarding import profile_builder
    from openexecutive.orchestrator import executive as exec_mod
    from openexecutive.utils import session_title

    monkeypatch.setattr(profile_builder, "load_or_create_profile", lambda: CompanyProfile())
    monkeypatch.setattr(retriever, "retrieve", lambda **_k: "")

    async def _no_title(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(session_title, "generate_session_title", _no_title)
    monkeypatch.setattr(chat_route, "_resolve_caller_person_id", lambda _request: ME)
    seen: dict[str, Any] = {}

    class _Exec:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, *, session: Any, **_kwargs: Any) -> AsyncIterator[str]:
            seen["session"] = session
            seen["card"] = alerts_store.insert_alert(
                source="artifact", external_id="", severity="medium",
                headline="Demo video script", body="## Script", topic_tags=["artifact"],
            )
            yield "It's in Made for you."

        async def stream_chat_with_committee(self, **_kwargs: Any) -> AsyncIterator[str]:
            yield "unused"

    monkeypatch.setattr(exec_mod, "Executive", _Exec)
    return seen


def _turn(body: dict[str, Any]) -> str:
    app = FastAPI()
    app.include_router(chat_route.router)
    resp = TestClient(app).post("/chat", json=body)
    assert resp.status_code == 200
    events = [json.loads(x[6:]) for x in resp.text.splitlines() if x.startswith("data: ")]
    return str(next(e["session_id"] for e in events if e.get("type") == "done"))


def test_a_card_from_your_own_turn_keeps_your_words_and_chat(temp_db: Path, made: dict[str, Any]) -> None:
    session_id = _turn({"message": "Make a demo video"})
    card = alerts_store.get_alert(made["card"])
    assert card is not None
    assert (card.origin_person_id, card.origin_ask, card.origin_session_id) == (
        ME, "Make a demo video", session_id,
    )


def test_a_turn_the_app_wrote_leaves_no_ask(temp_db: Path, made: dict[str, Any]) -> None:
    # A briefing hand-off: the message is the Executive's own card.
    _turn({"message": "Here is the card: Reply to Dana", "memory_text": "Reply to Dana"})
    card = alerts_store.get_alert(made["card"])
    assert card is not None
    assert card.origin_person_id is None and card.origin_ask == ""


def test_nothing_outlives_the_turn(temp_db: Path, made: dict[str, Any]) -> None:
    _turn({"message": "Make a demo video"})
    with set_session(made["session"]):
        assert from_turn() is None


def test_an_uploaded_files_text_is_not_the_ask(temp_db: Path, made: dict[str, Any]) -> None:
    app = FastAPI()
    app.include_router(chat_route.router)
    resp = TestClient(app).post(
        "/chat/upload",
        data={"message": "draft a memo from this"},
        files=[("files", ("q3.txt", b"Q3 revenue fell 12% against plan", "text/plain"))],
    )
    assert resp.status_code == 200
    card = alerts_store.get_alert(made["card"])
    assert card is not None and card.origin_person_id == ME
    assert card.origin_ask.startswith("draft a memo from this")
    assert "revenue" not in card.origin_ask
