"""A learned skill that keeps leading to misses is set aside
(memory/learned_skills.py ``note_outcome``), as lessons are retired: the
chat look-back counts each graded turn that opened it, and after
``RETIRE_AFTER`` graded turns with more misses than fine ones it is no longer
offered or opened, listed apart, and can be brought back."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from openexecutive import providers
from openexecutive.audit import logger as audit_logger
from openexecutive.audit import usage
from openexecutive.audit.logger import AuditLogger
from openexecutive.memory import chat_review as cr
from openexecutive.memory import episodic
from openexecutive.memory import learned_skills as ls
from openexecutive.orchestrator.session import Session
from openexecutive.people import registry as people_registry
from openexecutive.people import store as people_store


def _turn_time() -> datetime:
    """When a test's turn runs: just after its skill was kept, as it would
    (taken when the test runs, not at import, which can be minutes earlier)."""
    return datetime.now(UTC) + timedelta(seconds=1)
SKILL = {"name": "Pay the power bill", "when_to_use": "When asked to pay the power bill",
         "steps": ["Open the power company site", "Go to Billing", "Pay from checking"]}


@pytest.fixture(autouse=True)
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    path = tmp_path / "episodic.db"
    monkeypatch.setattr(episodic, "DB_PATH", path)
    monkeypatch.setattr(people_store, "DB_PATH", path)
    episodic.initialize_db(path)
    people_store.initialize_db(path)
    for var in ("OE_LOCAL_LOGIN", "OE_PUBLIC_DEPLOYMENT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("CHAT_REVIEW_ENABLED", "true")
    monkeypatch.setattr(ls, "_enabled", lambda: True)
    monkeypatch.setattr(audit_logger, "_default_logger", AuditLogger(db_path=path))
    monkeypatch.setattr(usage, "log_model_usage", lambda *a, **k: None)
    people_registry.invalidate()
    yield path
    people_registry.invalidate()


@pytest.fixture
def owner() -> Any:
    pid = people_store.upsert_person(full_name="Olivia Owner", is_principal=True, email="olivia@co.example")
    people_registry.invalidate()
    return people_store.get_person(pid)


def _kept(db: Path, person_id: int, name: str = SKILL["name"]) -> int:
    draft = ls.check_skill({**SKILL, "name": name})
    assert draft is not None
    return ls.save_skill(person_id, draft, db_path=db)


def _grade(db: Path, person_id: int, verdicts: list[str], name: str = SKILL["name"]) -> list[int]:
    out: list[int] = []
    for verdict in verdicts:
        out += ls.note_outcome(person_id, [name], verdict, db_path=db)
    return out


def _skill(db: Path, person_id: int, skill_id: int) -> dict[str, Any]:
    skill = ls.get_skill(skill_id, person_id=person_id, db_path=db)
    assert skill is not None
    return skill


def test_more_misses_than_fine_after_enough_turns_sets_it_aside(db: Path) -> None:
    skill_id = _kept(db, 1)
    assert _grade(db, 1, ["miss", "fine", "miss", "miss"]) == []
    assert ls.list_skills(1, db_path=db)
    # Five graded, three misses to two fine: set aside as the fifth lands.
    assert _grade(db, 1, ["fine"]) == [skill_id]
    assert _skill(db, 1, skill_id)["retired_at"] is not None
    assert ls.list_skills(1, db_path=db) == []
    assert [s["id"] for s in ls.list_skills(1, set_aside=True, db_path=db)] == [skill_id]
    assert ls.skills_for(1, "please pay the power bill", db_path=db) == []


def test_mostly_fine_stays(db: Path) -> None:
    skill_id = _kept(db, 1)
    assert _grade(db, 1, ["miss", "miss", "fine", "fine", "fine", "miss"]) == []
    assert _skill(db, 1, skill_id)["retired_at"] is None


def test_too_few_graded_turns_never_set_it_aside(db: Path) -> None:
    skill_id = _kept(db, 1)
    _grade(db, 1, ["miss"] * (ls.RETIRE_AFTER - 1))
    assert _skill(db, 1, skill_id)["retired_at"] is None


def test_only_the_turns_own_person_skill_counts(db: Path) -> None:
    mine, theirs = _kept(db, 1), _kept(db, 2)
    _grade(db, 2, ["miss"] * ls.RETIRE_AFTER)
    assert _skill(db, 1, mine)["retired_at"] is None
    assert _skill(db, 2, theirs)["retired_at"] is not None


def test_unclear_grades_and_other_skills_do_not_count(db: Path) -> None:
    skill_id = _kept(db, 1)
    other = _kept(db, 1, "Book the team lunch")
    for _ in range(ls.RETIRE_AFTER):
        ls.note_outcome(1, [SKILL["name"]], "unclear", db_path=db)
    _grade(db, 1, ["miss"] * ls.RETIRE_AFTER, name="Book the team lunch")
    assert _skill(db, 1, skill_id)["retired_at"] is None
    assert _skill(db, 1, other)["retired_at"] is not None


def test_bring_back_offers_it_again_with_a_fresh_count(db: Path) -> None:
    skill_id = _kept(db, 1)
    _grade(db, 1, ["miss"] * ls.RETIRE_AFTER)
    assert ls.bring_back(skill_id, person_id=2, db_path=db) is None
    back = ls.bring_back(skill_id, person_id=1, db_path=db)
    assert back is not None and back["retired_at"] is None
    assert ls.skills_for(1, "please pay the power bill", db_path=db)
    _grade(db, 1, ["miss"] * (ls.RETIRE_AFTER - 1))
    assert _skill(db, 1, skill_id)["retired_at"] is None


def test_new_steps_start_the_count_again_and_bring_it_back(db: Path) -> None:
    skill_id = _kept(db, 1)
    _grade(db, 1, ["miss"] * (ls.RETIRE_AFTER - 1))
    _kept(db, 1)  # the look-back fixed it after a miss
    _grade(db, 1, ["miss"])
    assert _skill(db, 1, skill_id)["retired_at"] is None
    _grade(db, 1, ["miss"] * ls.RETIRE_AFTER)
    assert _skill(db, 1, skill_id)["retired_at"] is not None
    ls.edit_skill(skill_id, person_id=1, changes={"steps": ["Open the site", "Pay it"]}, db_path=db)
    assert _skill(db, 1, skill_id)["retired_at"] is None


def test_a_set_aside_skill_is_not_opened(db: Path, owner: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.orchestrator import learned_skill_tools
    from openexecutive.orchestrator.schedule_tools import current_session

    skill_id = _kept(db, owner.id)
    monkeypatch.setattr("openexecutive.memory.worked_out._their_own_turn", lambda *_a, **_k: True)
    session = Session(session_id="s-1", from_web_chat=True, caller_person_id=owner.id, web_caller_signed_in=True)
    token = current_session.set(session)
    try:
        assert json.loads(learned_skill_tools._open_skill({"id": skill_id}))["status"] == "ok"
        _grade(db, owner.id, ["miss"] * ls.RETIRE_AFTER)
        out = json.loads(learned_skill_tools._open_skill({"id": skill_id}))
    finally:
        current_session.reset(token)
    assert out["status"] == "not_found"


class _Provider:
    def __init__(self, verdict: str) -> None:
        self.verdict = verdict

    async def messages_create(self, **kw: Any) -> Any:
        if (kw.get("tool_choice") or {}).get("name") == cr.GRADE_TOOL["name"]:
            payload = {"grades": [{"turn": 1, "verdict": self.verdict, "kind": "wrong_result",
                                   "wanted": "the bill paid", "cause": "paid from the wrong account"}],
                       "left_undone": False, "keep_how": False}
            return SimpleNamespace(content=[SimpleNamespace(
                type="tool_use", id="g0", name=cr.GRADE_TOOL["name"], input=payload)])
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="nothing")], stop_reason="end_turn")


def test_the_look_back_counts_a_turn_that_opened_the_skill(db: Path, owner: Any,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    skill_id = _kept(db, owner.id)
    monkeypatch.setattr(providers, "get_provider", lambda _model: _Provider("fine"))
    skill = _skill(db, owner.id, skill_id)
    opened = json.dumps({"status": "ok", "name": skill["name"], "skill": ls.render_skill(skill)})
    session = Session(session_id="s-1", from_web_chat=True, caller_person_id=owner.id, web_caller_signed_in=True)
    turn = _turn_time()
    assert cr.record_turn("Can you pay the power bill for me please", "Done, it is paid.", session=session,
                          person_id=owner.id, calls=[("open_skill", opened)], now=turn) is not None
    asyncio.run(cr.run_scheduled("s-1", turn + timedelta(hours=1), db_path=db))
    import sqlite3

    conn = sqlite3.connect(db)
    try:
        fine, miss = conn.execute(f"SELECT fine_after, miss_after FROM {ls.TABLE} WHERE id = ?",  # noqa: S608
                                  (skill_id,)).fetchone()
    finally:
        conn.close()
    assert (fine, miss) == (1, 0)


class _FixingProvider(_Provider):
    """Grades the turn a miss worth fixing, then keeps new steps for it."""

    def __init__(self) -> None:
        super().__init__("miss")
        self.fix_prompts: list[str] = []

    async def messages_create(self, **kw: Any) -> Any:
        if (kw.get("tool_choice") or {}).get("name") == cr.GRADE_TOOL["name"]:
            payload = {"grades": [{"turn": 1, "verdict": "miss", "kind": "wrong_result",
                                   "wanted": "the bill paid", "cause": "a step no longer worked"}],
                       "left_undone": False, "keep_how": True}
            return SimpleNamespace(content=[SimpleNamespace(
                type="tool_use", id="g0", name=cr.GRADE_TOOL["name"], input=payload)])
        if not self.fix_prompts:
            self.fix_prompts.append(str(kw["messages"][0]["content"]))
            fixed = {**SKILL, "turn": 1, "steps": ["Open the power company site", "Go to Payments", "Pay"]}
            return SimpleNamespace(content=[SimpleNamespace(type="tool_use", id="k0", name="keep_skill",
                                                            input=fixed)], stop_reason="tool_use")
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="done")], stop_reason="end_turn")


def test_the_miss_that_sets_it_aside_can_still_fix_it(db: Path, owner: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    skill_id = _kept(db, owner.id)
    _grade(db, owner.id, ["miss", "fine", "miss", "fine"], name=SKILL["name"])
    fake = _FixingProvider()
    monkeypatch.setattr(providers, "get_provider", lambda _model: fake)
    skill = _skill(db, owner.id, skill_id)
    opened = json.dumps({"status": "ok", "name": skill["name"], "skill": ls.render_skill(skill)})
    session = Session(session_id="s-1", from_web_chat=True, caller_person_id=owner.id, web_caller_signed_in=True)
    turn = _turn_time()
    assert cr.record_turn("Can you pay the power bill for me please", "I couldn't find the pay button.",
                          session=session, person_id=owner.id, calls=[("open_skill", opened)], now=turn) is not None
    asyncio.run(cr.run_scheduled("s-1", turn + timedelta(hours=1), db_path=db))
    # The grade set it aside (the fifth, three misses); the fixing pass still
    # saw the steps it followed, and its fix brought it back.
    assert fake.fix_prompts and "Go to Billing" in fake.fix_prompts[0]
    fixed = _skill(db, owner.id, skill_id)
    assert fixed["retired_at"] is None and fixed["steps"][1] == "Go to Payments"


def test_a_grade_of_the_old_steps_does_not_count_against_new_ones(db: Path) -> None:
    skill_id = _kept(db, 1)
    turn_at = _skill(db, 1, skill_id)["updated_at"]
    _kept(db, 1)  # fixed after that turn ran, before its grade
    for _ in range(ls.RETIRE_AFTER):
        ls.note_outcome(1, [SKILL["name"]], "miss", turn_at=turn_at, db_path=db)
    assert _skill(db, 1, skill_id)["retired_at"] is None
    later = _skill(db, 1, skill_id)["updated_at"]
    assert ls.note_outcome(1, [SKILL["name"]], "miss", turn_at=later, db_path=db) == []


def test_a_db_made_before_these_columns_gets_them(db: Path) -> None:
    import sqlite3

    conn = sqlite3.connect(db)
    try:
        conn.execute(
            f"CREATE TABLE {ls.TABLE} (id INTEGER PRIMARY KEY AUTOINCREMENT, person_id INTEGER NOT NULL, "
            "name TEXT NOT NULL, name_key TEXT NOT NULL, when_to_use TEXT NOT NULL, steps TEXT NOT NULL, "
            "watch_out TEXT NOT NULL DEFAULT '[]', check_text TEXT NOT NULL DEFAULT '', "
            "private INTEGER NOT NULL DEFAULT 0, from_outside INTEGER NOT NULL DEFAULT 0, "
            "session_id TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
            "uses INTEGER NOT NULL DEFAULT 0, last_used_at TEXT)"
        )
        conn.execute(f"CREATE TABLE {ls.META} (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute(f"INSERT INTO {ls.META} VALUES ('outside_marked_since', '2026-12-01T00:00:00+00:00')")
        conn.execute(f"INSERT INTO {ls.TABLE} (person_id, name, name_key, when_to_use, steps, created_at, "
                     "updated_at) VALUES (1, 'Pay the power bill', ?, 'When asked', "
                     "'[\"Pay it\"]', '2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00')",
                     (ls._key("Pay the power bill"),))
        conn.commit()
    finally:
        conn.close()
    [old] = ls.list_skills(1, db_path=db)
    assert old["retired_at"] is None
    _grade(db, 1, ["miss"] * ls.RETIRE_AFTER)
    assert _skill(db, 1, old["id"])["retired_at"] is not None


def test_a_turn_from_before_bring_back_does_not_count(db: Path) -> None:
    skill_id = _kept(db, 1)
    turn_at = _skill(db, 1, skill_id)["updated_at"]
    _grade(db, 1, ["miss"] * ls.RETIRE_AFTER)
    ls.bring_back(skill_id, person_id=1, db_path=db)
    for _ in range(ls.RETIRE_AFTER):
        ls.note_outcome(1, [SKILL["name"]], "miss", turn_at=turn_at, db_path=db)
    assert _skill(db, 1, skill_id)["retired_at"] is None


def test_bring_back_leaves_one_in_use_as_it_is(db: Path) -> None:
    skill_id = _kept(db, 1)
    _grade(db, 1, ["miss"] * (ls.RETIRE_AFTER - 1))
    before = _skill(db, 1, skill_id)["updated_at"]
    again = ls.bring_back(skill_id, person_id=1, db_path=db)
    assert again is not None and again["updated_at"] == before
    assert _grade(db, 1, ["miss"]) == [skill_id]
