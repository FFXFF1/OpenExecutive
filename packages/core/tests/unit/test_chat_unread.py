"""New in a chat: what the Executive wrote since its owner last read it
(session_store.mark_seen / unread), the Chats badge (GET /sessions/unread)
and opening a chat clearing it (GET /sessions/{id}/messages)."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openexecutive.api.routes import chat as chat_route
from openexecutive.api.routes import sessions as sessions_route
from openexecutive.memory import episodic, session_store
from openexecutive.memory.session_store import (
    create_session,
    list_sessions,
    mark_seen,
    save_message,
    unread_chat_count,
)
from openexecutive.people import store as people_store

ALEX = {"x-caller-email": "alex@example.com"}  # principal
SABIN = {"x-caller-email": "sabin@example.com"}
AT = "2026-11-30T10:00:00+00:00"


@pytest.fixture(autouse=True)
def _quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    chat_route._sessions.clear()
    chat_route._session_starters.clear()
    monkeypatch.setattr("openexecutive.audit.log_event", lambda *_a, **_k: None)


@pytest.fixture()
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    db_path = Path("./episodic_memory.db").resolve()
    monkeypatch.setattr(episodic, "DB_PATH", db_path)
    monkeypatch.setattr(session_store, "DB_PATH", db_path)
    monkeypatch.setattr(people_store, "DB_PATH", tmp_path / "people.db")
    episodic.initialize_db(db_path)
    people_store.initialize_db()
    return db_path


@pytest.fixture()
def people(db: Path) -> dict[str, int]:
    return {
        "alex": people_store.upsert_person(full_name="Alex", is_principal=True, email="alex@example.com"),
        "sabin": people_store.upsert_person(full_name="Sabin", email="sabin@example.com"),
    }


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.delenv("BACKEND_SHARED_SECRET", raising=False)
    app = FastAPI()
    app.include_router(sessions_route.router)
    with TestClient(app) as c:
        yield c


def _chat(sid: str, owner: int, db: Path) -> int:
    """A chat its owner asked in and read the answer to; returns that answer's id."""
    create_session(sid, sid, AT, caller_person_id=owner, db_path=db)
    save_message(sid, "user", "Call Quentin", db_path=db)
    answer = save_message(sid, "assistant", "Calling him now. I'll report back here.", db_path=db)
    mark_seen(sid, owner, answer, db_path=db)
    return answer


def test_a_report_after_what_was_read_is_new_until_read(db: Path) -> None:
    _chat("c1", 1, db)
    _chat("c2", 1, db)
    assert unread_chat_count(1, db_path=db) == 0

    report = save_message("c1", "assistant", "Quentin answered: his email is q@example.com.", db_path=db)
    save_message("c1", "assistant", "I filled in the booking.", db_path=db)

    rows = {r["session_id"]: r for r in list_sessions(1, db_path=db)}
    assert rows["c1"]["unread"] == 2
    assert "unread" not in rows["c2"]
    assert unread_chat_count(1, db_path=db) == 1

    mark_seen("c1", 1, report, db_path=db)
    assert {r["session_id"]: r.get("unread") for r in list_sessions(1, db_path=db)}["c1"] == 1
    mark_seen("c1", 1, report + 1, db_path=db)
    assert unread_chat_count(1, db_path=db) == 0


def test_seen_never_moves_back(db: Path) -> None:
    answer = _chat("c1", 1, db)
    mark_seen("c1", 1, answer - 1, db_path=db)
    assert unread_chat_count(1, db_path=db) == 0


def test_only_the_callers_own_chats_count(db: Path) -> None:
    _chat("mine", 1, db)
    _chat("theirs", 2, db)
    save_message("theirs", "assistant", "Report for them.", db_path=db)
    assert unread_chat_count(1, db_path=db) == 0
    assert unread_chat_count(2, db_path=db) == 1


def test_the_persons_own_words_are_never_new(db: Path) -> None:
    _chat("c1", 1, db)
    save_message("c1", "user", "And one more thing", db_path=db)
    assert unread_chat_count(1, db_path=db) == 0


@pytest.mark.parametrize(
    "sid",
    ["telegram:42", "slack:thread:C1:1700000000.1", "discord:thread:9", "email:thread-abc", "google_chat:spaces/AAA"],
)
def test_a_chat_app_conversation_is_left_out(db: Path, sid: str) -> None:
    create_session(sid, "Elsewhere", AT, caller_person_id=1, db_path=db)
    save_message(sid, "assistant", "Answered there", db_path=db)
    assert unread_chat_count(1, db_path=db) == 0


def test_a_chat_the_executive_started_is_new(db: Path) -> None:
    create_session("bg", "Booked call", AT, caller_person_id=1, db_path=db)
    save_message("bg", "user", "Do it", db_path=db)
    save_message("bg", "assistant", "Done: the call went through.", db_path=db)
    assert unread_chat_count(1, db_path=db) == 1


def test_chats_from_before_the_table_count_as_read(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    episodic.initialize_db(path)
    create_session("old", "Old", AT, caller_person_id=1, db_path=path)
    save_message("old", "assistant", "An old answer", db_path=path)
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE chat_seen")
    episodic.initialize_db(path)
    assert unread_chat_count(1, db_path=path) == 0
    # Only once: a later start doesn't mark new replies read.
    save_message("old", "assistant", "A report", db_path=path)
    episodic.initialize_db(path)
    assert unread_chat_count(1, db_path=path) == 1


def test_badge_counts_the_callers_chats_and_opening_one_clears_it(
    client: TestClient, people: dict[str, int], db: Path
) -> None:
    _chat("c1", people["alex"], db)
    _chat("c2", people["sabin"], db)
    save_message("c1", "assistant", "Quentin answered.", db_path=db)
    save_message("c2", "assistant", "Sabin's report.", db_path=db)

    assert client.get("/sessions/unread", headers=ALEX).json() == {"chats": 1}
    assert client.get("/sessions/unread", headers=SABIN).json() == {"chats": 1}
    listed = {r["session_id"]: r for r in client.get("/sessions", headers=ALEX).json()}
    assert listed["c1"]["unread"] == 1

    assert client.get("/sessions/c1/messages", headers=ALEX).status_code == 200
    assert client.get("/sessions/unread", headers=ALEX).json() == {"chats": 0}
    assert "unread" not in {r["session_id"]: r for r in client.get("/sessions", headers=ALEX).json()}["c1"]
    # Sabin's is still new to Sabin.
    assert client.get("/sessions/unread", headers=SABIN).json() == {"chats": 1}


def test_a_page_only_checking_on_a_chat_leaves_it_new(
    client: TestClient, people: dict[str, int], db: Path
) -> None:
    _chat("c1", people["alex"], db)
    save_message("c1", "assistant", "Done in the background.", db_path=db)
    assert client.get("/sessions/c1/messages?read=false", headers=ALEX).status_code == 200
    assert client.get("/sessions/unread", headers=ALEX).json() == {"chats": 1}


def test_deleting_a_chat_forgets_how_far_it_was_read(db: Path) -> None:
    _chat("c1", 1, db)
    session_store.delete_session("c1", db_path=db)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM chat_seen").fetchone()[0] == 0


def test_a_row_marking_its_own_reply_leaves_an_earlier_report_new(
    client: TestClient, people: dict[str, int], db: Path
) -> None:
    _chat("c1", people["alex"], db)
    save_message("c1", "assistant", "Quentin answered.", db_path=db)  # never seen
    save_message("c1", "user", "Text Quentin thanks", db_path=db)
    answer = save_message("c1", "assistant", "Texted Quentin.", db_path=db)
    assert client.get(f"/sessions/c1/messages?reply={answer}", headers=ALEX).status_code == 200
    assert client.get("/sessions/unread", headers=ALEX).json() == {"chats": 1}


def test_a_row_marking_its_reply_with_nothing_unread_before_it(
    client: TestClient, people: dict[str, int], db: Path
) -> None:
    _chat("c1", people["alex"], db)
    save_message("c1", "user", "Text Quentin thanks", db_path=db)
    answer = save_message("c1", "assistant", "Texted Quentin.", db_path=db)
    later = save_message("c1", "assistant", "Quentin replied: you're welcome.", db_path=db)
    assert client.get(f"/sessions/c1/messages?reply={answer}", headers=ALEX).status_code == 200
    listed = {r["session_id"]: r for r in client.get("/sessions", headers=ALEX).json()}
    assert listed["c1"]["unread"] == 1  # the later reply, not the row's
    # A reply id from another chat marks nothing.
    assert client.get(f"/sessions/c1/messages?reply={later + 100}", headers=ALEX).status_code == 200
    assert client.get("/sessions/unread", headers=ALEX).json() == {"chats": 1}
