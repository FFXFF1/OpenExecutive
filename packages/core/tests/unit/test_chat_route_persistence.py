"""Tests for the chat route session handling.

Covers:
- `_get_or_create_session` is idempotent (same id → same Session).
- The chat endpoint persists the session row to SQLite before streaming any
  response chunks, so a mid-turn failure can't leave a ghost in-memory session
  without a DB row.
"""
from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openexecutive.api.routes import chat as chat_route
from openexecutive.memory import episodic, session_store
from openexecutive.memory.company_profile import CompanyProfile


def _all_sessions(db_path: Path) -> list[dict[str, Any]]:
    """Direct query, unscoped. These tests verify the persistence layer
    writes the row at all; ownership filtering is covered in
    `test_session_store` and `test_chat_route_principal`.
    """
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT s.session_id, s.title, s.caller_person_id,
                   COUNT(m.id) AS message_count
            FROM sessions s
            LEFT JOIN chat_messages m ON m.session_id = s.session_id
            GROUP BY s.session_id
            ORDER BY s.updated_at DESC
            """,
        ).fetchall()
    return [dict(r) for r in rows]


@pytest.fixture(autouse=True)
def _reset_route_state() -> None:
    chat_route._sessions.clear()
    chat_route._active_stops.clear()


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # session_store/episodic functions bind DB_PATH as default arg at import
    # time. The default is `Path("./episodic_memory.db")`, i.e. relative to
    # cwd. Chdir so all writes land in tmp_path.
    monkeypatch.chdir(tmp_path)
    db_path = Path("./episodic_memory.db").resolve()
    monkeypatch.setattr(episodic, "DB_PATH", db_path)
    monkeypatch.setattr(session_store, "DB_PATH", db_path)
    episodic.initialize_db(db_path)
    return db_path


class _FakeProfile(CompanyProfile):
    pass


@pytest.fixture()
def patched_deps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    from openexecutive.onboarding import profile_builder

    def _load_profile() -> CompanyProfile:
        return _FakeProfile()

    monkeypatch.setattr(profile_builder, "load_or_create_profile", _load_profile)

    from openexecutive.knowledge import retriever

    def _retrieve(query: str, specialist_name: Any = None, store: Any = None, **_k: Any) -> str:
        return ""

    monkeypatch.setattr(retriever, "retrieve", _retrieve)

    # Default to a no-op title generator so tests don't reach the live
    # Anthropic API. Individual tests can override this.
    from openexecutive.utils import session_title as _title_mod

    async def _no_title(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(_title_mod, "generate_session_title", _no_title)


def test_get_or_create_session_idempotent(temp_db: Path, patched_deps: None) -> None:
    """Two calls with same session_id return the same Session object."""

    class _Req:
        class _App:
            class _State:
                pass
            state = _State()

        app = _App()

    req: Any = _Req()
    s1 = asyncio.run(chat_route._get_or_create_session("abc-123", req))
    s2 = asyncio.run(chat_route._get_or_create_session("abc-123", req))
    assert s1 is s2
    assert s1.session_id == "abc-123"


def test_resumed_session_sees_turns_saved_elsewhere(temp_db: Path, patched_deps: None) -> None:
    """Going back to a chat here sees the turns another channel added to it.

    A chat app's conversation (Telegram, Slack) can be continued on the web,
    then in the app, then here again. The app's adapter saves its turns
    straight to the store, so the Session cached here must re-read them or
    the next answer misses them.
    """

    class _Req:
        class _App:
            class _State:
                pass
            state = _State()

        app = _App()

    req: Any = _Req()
    sid = "telegram:42"
    session_store.save_message(sid, "user", "Draft the board update")
    session_store.save_message(sid, "assistant", "Here is a draft.")

    first = asyncio.run(chat_route._get_or_create_session(sid, req))
    assert [m["content"] for m in first.conversation_history] == [
        "Draft the board update",
        "Here is a draft.",
    ]
    first.speaker_verified = True

    # Two turns in the Telegram app, saved by its adapter.
    session_store.save_message(sid, "user", "Make it shorter")
    session_store.save_message(sid, "assistant", "Shorter draft.")

    again = asyncio.run(chat_route._get_or_create_session(sid, req))
    assert again is first
    assert [m["content"] for m in again.get_recent_history()] == [
        "Draft the board update",
        "Here is a draft.",
        "Make it shorter",
        "Shorter draft.",
    ]
    # The rest of the live session is kept.
    assert again.speaker_verified is True


def test_resumed_session_keeps_live_history_when_the_store_cannot_be_read(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed re-read answers from the history already held, not an error."""

    class _Req:
        class _App:
            class _State:
                pass
            state = _State()

        app = _App()

    req: Any = _Req()
    sid = "abc-456"
    session_store.save_message(sid, "user", "What is our runway?")
    session_store.save_message(sid, "assistant", "About 14 months.")
    first = asyncio.run(chat_route._get_or_create_session(sid, req))

    def _locked(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(session_store, "load_messages", _locked)
    again = asyncio.run(chat_route._get_or_create_session(sid, req))
    assert again is first
    assert [m["content"] for m in again.conversation_history] == [
        "What is our runway?",
        "About 14 months.",
    ]


def test_chat_endpoint_persists_session_before_streaming(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even if the executive yields nothing, the session row is in SQLite."""
    from openexecutive.orchestrator import executive as exec_mod

    class _EmptyExecutive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            # Yield nothing — simulates an immediate failure with no chunks.
            if False:
                yield ""
            return

    monkeypatch.setattr(exec_mod, "Executive", _EmptyExecutive)

    app = FastAPI()
    app.include_router(chat_route.router)
    client = TestClient(app)

    resp = client.post("/chat", json={"message": "hello world"})
    assert resp.status_code == 200
    # Drain the SSE body.
    _ = resp.text

    rows = _all_sessions(temp_db)
    assert len(rows) == 1
    assert rows[0]["title"] == "hello world"
    # No assistant response was produced → no chat_messages rows.
    assert rows[0]["message_count"] == 0


def test_chat_endpoint_persists_messages_on_success(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openexecutive.orchestrator import executive as exec_mod

    class _RealExecutive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            for piece in ("Hello", " ", "world"):
                yield piece
                await asyncio.sleep(0)

    monkeypatch.setattr(exec_mod, "Executive", _RealExecutive)

    app = FastAPI()
    app.include_router(chat_route.router)
    client = TestClient(app)

    resp = client.post("/chat", json={"message": "ping"})
    assert resp.status_code == 200
    body = resp.text
    assert '"type": "done"' in body
    assert '"type": "chunk"' in body

    msgs = _all_sessions(temp_db)
    assert len(msgs) == 1
    assert msgs[0]["message_count"] == 2  # user + assistant


def test_a_turn_is_noted_while_it_runs_and_cleared_once_saved(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the reply runs, the person's message is on record
    (``turns_in_flight``), so a restart mid-answer can still save it; once
    the turn is saved the record is gone."""
    from openexecutive.memory import turns_in_flight
    from openexecutive.orchestrator import executive as exec_mod

    seen: list[tuple[str, ...]] = []

    def _noted() -> list[tuple[str, ...]]:
        with sqlite3.connect(temp_db) as conn:
            return conn.execute("SELECT session_id, message FROM turns_in_flight").fetchall()

    class _Executive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            seen.extend(_noted())
            assert turns_in_flight.running() >= 1
            yield "Done"

    monkeypatch.setattr(exec_mod, "Executive", _Executive)

    app = FastAPI()
    app.include_router(chat_route.router)
    resp = TestClient(app).post("/chat", json={"message": "send the merge"})
    assert '"type": "done"' in resp.text

    assert [row[1] for row in seen] == ["send the merge"]
    assert _noted() == []
    assert turns_in_flight.recover() == 0


def test_a_turn_cancelled_while_the_app_runs_leaves_no_record(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page closes mid-answer and the server cancels the stream, while
    this process keeps running: not a turn a restart cut off, so no
    "restarted" reply turns up in its chat at the next start."""
    import json as _json

    from openexecutive.memory import turns_in_flight
    from openexecutive.orchestrator import executive as exec_mod

    class _SlowExecutive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            yield "Working"
            await asyncio.sleep(30)
            yield "never"

    monkeypatch.setattr(exec_mod, "Executive", _SlowExecutive)

    app = FastAPI()
    app.include_router(chat_route.router)

    async def _drive() -> None:
        body = _json.dumps({"message": "send the merge"}).encode()
        got_chunk = asyncio.Event()
        sent_body = False

        async def receive() -> dict[str, Any]:
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body, "more_body": False}
            await got_chunk.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.body" and b"Working" in message.get("body", b""):
                got_chunk.set()

        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
            "scheme": "http", "path": "/chat", "raw_path": b"/chat", "query_string": b"",
            "root_path": "", "headers": [(b"content-type", b"application/json")],
            "client": ("testclient", 1), "server": ("testserver", 80),
        }
        await asyncio.wait_for(app(scope, receive, send), timeout=20)

    asyncio.run(_drive())

    with sqlite3.connect(temp_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM turns_in_flight").fetchone() == (0,)
    assert turns_in_flight.recover() == 0


def test_a_turn_saved_while_the_app_stops_leaves_no_record(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server lets a reply finish after it was told to stop: the turn is
    saved, so the next start adds no "restarted" reply after the answer."""
    from openexecutive.memory import turns_in_flight
    from openexecutive.orchestrator import executive as exec_mod

    class _Executive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            turns_in_flight.stopping()  # the stop signal arrives mid-answer
            yield "Done"

    monkeypatch.setattr(exec_mod, "Executive", _Executive)

    app = FastAPI()
    app.include_router(chat_route.router)
    try:
        resp = TestClient(app).post("/chat", json={"message": "send the merge"})
        assert '"type": "done"' in resp.text
        with sqlite3.connect(temp_db) as conn:
            assert conn.execute("SELECT COUNT(*) FROM turns_in_flight").fetchone() == (0,)
    finally:
        turns_in_flight._stopping.clear()


def test_a_stop_while_the_new_chat_is_being_named_leaves_no_record(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The question and answer are saved, then the stop cancels the turn while
    the first turn names the chat: nothing was cut off, so the next start
    must not repeat the question."""
    from openexecutive.memory import turns_in_flight
    from openexecutive.orchestrator import executive as exec_mod
    from openexecutive.utils import chat_topics

    class _Executive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            yield "Done"

    async def _named_as_the_stop_lands(*_a: Any, **_k: Any) -> None:
        turns_in_flight.stopping()
        raise asyncio.CancelledError

    monkeypatch.setattr(exec_mod, "Executive", _Executive)
    monkeypatch.setattr(chat_topics, "name_chat", _named_as_the_stop_lands)

    app = FastAPI()
    app.include_router(chat_route.router)
    try:
        with contextlib.suppress(BaseException):
            TestClient(app).post("/chat", json={"message": "send the merge"})
        with sqlite3.connect(temp_db) as conn:
            assert conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone() == (2,)
            assert conn.execute("SELECT COUNT(*) FROM turns_in_flight").fetchone() == (0,)
    finally:
        turns_in_flight._stopping.clear()


def test_chat_endpoint_persists_partial_turn_on_disconnect(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the client disconnects mid-response, the user message and the
    partial assistant reply produced so far must still be persisted — leaving
    a chat mid-stream should not lose the turn."""
    import starlette.requests

    from openexecutive.orchestrator import executive as exec_mod

    class _SlowExecutive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            # Stream forever; the route should break out when the client
            # "disconnects" (simulated below) after the first chunk.
            yield "partial answer"
            while True:
                await asyncio.sleep(0)
                yield "..."

    monkeypatch.setattr(exec_mod, "Executive", _SlowExecutive)

    # `is_disconnected()` is polled at the top of every loop iteration. Report
    # connected for the first poll (so one chunk streams), then disconnected.
    poll_count = {"n": 0}

    async def _fake_is_disconnected(self: Any) -> bool:
        poll_count["n"] += 1
        return poll_count["n"] > 1

    monkeypatch.setattr(
        starlette.requests.Request, "is_disconnected", _fake_is_disconnected
    )

    app = FastAPI()
    app.include_router(chat_route.router)
    client = TestClient(app)

    resp = client.post("/chat", json={"message": "explain our burn rate"})
    assert resp.status_code == 200
    _ = resp.text  # drain SSE

    rows = _all_sessions(temp_db)
    assert len(rows) == 1
    # User + partial assistant both persisted despite the disconnect.
    assert rows[0]["message_count"] == 2

    saved = session_store.load_messages(rows[0]["session_id"])
    assert [m["role"] for m in saved] == ["user", "assistant"]
    assert saved[0]["content"] == "explain our burn rate"
    assert saved[1]["content"] == "partial answer"

    # The live in-memory Session must agree with what was persisted. The
    # Executive's own post-turn block is skipped when its generator is closed
    # early, so without the route mirroring the turn here the live Session
    # would disagree with the store until the next turn re-read it.
    session = chat_route._sessions[rows[0]["session_id"]]
    assert session.conversation_history == [
        {"role": "user", "content": "explain our burn rate"},
        {"role": "assistant", "content": "partial answer"},
    ]


def test_chat_endpoint_renames_session_after_first_turn(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a successful first turn, the session title is replaced by the
    Haiku-generated topic title — not the truncated user message."""
    from openexecutive.orchestrator import executive as exec_mod
    from openexecutive.utils import session_title as _title_mod

    class _RealExecutive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            for piece in ("Pricing tiers", " ", "depend on"):
                yield piece
                await asyncio.sleep(0)

    monkeypatch.setattr(exec_mod, "Executive", _RealExecutive)

    captured: dict[str, tuple[str, str]] = {}

    async def _fake_title(user_msg: str, assistant_msg: str, **_kwargs: Any) -> str:
        captured["call"] = (user_msg, assistant_msg)
        return "Enterprise pricing strategy"

    monkeypatch.setattr(_title_mod, "generate_session_title", _fake_title)

    app = FastAPI()
    app.include_router(chat_route.router)
    client = TestClient(app)

    resp = client.post(
        "/chat",
        json={"message": "How should we price the enterprise tier?"},
    )
    assert resp.status_code == 200
    _ = resp.text  # drain SSE

    rows = _all_sessions(temp_db)
    assert len(rows) == 1
    assert rows[0]["title"] == "Enterprise pricing strategy"
    assert captured["call"][0] == "How should we price the enterprise tier?"
    assert captured["call"][1] == "Pricing tiers depend on"


def test_chat_endpoint_keeps_fallback_title_when_llm_fails(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If generate_session_title returns None (e.g. Haiku failure), the
    truncated-message fallback title set by create_session() is preserved."""
    from openexecutive.orchestrator import executive as exec_mod
    from openexecutive.utils import session_title as _title_mod

    class _RealExecutive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            yield "ok"

    monkeypatch.setattr(exec_mod, "Executive", _RealExecutive)

    async def _fail(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(_title_mod, "generate_session_title", _fail)

    app = FastAPI()
    app.include_router(chat_route.router)
    client = TestClient(app)

    resp = client.post("/chat", json={"message": "what's our runway?"})
    assert resp.status_code == 200
    _ = resp.text

    rows = _all_sessions(temp_db)
    assert len(rows) == 1
    assert rows[0]["title"] == "what's our runway?"  # fallback preserved


def test_chat_endpoint_survives_title_gen_exception(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A raise from generate_session_title must not break the turn — the
    response is still persisted, `done` still fires, and the session keeps
    its fallback title."""
    from openexecutive.orchestrator import executive as exec_mod
    from openexecutive.utils import session_title as _title_mod

    class _RealExecutive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            yield "answer"

    monkeypatch.setattr(exec_mod, "Executive", _RealExecutive)

    async def _boom(*_args: Any, **_kwargs: Any) -> str:
        raise RuntimeError("simulated Anthropic outage")

    monkeypatch.setattr(_title_mod, "generate_session_title", _boom)

    app = FastAPI()
    app.include_router(chat_route.router)
    client = TestClient(app)

    resp = client.post("/chat", json={"message": "what is the meaning of life?"})
    assert resp.status_code == 200
    body = resp.text
    assert '"type": "done"' in body  # turn still completes

    rows = _all_sessions(temp_db)
    assert len(rows) == 1
    assert rows[0]["title"] == "what is the meaning of life?"  # fallback held
    assert rows[0]["message_count"] == 2  # user + assistant both persisted


def test_a_reply_the_asker_watched_is_not_new_to_them(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Chats badge counts what landed while the person wasn't looking,
    not the answer they just read as it streamed."""
    from openexecutive.orchestrator import executive as exec_mod

    class _RealExecutive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            yield "Calling him now."

    monkeypatch.setattr(exec_mod, "Executive", _RealExecutive)
    monkeypatch.setattr(chat_route, "_resolve_caller_person_id", lambda _req: 7)

    app = FastAPI()
    app.include_router(chat_route.router)
    client = TestClient(app)

    resp = client.post("/chat", json={"message": "Call Quentin"})
    assert '"type": "done"' in resp.text
    (row,) = _all_sessions(temp_db)
    assert row["caller_person_id"] == 7
    assert session_store.unread_chat_count(7) == 0

    # The report back that lands later is new until they open the chat.
    session_store.save_message(row["session_id"], "assistant", "Quentin answered.")
    assert session_store.unread_chat_count(7) == 1


def test_something_saved_while_the_turn_ran_stays_new(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A text's outcome saved into the chat while a later turn streams is
    not marked read with that turn's reply: the person never saw it."""
    from openexecutive.orchestrator import executive as exec_mod

    class _RealExecutive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            (row,) = _all_sessions(temp_db)
            session_store.save_message(row["session_id"], "assistant", "I couldn't text Quentin.")
            yield "Here is the follow-up."

    monkeypatch.setattr(exec_mod, "Executive", _RealExecutive)
    monkeypatch.setattr(chat_route, "_resolve_caller_person_id", lambda _req: 7)

    app = FastAPI()
    app.include_router(chat_route.router)
    client = TestClient(app)

    resp = client.post("/chat", json={"message": "And the follow-up?"})
    assert '"type": "done"' in resp.text
    assert session_store.unread_chat_count(7) == 1


def test_a_report_the_page_never_showed_stays_new_after_a_turn(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A report saved after the person last read the chat, and before they
    asked again, is not marked read with the new reply."""
    from openexecutive.orchestrator import executive as exec_mod

    class _RealExecutive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            yield "An answer."

    monkeypatch.setattr(exec_mod, "Executive", _RealExecutive)
    monkeypatch.setattr(chat_route, "_resolve_caller_person_id", lambda _req: 7)

    app = FastAPI()
    app.include_router(chat_route.router)
    client = TestClient(app)

    first = client.post("/chat", json={"message": "Text Quentin"})
    assert '"type": "done"' in first.text
    (row,) = _all_sessions(temp_db)
    sid = row["session_id"]
    assert session_store.unread_chat_count(7) == 0
    session_store.save_message(sid, "assistant", "I couldn't text Quentin.")

    chat_route._sessions.clear()
    second = client.post("/chat", json={"message": "And the board deck?", "session_id": sid})
    assert '"type": "done"' in second.text
    (row,) = _all_sessions(temp_db)
    assert row["message_count"] == 5  # the same chat
    assert session_store.unread_chat_count(7) == 1


def test_a_background_turns_reply_is_new_to_its_asker(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn that runs on the server (an approved card's go) answers while
    the person isn't watching: its reply lights the Chats badge."""
    import time

    from openexecutive.orchestrator import executive as exec_mod

    class _RealExecutive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            yield "Called Quentin: he'll send the forms."

    monkeypatch.setattr(exec_mod, "Executive", _RealExecutive)
    monkeypatch.setattr(chat_route, "_resolve_caller_person_id", lambda _req: 7)

    app = FastAPI()
    app.include_router(chat_route.router)
    with TestClient(app) as client:
        resp = client.post("/chat/background", json={"message": "Call Quentin"})
        assert resp.status_code == 202, resp.text
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            rows = _all_sessions(temp_db)
            if rows and rows[0]["message_count"] == 2:
                break
            time.sleep(0.02)
    (row,) = _all_sessions(temp_db)
    assert row["message_count"] == 2
    assert session_store.unread_chat_count(7) == 1


def test_a_reply_its_asker_left_mid_answer_is_new_to_them(
    temp_db: Path, patched_deps: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import starlette.requests

    from openexecutive.orchestrator import executive as exec_mod

    class _SlowExecutive:
        _THINKING = exec_mod.Executive._THINKING

        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def stream_chat(self, **_kwargs: Any) -> AsyncIterator[str]:
            yield "partial answer"
            while True:
                await asyncio.sleep(0)
                yield "..."

    monkeypatch.setattr(exec_mod, "Executive", _SlowExecutive)
    monkeypatch.setattr(chat_route, "_resolve_caller_person_id", lambda _req: 7)
    poll_count = {"n": 0}

    async def _fake_is_disconnected(self: Any) -> bool:
        poll_count["n"] += 1
        return poll_count["n"] > 1

    monkeypatch.setattr(starlette.requests.Request, "is_disconnected", _fake_is_disconnected)

    app = FastAPI()
    app.include_router(chat_route.router)
    client = TestClient(app)
    _ = client.post("/chat", json={"message": "explain our burn rate"}).text

    (row,) = _all_sessions(temp_db)
    assert row["message_count"] == 2
    assert session_store.unread_chat_count(7) == 1
