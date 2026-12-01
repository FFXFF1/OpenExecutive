"""A main chat's notes about side chats (from the main chat that was taken
out) are set aside on start-up, so they no longer read as ordinary messages."""

import sqlite3
from pathlib import Path

from openexecutive.memory import episodic, session_store


def test_side_chat_notes_are_set_aside_and_the_rest_kept(tmp_path: Path) -> None:
    db = tmp_path / "e.db"
    episodic.initialize_db(db)
    session_store.create_session("main-1", "Ava", "2026-12-01T00:00:00+00:00", caller_person_id=1, db_path=db)
    session_store.save_message("main-1", "user", "Get three quotes", db_path=db)
    session_store.save_message("main-1", "assistant", "On it.", db_path=db)
    with sqlite3.connect(db) as conn:
        conn.execute("ALTER TABLE chat_messages ADD COLUMN note TEXT")
        conn.execute(
            "INSERT INTO chat_messages (session_id, role, content, created_at, note) "
            "VALUES ('main-1', 'assistant', 'Finance: Quotes: 2 in', '2026-12-01T00:00:00+00:00', "
            "'{\"side_chat\": \"s1\"}')"
        )

    episodic.initialize_db(db)
    episodic.initialize_db(db)  # again: nothing left to move, nothing breaks

    contents = [m["content"] for m in session_store.load_messages("main-1", db_path=db)]
    assert contents == ["Get three quotes", "On it."]
    with sqlite3.connect(db) as conn:
        kept = conn.execute("SELECT content FROM chat_message_notes_set_aside").fetchall()
    assert kept == [("Finance: Quotes: 2 in",)]


def test_deleting_a_chat_takes_its_main_chat_leftovers(tmp_path: Path) -> None:
    db = tmp_path / "e.db"
    episodic.initialize_db(db)
    for sid in ("main-1", "side-1", "other"):
        session_store.create_session(sid, sid, "2026-12-01T00:00:00+00:00", caller_person_id=1, db_path=db)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE main_chats (person_id INTEGER, session_id TEXT, summary TEXT)")
        conn.execute("CREATE TABLE side_chats (session_id TEXT, main_session_id TEXT, report TEXT)")
        conn.execute("CREATE TABLE chat_message_notes_set_aside (session_id TEXT, content TEXT)")
        conn.execute("INSERT INTO main_chats VALUES (1, 'main-1', 'older talk')")
        conn.execute("INSERT INTO side_chats VALUES ('side-1', 'main-1', 'found it')")
        conn.execute("INSERT INTO side_chats VALUES ('side-2', 'other', 'kept')")
        conn.execute("INSERT INTO chat_message_notes_set_aside VALUES ('main-1', 'Finance: 2 in')")

    assert session_store.delete_session("main-1", db_path=db)

    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM main_chats").fetchone() == (0,)
        assert conn.execute("SELECT session_id FROM side_chats").fetchall() == [("side-2",)]
        assert conn.execute("SELECT COUNT(*) FROM chat_message_notes_set_aside").fetchone() == (0,)


def test_deleting_a_chat_where_the_main_chat_never_ran(tmp_path: Path) -> None:
    db = tmp_path / "e.db"
    episodic.initialize_db(db)
    session_store.create_session("c", "c", "2026-12-01T00:00:00+00:00", caller_person_id=1, db_path=db)
    assert session_store.delete_session("c", db_path=db)
