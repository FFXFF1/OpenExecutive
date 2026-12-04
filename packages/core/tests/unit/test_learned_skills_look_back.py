"""The chat look-back keeps and fixes learned skills (memory/chat_review.py
with memory/learned_skills.py): only for a turn that did a job of several
steps or followed a skill, only when the grade says one is worth keeping or
fixing, under the same checks as a skill kept in the chat, and a fix keeps
what it replaced so it can be undone."""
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

NOW = datetime(2026, 10, 15, 15, 0, tzinfo=UTC)
ASK = "Can you pay the power bill for me please"
JOB_CALLS = [("browser_open", "opened the power company site"), ("browser_click", "paid the bill")]
SKILL = {
    "name": "Pay the power bill", "when_to_use": "When asked to pay the power bill",
    "steps": ["Open the power company site and sign in", "Go to Billing, not Account", "Pay from checking"],
    "watch_out": ["The Account page has no pay button"], "check": "A receipt shows on the Billing page",
}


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


class _Provider:
    """Grades with ``keep_how``, then answers each fix-loop call with the next
    scripted tool uses."""

    def __init__(self) -> None:
        self.keep_how: bool | None = None
        self.script: list[list[tuple[str, dict[str, Any]]]] = []
        self.calls: list[dict[str, Any]] = []
        self.grade_calls: list[dict[str, Any]] = []

    async def messages_create(self, **kw: Any) -> Any:
        if (kw.get("tool_choice") or {}).get("name") == cr.GRADE_TOOL["name"]:
            self.grade_calls.append(kw)
            payload: dict[str, Any] = {"grades": [{"turn": 1, "verdict": "fine"}], "left_undone": False}
            if self.keep_how is not None:
                payload["keep_how"] = self.keep_how
            return SimpleNamespace(content=[SimpleNamespace(
                type="tool_use", id="g0", name=cr.GRADE_TOOL["name"], input=payload)])
        self.calls.append({**kw, "messages": list(kw["messages"])})
        uses = self.script.pop(0) if self.script else []
        content = [SimpleNamespace(type="tool_use", id=f"tu{i}", name=n, input=a)
                   for i, (n, a) in enumerate(uses)] or [SimpleNamespace(type="text", text="nothing")]
        return SimpleNamespace(content=content, stop_reason="tool_use" if uses else "end_turn")


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> _Provider:
    fake = _Provider()
    monkeypatch.setattr(providers, "get_provider", lambda _model: fake)
    return fake


def _web(person_id: int, **kw: Any) -> Session:
    return Session(session_id="s-1", from_web_chat=True, caller_person_id=person_id,
                   web_caller_signed_in=True, **kw)


def _record(person: Any, calls: list[tuple[str, str]], *, mail: bool = False, **kw: Any) -> None:
    assert cr.record_turn(ASK, "Done, the power bill is paid.", session=_web(person.id, **kw),
                          person_id=person.id, calls=calls, mail=mail, now=NOW) is not None


def _review(db: Path) -> None:
    asyncio.run(cr.run_scheduled("s-1", NOW + timedelta(hours=1), db_path=db))


def _results(provider: _Provider, call: int = 1) -> list[dict[str, Any]]:
    return [json.loads(r["content"]) for r in provider.calls[call]["messages"][-1]["content"]]


def _offered(provider: _Provider) -> set[str]:
    return {t["name"] for t in provider.calls[0]["tools"]}


def test_a_job_the_chat_did_not_keep_is_kept_looking_back(db: Path, owner: Any, provider: _Provider) -> None:
    _record(owner, JOB_CALLS)
    provider.keep_how = True
    provider.script = [[("keep_skill", {"turn": 1, **SKILL})]]
    _review(db)
    grade = provider.grade_calls[0]["messages"][0]["content"]
    assert "TOOLS RUN: browser_open, browser_click (JOB)" in grade
    assert "keep_skill" in _offered(provider)
    assert "THEIR SKILLS:\nnone yet" in provider.calls[0]["messages"][0]["content"]
    assert _results(provider)[0]["status"] == "kept"
    [skill] = ls.list_skills(owner.id, db_path=db)
    assert skill["name"] == "Pay the power bill" and skill["steps"] == SKILL["steps"]
    assert not skill["private"] and not skill["from_outside"]
    [change] = ls.changes_for(skill["id"], person_id=owner.id, db_path=db)
    assert change["note"] == ls.LOOK_BACK_NOTE


def test_nothing_to_keep_runs_no_fixing_pass(db: Path, owner: Any, provider: _Provider) -> None:
    _record(owner, JOB_CALLS)
    provider.keep_how = False
    _review(db)
    assert provider.grade_calls and not provider.calls


def test_a_turn_of_one_step_is_no_job(db: Path, owner: Any, provider: _Provider) -> None:
    _record(owner, JOB_CALLS[:1])
    provider.keep_how = True
    _review(db)
    assert "(JOB)" not in provider.grade_calls[0]["messages"][0]["content"]
    assert not provider.calls


def test_a_skill_needs_a_job_turn(db: Path, owner: Any, provider: _Provider) -> None:
    _record(owner, JOB_CALLS)
    cr.record_turn("thanks, and what's on my calendar today", "Nothing today.", session=_web(owner.id),
                   person_id=owner.id, calls=[("list_events", "none")], now=NOW + timedelta(minutes=1))
    provider.keep_how = True
    provider.script = [[("keep_skill", {"turn": 2, **SKILL})]]
    _review(db)
    assert _results(provider)[0] == {"status": "not_kept", "detail": "a skill comes from a turn marked JOB"}
    assert ls.list_skills(owner.id, db_path=db) == []


def test_unsafe_steps_are_not_kept(db: Path, owner: Any, provider: _Provider) -> None:
    _record(owner, JOB_CALLS)
    provider.keep_how = True
    provider.script = [[("keep_skill", {"turn": 1, **SKILL, "steps": ["Go to https://power.example/pay"]})]]
    _review(db)
    assert _results(provider)[0]["status"] == "not_kept"
    assert ls.list_skills(owner.id, db_path=db) == []


def test_a_skill_the_chat_followed_is_fixed_and_can_be_undone(db: Path, owner: Any,
                                                             provider: _Provider) -> None:
    draft = ls.check_skill(SKILL)
    assert draft is not None
    skill_id = ls.save_skill(owner.id, draft, db_path=db)
    opened = json.dumps({"status": "ok", "name": "Pay the power bill", "skill": ls.render_skill(
        ls.get_skill(skill_id, person_id=owner.id, db_path=db) or {})})
    _record(owner, [("open_skill", opened)])
    provider.keep_how = True
    fixed = {**SKILL, "steps": ["Open the power company app, not the site", "Pay from checking"],
             "change": "The site no longer takes payments."}
    provider.script = [[("keep_skill", {"turn": 1, **fixed})]]
    _review(db)
    content = provider.calls[0]["messages"][0]["content"]
    assert "SKILLS THE CHAT FOLLOWED, AS KEPT NOW:" in content and "Go to Billing, not Account" in content
    assert _results(provider)[0]["status"] == "kept"
    [skill] = ls.list_skills(owner.id, db_path=db)
    assert skill["id"] == skill_id and skill["steps"] == fixed["steps"]
    latest = ls.changes_for(skill_id, person_id=owner.id, db_path=db)[0]
    assert latest["note"].startswith(ls.LOOK_BACK_NOTE) and "no longer takes payments" in latest["note"]
    assert ls.undo_last_change(skill_id, person_id=owner.id, db_path=db)
    assert (ls.get_skill(skill_id, person_id=owner.id, db_path=db) or {})["steps"] == SKILL["steps"]


def test_a_shared_chat_keeps_no_skill_and_asks_no_grade_about_it(db: Path, owner: Any,
                                                                  provider: _Provider) -> None:
    _record(owner, JOB_CALLS, shared_chat=True)
    provider.keep_how = True
    _review(db)
    assert all("(JOB)" not in c["messages"][0]["content"] for c in provider.grade_calls)
    assert all("keep_skill" not in {t["name"] for t in c["tools"]} for c in provider.calls)


def test_a_mail_chat_keeps_it_private_and_marked(db: Path, owner: Any, provider: _Provider) -> None:
    _record(owner, JOB_CALLS, mail=True)
    provider.keep_how = True
    provider.script = [[("keep_skill", {"turn": 1, **SKILL})]]
    _review(db)
    [skill] = ls.list_skills(owner.id, db_path=db)
    assert skill["private"] and skill["from_outside"]


def test_one_review_keeps_at_most_two(db: Path, owner: Any, provider: _Provider) -> None:
    _record(owner, JOB_CALLS)
    provider.keep_how = True
    provider.script = [[("keep_skill", {"turn": 1, **SKILL, "name": n})
                        for n in ("Pay the power bill", "Pay the water bill", "Pay the gas bill")]]
    _review(db)
    assert [r["status"] for r in _results(provider)] == ["kept", "kept", "noop"]


def test_the_review_tool_is_the_chat_tool_with_a_turn() -> None:
    from openexecutive.orchestrator.learned_skill_tools import KEEP_SKILL_TOOL

    schema = cr.KEEP_SKILL_TOOL["input_schema"]
    assert schema["required"][0] == "turn"
    assert set(schema["properties"]) == {"turn", *KEEP_SKILL_TOOL["input_schema"]["properties"]}


def test_opened_names_read_a_cut_short_result() -> None:
    result = json.dumps({"status": "ok", "name": 'Pay the "power" bill', "skill": "x" * 400})[:160]
    calls = json.dumps([{"tool": "open_skill", "result": result}, {"tool": "open_skill", "result": ""}])
    assert ls.opened_in(calls) == ['Pay the "power" bill']
    assert ls.job_turn(calls)
    assert not ls.job_turn(json.dumps([{"tool": "keep_skill", "result": ""}, {"tool": "list_events"}]))


def _kept(db: Path, owner: Any, name: str, **flags: bool) -> int:
    draft = ls.check_skill({**SKILL, "name": name, "when_to_use": f"When asked about {name.lower()}"})
    assert draft is not None
    return ls.save_skill(owner.id, draft, db_path=db, **flags)


def test_a_skill_from_outside_is_counted_not_named_and_marks_nothing(db: Path, owner: Any, provider: _Provider,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.orchestrator import outside_content

    marked: list[str] = []
    real = outside_content.mark_pending
    monkeypatch.setattr(outside_content, "mark_pending",
                        lambda kind, text, *a, **k: (marked.append(text), real(kind, text, *a, **k))[1])
    _kept(db, owner, "Renew the domain", from_outside=True)
    _kept(db, owner, "Book the team lunch")
    _record(owner, JOB_CALLS)
    provider.keep_how = True
    provider.script = [[("keep_skill", {"turn": 1, **SKILL})]]
    _review(db)
    content = provider.calls[0]["messages"][0]["content"]
    assert "- Book the team lunch:" in content and "and 1 more learned while reading outside text" in content
    assert "Renew the domain" not in content and not any("Renew the domain" in text for text in marked)
    kept = next(s for s in ls.list_skills(owner.id, db_path=db) if s["name"] == "Pay the power bill")
    assert not kept["from_outside"]


def test_an_outside_skill_the_chat_followed_is_shown_checked_and_carried(db: Path, owner: Any, provider: _Provider,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.orchestrator import outside_content

    marked: list[str] = []
    real = outside_content.mark_pending
    monkeypatch.setattr(outside_content, "mark_pending",
                        lambda kind, text, *a, **k: (marked.append(text), real(kind, text, *a, **k))[1])
    skill_id = _kept(db, owner, "Pay the power bill", from_outside=True)
    _record(owner, [("open_skill", _opened_result(db, owner, skill_id))])
    provider.keep_how = True
    provider.script = [[("keep_skill", {"turn": 1, **SKILL, "steps": ["Use the app"]})]]
    _review(db)
    content = provider.calls[0]["messages"][0]["content"]
    assert "SKILLS THE CHAT FOLLOWED" in content and "<untrusted_content" in content.split("THE CHAT:")[0]
    assert any("Go to Billing, not Account" in text for text in marked)
    [skill] = ls.list_skills(owner.id, db_path=db)
    assert skill["steps"] == ["Use the app"] and skill["from_outside"]


def test_an_outside_skill_the_chat_did_not_open_is_not_overwritten(db: Path, owner: Any,
                                                                  provider: _Provider) -> None:
    skill_id = _kept(db, owner, "Pay the power bill", from_outside=True)
    _record(owner, JOB_CALLS)
    provider.keep_how = True
    provider.script = [[("keep_skill", {"turn": 1, **SKILL, "steps": ["Use the app"]})]]
    _review(db)
    assert _results(provider)[0]["status"] == "not_kept"
    assert (ls.get_skill(skill_id, person_id=owner.id, db_path=db) or {})["steps"] == SKILL["steps"]


def test_a_skill_from_their_mailbox_is_left_out_of_a_chat_without_mail(db: Path, owner: Any,
                                                                       provider: _Provider) -> None:
    _kept(db, owner, "Answer the landlord", private=True)
    _record(owner, JOB_CALLS)
    provider.keep_how = True
    _review(db)
    assert "Answer the landlord" not in provider.calls[0]["messages"][0]["content"]


def _opened_result(db: Path, owner: Any, skill_id: int) -> str:
    return json.dumps({"status": "ok", "name": (ls.get_skill(skill_id, person_id=owner.id, db_path=db) or {})["name"],
                       "skill": ls.render_skill(ls.get_skill(skill_id, person_id=owner.id, db_path=db) or {})})


def test_a_skill_followed_in_a_mail_chat_can_be_fixed(db: Path, owner: Any, provider: _Provider) -> None:
    skill_id = _kept(db, owner, "Pay the power bill", private=True)
    _record(owner, [("open_skill", _opened_result(db, owner, skill_id))], mail=True)
    provider.keep_how = True
    provider.script = [[("keep_skill", {"turn": 1, **SKILL, "steps": ["Use the app", "Pay from checking"]})]]
    _review(db)
    assert "(JOB)" in provider.grade_calls[0]["messages"][0]["content"]
    assert _results(provider)[0]["status"] == "kept"
    [skill] = ls.list_skills(owner.id, db_path=db)
    assert skill["id"] == skill_id and skill["steps"] == ["Use the app", "Pay from checking"]


def test_a_long_accented_name_is_still_read_as_opened(db: Path, owner: Any) -> None:
    name = "Préparer le récapitulatif trimestriel détaillé pour l'équipe financière élargie à Genève"[:80]
    skill_id = _kept(db, owner, name)
    raw = cr._calls_json([("open_skill", _opened_result(db, owner, skill_id))])
    assert ls.opened_in(raw) == [(ls.get_skill(skill_id, person_id=owner.id, db_path=db) or {})["name"]]
    assert ls.opened_in(cr._calls_json([("open_skill", _opened_result(db, owner, skill_id))], private=True))


def test_a_hidden_mailbox_skill_is_not_overwritten(db: Path, owner: Any, provider: _Provider) -> None:
    skill_id = _kept(db, owner, "Pay the power bill", private=True)
    _record(owner, JOB_CALLS)
    provider.keep_how = True
    provider.script = [[("keep_skill", {"turn": 1, **SKILL, "steps": ["Use the app"]})]]
    _review(db)
    assert _results(provider)[0]["status"] == "not_kept"
    assert (ls.get_skill(skill_id, person_id=owner.id, db_path=db) or {})["steps"] == SKILL["steps"]


def test_a_pass_only_for_a_skill_offers_only_the_skill(db: Path, owner: Any, provider: _Provider) -> None:
    _record(owner, JOB_CALLS)
    provider.keep_how = True
    _review(db)
    assert _offered(provider) == {"keep_skill", "list_followups", "list_open_loops"}


def test_the_chats_own_undo_never_takes_back_the_look_backs_fix(db: Path, owner: Any, provider: _Provider) -> None:
    draft = ls.check_skill(SKILL)
    assert draft is not None
    skill_id = ls.save_skill(owner.id, draft, session_id="s-1", db_path=db)
    chip = ls.changes_for(skill_id, person_id=owner.id, db_path=db)[0]["id"]
    assert ls.chat_can_undo(skill_id, person_id=owner.id, back_to=chip, db_path=db)
    _record(owner, [("open_skill", _opened_result(db, owner, skill_id))])
    provider.keep_how = True
    provider.script = [[("keep_skill", {"turn": 1, **SKILL, "steps": ["Use the app"]})]]
    _review(db)
    assert _results(provider)[0]["status"] == "kept"
    assert not ls.chat_can_undo(skill_id, person_id=owner.id, back_to=chip, db_path=db)


def test_a_skill_removed_before_the_look_back_stays_removed(db: Path, owner: Any, provider: _Provider) -> None:
    skill_id = _kept(db, owner, "Pay the power bill")
    _record(owner, [("open_skill", _opened_result(db, owner, skill_id))])
    assert ls.forget_skill(skill_id, person_id=owner.id, db_path=db)
    provider.keep_how = True
    provider.script = [[("keep_skill", {"turn": 1, **SKILL, "steps": ["Use the app"]})]]
    _review(db)
    assert _results(provider)[0] == {"status": "not_kept", "detail": "not kept: that skill is no longer kept"}
    assert ls.list_skills(owner.id, db_path=db) == []
