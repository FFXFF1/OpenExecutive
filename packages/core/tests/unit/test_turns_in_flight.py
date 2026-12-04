"""A chat turn cut off by a restart leaves the person's message and a short
"restarted" reply in its chat (memory/turns_in_flight.py)."""
from collections.abc import Iterator
from pathlib import Path

import pytest

from openexecutive.memory import turns_in_flight
from openexecutive.memory.episodic import initialize_db
from openexecutive.memory.session_store import create_session, load_messages


@pytest.fixture(autouse=True)
def _fresh_process() -> Iterator[None]:
    yield
    turns_in_flight._running.clear()
    turns_in_flight._stopping.clear()


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    db_path = tmp_path / "test.db"
    initialize_db(db_path)
    create_session("s1", "Mail merge", "2026-12-01T00:00:00", caller_person_id=1, db_path=db_path)
    return db_path


def test_a_turn_cut_off_by_a_restart_is_saved_with_a_restarted_reply(db: Path) -> None:
    turns_in_flight.started("t1", "s1", "send the merge to the 256", person_id=12, sender_surface="host", db_path=db)
    # The process went away here: the row stays, nothing else ran.

    assert turns_in_flight.recover(db_path=db) == 1

    msgs = load_messages("s1", db_path=db)
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["content"] == "send the merge to the 256"
    assert msgs[1]["content"] == turns_in_flight.RESTARTED_REPLY
    assert msgs[1]["stopped"] is True
    # Saved once: the next start finds nothing.
    assert turns_in_flight.recover(db_path=db) == 0
    assert len(load_messages("s1", db_path=db)) == 2


def test_a_turn_that_ended_leaves_nothing_to_recover(db: Path) -> None:
    turns_in_flight.started("t2", "s1", "hello", db_path=db)
    assert turns_in_flight.running() >= 1
    turns_in_flight.ended("t2", db_path=db)

    assert turns_in_flight.recover(db_path=db) == 0
    assert load_messages("s1", db_path=db) == []


def test_running_counts_only_turns_still_being_answered(db: Path) -> None:
    before = turns_in_flight.running()
    turns_in_flight.started("t3", "s1", "a", db_path=db)
    turns_in_flight.started("t4", "s1", "b", db_path=db)
    assert turns_in_flight.running() == before + 2
    turns_in_flight.ended("t3", db_path=db)
    turns_in_flight.ended("t4", db_path=db)
    assert turns_in_flight.running() == before


def test_a_chat_deleted_since_is_skipped_and_cleared(db: Path) -> None:
    turns_in_flight.started("t5", "gone", "anything", db_path=db)

    assert turns_in_flight.recover(db_path=db) == 0
    assert turns_in_flight.recover(db_path=db) == 0


def test_recover_with_no_table_yet_saves_nothing(tmp_path: Path) -> None:
    db_path = tmp_path / "empty.db"
    initialize_db(db_path)
    assert turns_in_flight.recover(db_path=db_path) == 0


def test_a_turn_that_ends_while_the_process_stops_is_saved_at_the_next_start(db: Path) -> None:
    """A stop cancels the turns still running, and their finally calls
    ``ended``: once stopping, the record stays for ``recover``."""
    turns_in_flight.started("t6", "s1", "send the merge", db_path=db)
    turns_in_flight.stopping()
    turns_in_flight.ended("t6", db_path=db)
    assert turns_in_flight.running() == 0

    assert turns_in_flight.recover(db_path=db) == 1
    assert [m["content"] for m in load_messages("s1", db_path=db)] == [
        "send the merge", turns_in_flight.RESTARTED_REPLY,
    ]


def test_a_save_that_fails_half_way_is_not_repeated(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.memory import session_store

    turns_in_flight.started("t7", "s1", "the question", db_path=db)
    real = session_store.save_message

    def _fails_on_the_reply(session_id: str, role: str, content: str, **kw: object) -> int:
        if role == "assistant":
            raise RuntimeError("database is locked")
        return real(session_id, role, content, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(session_store, "save_message", _fails_on_the_reply)
    assert turns_in_flight.recover(db_path=db) == 0
    monkeypatch.setattr(session_store, "save_message", real)
    assert turns_in_flight.recover(db_path=db) == 0
    assert [m["content"] for m in load_messages("s1", db_path=db)] == ["the question"]


def test_a_stop_signal_marks_the_process_stopping_then_runs_the_servers_handler() -> None:
    import signal

    from openexecutive.api.main import _note_stop_signals

    seen: list[str] = []
    before = signal.getsignal(signal.SIGTERM)
    before_int = signal.getsignal(signal.SIGINT)
    try:
        signal.signal(signal.SIGTERM, lambda *_a: seen.append("server"))
        _note_stop_signals(lambda: seen.append("stopping"))
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        handler(signal.SIGTERM, None)
        assert seen == ["stopping", "server"]
    finally:
        signal.signal(signal.SIGTERM, before)
        signal.signal(signal.SIGINT, before_int)


def test_a_turn_saved_while_the_process_stops_is_not_repeated(db: Path) -> None:
    """The server lets a running reply finish before it stops: saved, it is
    not one the restart cut off."""
    turns_in_flight.started("t8", "s1", "send the merge", db_path=db)
    turns_in_flight.stopping()
    turns_in_flight.ended("t8", db_path=db, settled=True)

    assert turns_in_flight.recover(db_path=db) == 0
    assert load_messages("s1", db_path=db) == []
