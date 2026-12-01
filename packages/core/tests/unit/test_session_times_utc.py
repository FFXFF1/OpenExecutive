"""Chat times reach the browser with their UTC offset (memory.session_store.as_utc)."""

from datetime import UTC
from pathlib import Path

from openexecutive.memory import episodic, session_store
from openexecutive.memory.session_store import (
    as_utc,
    create_session,
    get_session_metadata,
    list_sessions,
)
from openexecutive.orchestrator.session import Session


def test_as_utc_adds_the_offset_only_when_missing() -> None:
    assert as_utc("2026-12-01T03:10:33.095623") == "2026-12-01T03:10:33.095623+00:00"
    assert as_utc("2026-12-01T03:10:33") == "2026-12-01T03:10:33+00:00"
    for kept in ("2026-12-01T03:10:33+00:00", "2026-12-01T03:10:33Z", "2026-11-30T22:10:33-05:00", "", None, "2026-12-01"):
        assert as_utc(kept) == kept


def test_a_new_session_is_stamped_in_utc() -> None:
    assert Session().created_at.tzinfo is UTC


def test_listed_chats_carry_the_offset(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    episodic.initialize_db(db)
    create_session("old", "Old", "2026-12-01T03:10:33.095623", caller_person_id=1, db_path=db)
    session_store.save_message("old", "user", "hi", db_path=db)
    rows = [r for r in list_sessions(caller_person_id=1, db_path=db) if r["session_id"] == "old"]
    assert rows and rows[0]["created_at"].endswith("+00:00") and rows[0]["updated_at"].endswith("+00:00")
    meta = get_session_metadata("old", db_path=db)
    assert meta is not None and meta["created_at"].endswith("+00:00")
