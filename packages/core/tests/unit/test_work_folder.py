"""The work folder (workflows/work_folder.py): files a Python job keeps for
a later job, in the folder of the person the work is for or the company's,
and the Documents page's routes over it (api/routes/work_folder.py)."""
from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("ANTHROPIC_API_KEY", "sk-test-not-used")

from openexecutive.api.routes import python_jobs as jobs_route  # noqa: E402
from openexecutive.api.routes import work_folder as route  # noqa: E402
from openexecutive.orchestrator import levels  # noqa: E402
from openexecutive.orchestrator.schedule_tools import current_session  # noqa: E402
from openexecutive.workflows import chat_tools, python_job, saved_tools, work_folder  # noqa: E402


@pytest.fixture(autouse=True)
def company(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("COMPANY_PROFILE_PATH", str(tmp_path / "profile.yaml"))
    monkeypatch.setattr("openexecutive.audit.log_event", lambda *a, **k: None)
    monkeypatch.setattr(saved_tools, "DB_PATH", tmp_path / "tools.db")
    monkeypatch.setattr(python_job, "available", lambda: True)
    return tmp_path


def _person(pid: int, *, principal: bool = False) -> Any:
    return SimpleNamespace(id=pid, is_principal=principal, kind="team", archived=False)


@pytest.fixture(autouse=True)
def people(monkeypatch: pytest.MonkeyPatch) -> dict[int, Any]:
    """People 1 (the owner) and 2 (a teammate); 9 is a contact."""
    roster = {1: _person(1, principal=True), 2: _person(2), 9: SimpleNamespace(id=9, is_principal=False,
                                                                              kind="contact", archived=False)}
    monkeypatch.setattr("openexecutive.people.store.get_person", lambda pid: roster.get(pid))
    return roster


def test_keep_take_list_and_remove() -> None:
    assert work_folder.keep("p2", {"clean.csv": b"a,b\n"}, made_by="chat", made_in="s1") == ["clean.csv"]
    work_folder.keep(work_folder.COMPANY, {"plan.md": b"# plan"}, made_by="background work", made_in="Sales")
    taken = work_folder.take(["p2", "company"], ["clean.csv", "company/plan.md"], used_by="workflow", used_in="Weekly")
    assert taken == work_folder.Taken({"clean.csv": b"a,b\n", "plan.md": b"# plan"}, from_private=True)
    [entry] = work_folder.list_files("p2")
    assert (entry.name, entry.made_by, entry.used_by, entry.used_in) == ("clean.csv", "chat", "workflow", "Weekly")
    # Kept again under the same name: replaced.
    work_folder.keep("p2", {"clean.csv": b"new"}, made_by="chat", made_in="s2")
    assert work_folder.take(["p2"], ["clean.csv"], used_by="chat", used_in="s3") == work_folder.Taken({"clean.csv": b"new"}, from_private=True)
    assert work_folder.remove("p2", "clean.csv") is True
    assert work_folder.remove("p2", "clean.csv") is False
    assert work_folder.list_files("p2") == []


def test_a_job_takes_only_from_the_folders_open_to_it() -> None:
    work_folder.keep("p1", {"secret.csv": b"x"}, made_by="chat", made_in="s")
    # Someone else's folder is not open, and names stay plain.
    assert "no file named" in str(work_folder.take(["p2", "company"], ["company/../p1/secret.csv"], used_by="", used_in=""))
    assert "no file named" in str(work_folder.take(["p2", "company"], ["secret.csv"], used_by="", used_in=""))
    assert "no work folder" in str(work_folder.take([], ["secret.csv"], used_by="", used_in=""))
    work_folder.keep("p2", {"data.csv": b"mine"}, made_by="", made_in="")
    work_folder.keep("company", {"data.csv": b"team"}, made_by="", made_in="")
    assert "both named" in str(work_folder.take(["p2", "company"], ["data.csv", "company/data.csv"], used_by="", used_in=""))
    assert "isn't open" in str(work_folder.take(["p2"], ["company/x"], used_by="", used_in=""))
    # Too big for a job: refused before anything is read or marked used.
    assert "more than a job can take" in str(work_folder.take(["p2"], ["data.csv"], used_by="x", used_in="", max_bytes=1))
    assert all(e.used_by != "x" for e in work_folder.list_files("p2"))
    assert work_folder.path_of("p2", "../p1/secret.csv") is None
    assert "plain file name" in str(work_folder.keep("p2", {"../x": b""}, made_by="", made_in=""))
    assert work_folder.keep("p2", {"index.json": b"{}"}, made_by="", made_in="") == ["index.json"]
    with pytest.raises(ValueError):
        work_folder.list_files("../p1")


def test_a_nearly_full_disk_keeps_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.disk_usage", lambda _p: SimpleNamespace(free=work_folder.DISK_RESERVE_BYTES))
    assert "too full" in str(work_folder.keep("p2", {"a.txt": b"x"}, made_by="", made_in=""))
    assert work_folder.list_files("p2") == []


def _in_session(session: Any) -> Any:
    return current_session.set(session)


def test_whose_folder_a_job_uses(people: dict[int, Any]) -> None:
    # A teammate's own chat: their folder, and the company's to read.
    token = _in_session(SimpleNamespace(caller_person_id=2, unattended=False, session_id="s1", title="Chat"))
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(levels, "asking", lambda s: levels._on_people(s.caller_person_id))
            here = work_folder.here()
        assert (here.own, here.readable, here.by) == ("p2", ("p2", "company"), "chat")
        # A workflow step: the folder of the person the run is for. Started
        # in p2's chat, the owner's workflow works in p2's folder.
        with chat_tools.in_workflow("Weekly report", 1):
            here = work_folder.here()
        assert (here.own, here.readable, here.by, here.where) == ("p2", ("p2", "company"), "workflow", "Weekly report")
        from openexecutive.orchestrator import artifact_records

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(levels, "turn_for", lambda s: levels._on_people(s.caller_person_id))
            # A teammate starts the owner's workflow: the teammate's folder,
            # never the owner's private one.
            mp.setattr(artifact_records, "turn_owner", lambda: 2)
            with chat_tools.in_workflow("Weekly report", 1):
                assert work_folder.here().readable == ("p2", "company")
            # Nobody started it by hand (its schedule): its maker's; one saved
            # before makers were recorded, the owner's.
            mp.setattr(artifact_records, "turn_owner", lambda: None)
            with chat_tools.in_workflow("Weekly report", 2):
                assert work_folder.here().own == "p2"
            mp.setattr("openexecutive.people.store.find_principal_person", lambda: people[1])
            with chat_tools.in_workflow("Old report", None):
                assert work_folder.here().own == "p1"
            # Started by one of the Executive's passes: no folder.
            mp.setattr(artifact_records, "turn_owner", lambda: 1)
            mp.setattr(chat_tools, "started_by_a_pass", lambda: True)
            with chat_tools.in_workflow("Weekly report", 1):
                assert work_folder.here().readable == ()
    finally:
        current_session.reset(token)
    # Background work for a teammate: theirs; nobody's: the company's.
    token = _in_session(SimpleNamespace(caller_person_id=2, unattended=True, title="Brief"))
    try:
        assert work_folder.here().own == "p2"
    finally:
        current_session.reset(token)
    # The scheduler's runs name the person in other fields.
    # A run for a contact is the folder of who set it up; a contact's alone, none.
    for shape, own in (({"run_for_person_id": 9, "set_by_person_id": 2}, "p2"), ({"run_for_person_id": 9}, None)):
        token = _in_session(SimpleNamespace(unattended=True, title="For a client", **shape))
        try:
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(levels, "turn_for", lambda s: levels._on_people(s.caller_person_id))
                assert work_folder.here().own == own
        finally:
            current_session.reset(token)
    for shape in ({"run_for_person_id": 2}, {"set_by_person_id": 2}):
        token = _in_session(SimpleNamespace(unattended=True, title="Monday chart", **shape))
        try:
            assert work_folder.here().own == "p2"
        finally:
            current_session.reset(token)
    # The Executive's own passes: the owner's, never the company's.
    token = _in_session(SimpleNamespace(caller_person_id=None, unattended=True, title="Look back"))
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("openexecutive.people.store.find_principal_person", lambda: people[1])
            assert (work_folder.here().own, work_folder.here().readable) == ("p1", ("p1", "company"))
    finally:
        current_session.reset(token)
    # A contact on the turn: no folder.
    token = _in_session(SimpleNamespace(caller_person_id=9, unattended=False, session_id="s2", title=""))
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(levels, "asking", lambda s: levels._on_people(s.caller_person_id))
            assert work_folder.here().own is None
    finally:
        current_session.reset(token)


def _fake_runner(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []

    async def fake(code: str, files: dict[str, bytes], *, timeout_s: float, **_: Any) -> dict[str, Any]:
        jobs.append({"files": files, "timeout_s": timeout_s})
        return {"result": "ok", "files": {"clean.csv": base64.b64encode(b"tidy").decode(),
                                          "chart.png": base64.b64encode(b"png").decode()}}

    monkeypatch.setattr(python_job, "run_job", fake)
    return jobs


def _run(tool_input: dict[str, Any]) -> dict[str, Any]:
    return json.loads(asyncio.run(python_job.handle_run_python_job(tool_input)))


def test_a_workflow_job_keeps_files_that_a_later_job_takes(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs = _fake_runner(monkeypatch)
    with chat_tools.in_workflow("Weekly report", 2):
        out = _run({"code": "1", "keep_in_work_folder": ["clean.csv"]})
    assert out["kept_in_work_folder"] == ["clean.csv"]
    assert "work folder" in out["work_folder_note"]
    [entry] = work_folder.list_files("p2")
    assert (entry.made_by, entry.made_in) == ("workflow", "Weekly report")
    # The job's own result files are the workflow maker's.
    job_id = out["files"][0]["link"].split("/")[-2]
    assert python_job.job_owner(job_id) == "p2"
    with chat_tools.in_workflow("Monday follow-up", 2):
        _run({"code": "2", "work_files": ["clean.csv"]})
    assert jobs[-1]["files"] == {"clean.csv": b"tidy"}
    # A name the job never wrote keeps nothing.
    with chat_tools.in_workflow("Weekly report", 2):
        out = _run({"code": "1", "keep_in_work_folder": ["missing.csv"]})
    assert "no result file" in out["work_folder_error"]


def test_a_file_made_from_mail_brings_that_into_the_job_that_takes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.orchestrator import file_refs, outside_content

    jobs = _fake_runner(monkeypatch)
    # Made on a turn that read the owner's mail and an outsider's email.
    monkeypatch.setattr(python_job, "_used_mail", lambda: True)
    monkeypatch.setattr(python_job, "_read_anything_outside", lambda *_: True)
    with chat_tools.in_workflow("Inbox digest", 2):
        _run({"code": "1", "keep_in_work_folder": ["clean.csv", "chart.png"]})
    entries = {e.name: e for e in work_folder.list_files("p2")}
    assert all(e.from_mail and e.from_outside for e in entries.values())
    # Taken on a clean turn: the turn counts as having read mail, and the
    # file's text goes to the check like any outside read.
    monkeypatch.setattr(python_job, "_used_mail", lambda: False)
    monkeypatch.setattr(python_job, "_read_anything_outside", lambda *_: False)
    seen: list[Any] = []
    monkeypatch.setattr(file_refs, "note_mail_file_used", lambda: seen.append("mail"))
    monkeypatch.setattr(outside_content, "mark_pending", lambda source, text: seen.append((source, text)))
    monkeypatch.setattr(outside_content, "mark", lambda source: seen.append(source))
    with chat_tools.in_workflow("Monday follow-up", 2):
        _run({"code": "2", "work_files": ["clean.csv"]})
    assert jobs[-1]["files"] == {"clean.csv": b"tidy"}
    assert seen == ["mail", (outside_content.QUOTED, "tidy")]
    # Not text: nothing can check it, so it marks the turn as unchecked.
    seen.clear()
    monkeypatch.setattr(work_folder.Path, "read_bytes", lambda self: b"\xff\xfe")
    with chat_tools.in_workflow("Monday follow-up", 2):
        _run({"code": "2", "work_files": ["chart.png"]})
    assert seen == ["mail", outside_content.ATTACHMENT]
    # A file kept on a clean turn carries nothing.
    with chat_tools.in_workflow("Weekly report", 2):
        _run({"code": "1", "keep_in_work_folder": ["clean.csv"]})
    seen.clear()
    with chat_tools.in_workflow("Monday follow-up", 2):
        _run({"code": "2", "work_files": ["clean.csv"]})
    assert seen == []


def test_a_workflow_step_carries_mail_marks_without_a_turn_to_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    """A workflow step has no turn state to mark: the job carries the marks
    of the work files it took into what it keeps."""
    _fake_runner(monkeypatch)
    work_folder.keep("p2", {"inbox.csv": b"a"}, made_by="chat", made_in="s", from_mail=True, from_outside=True)
    with chat_tools.in_workflow("Monday summary", 2):
        out = _run({"code": "1", "work_files": ["inbox.csv"], "keep_in_work_folder": ["company/clean.csv"]})
    assert "their own work folder" in out["work_folder_note"]
    assert work_folder.list_files("company") == []
    kept = next(e for e in work_folder.list_files("p2") if e.name == "clean.csv")
    assert kept.from_mail and kept.from_outside


def test_a_failed_keep_leaves_the_jobs_result_and_no_stray_file(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_runner(monkeypatch)

    def full(*_a: Any, **_k: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("shutil.copyfile", full)
    with chat_tools.in_workflow("Weekly report", 2):
        out = _run({"code": "1", "keep_in_work_folder": ["clean.csv"]})
    assert out["result"] == "ok" and "couldn't keep" in out["work_folder_error"]
    assert not [p for p in (work_folder.root() / "p2").iterdir() if p.name.startswith(".keep-")]


def test_reply_card_work_is_not_offered_jobs() -> None:
    from openexecutive.orchestrator import content_trust

    session = SimpleNamespace(unattended=True, reply_card_work="c1", caller_person_id=1)
    assert "run_python_job" in content_trust.principal_only_withheld(session)
    session.reply_card_work = None
    assert "run_python_job" not in content_trust.principal_only_withheld(session)


def test_a_file_made_from_your_own_work_files_stays_yours(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_runner(monkeypatch)
    work_folder.keep("p2", {"comp_plan.xlsx": b"x"}, made_by="chat", made_in="s")
    with chat_tools.in_workflow("Share plan", 2):
        out = _run({"code": "1", "work_files": ["comp_plan.xlsx"], "keep_in_work_folder": ["company/clean.csv"]})
    assert "their own work folder" in out["work_folder_note"]
    assert work_folder.list_files("company") == []


def test_an_upload_never_replaces_a_teammates_company_file(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[Any] = []
    monkeypatch.setattr("openexecutive.audit.log_event", lambda *a, **k: logged.append(k["details"]))
    work_folder.keep("company", {"forecast.xlsx": b"A"}, made_by="chat", made_in="s", made_for="p1")
    client = _client(monkeypatch, {"owner": "p2"})
    kept = client.post("/work-folder/company", files={"files": ("forecast.xlsx", b"B")}).json()["kept"]
    assert kept == ["forecast (2).xlsx"]
    assert work_folder.take(["company"], ["company/forecast.xlsx"], used_by="", used_in="").files == {"forecast.xlsx": b"A"}
    assert logged == [{"scope": "company", "names": kept, "by": "p2"}]
    # Your own you can replace.
    assert client.post("/work-folder/company", files={"files": ("forecast (2).xlsx", b"C")}).json()["kept"] == ["forecast (2).xlsx"]


def test_a_jobs_company_keep_never_replaces_a_teammates_file(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_runner(monkeypatch)
    work_folder.keep("company", {"clean.csv": b"theirs"}, made_by="you", made_in="added by hand", made_for="p1")
    with chat_tools.in_workflow("Sales check-in", 2):
        out = _run({"code": "1", "keep_in_work_folder": ["company/clean.csv"]})
    assert out["kept_in_work_folder"] == ["company/clean (2).csv"]
    assert work_folder.take(["company"], ["company/clean.csv"], used_by="", used_in="").files == {"clean.csv": b"theirs"}


def test_a_renamed_company_file_stays_a_plain_name() -> None:
    long = "a." + "x" * 119
    work_folder.keep("company", {long: b"1"}, made_by="", made_in="", made_for="p1")
    [kept] = work_folder.keep("company", {long: b"2"}, made_by="", made_in="", made_for="p2")
    assert kept != long and work_folder._SAFE_NAME.match(kept) and work_folder.path_of("company", kept)


def test_unwatched_jobs_get_the_long_limit_on_a_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs = _fake_runner(monkeypatch)
    monkeypatch.setenv("PYTHON_JOB_RUNNER_URL", "https://runner.internal")
    monkeypatch.setenv("PYTHON_JOB_RUNNER_KEY", "k")
    monkeypatch.setenv("PYTHON_JOB_TIMEOUT_S", "120")
    monkeypatch.setenv("PYTHON_JOB_BACKGROUND_TIMEOUT_S", "900")
    with chat_tools.in_workflow("Weekly report", 2):
        _run({"code": "1"})
    assert jobs[-1]["timeout_s"] == 900
    token = _in_session(SimpleNamespace(unattended=False, from_web_chat=False, caller_person_id=None))
    try:
        _run({"code": "1"})
    finally:
        current_session.reset(token)
    assert jobs[-1]["timeout_s"] == 120


def _client(monkeypatch: pytest.MonkeyPatch, caller: dict[str, str | None]) -> TestClient:
    monkeypatch.setattr(work_folder, "caller_owner", lambda _r: caller["owner"])
    app = FastAPI()
    app.include_router(route.router)
    app.include_router(jobs_route.router)
    return TestClient(app)


def test_the_routes_show_your_folder_to_you_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    work_folder.keep("p2", {"mine.csv": b"m"}, made_by="chat", made_in="s")
    work_folder.keep("company", {"team.md": b"t"}, made_by="background work", made_in="Sales")
    caller: dict[str, str | None] = {"owner": "p2"}
    client = _client(monkeypatch, caller)
    listed = client.get("/work-folder").json()
    assert [r["name"] for r in listed["yours"]] == ["mine.csv"]
    assert [r["name"] for r in listed["company"]] == ["team.md"]
    resp = client.get("/work-folder/yours/mine.csv")
    assert resp.status_code == 200 and resp.content == b"m"
    assert resp.headers["content-security-policy"] == "sandbox"
    assert client.get("/work-folder/company/team.md").content == b"t"
    # Someone else on the team sees the company's files, never another's.
    caller["owner"] = "p1"
    assert client.get("/work-folder").json()["yours"] == []
    assert client.get("/work-folder/yours/mine.csv").status_code == 404
    assert client.get("/work-folder/company/team.md").status_code == 200
    # Someone not on the team has no folder at all.
    caller["owner"] = None
    assert client.get("/work-folder").json() == {"yours": [], "company": []}
    assert client.get("/work-folder/company/team.md").status_code == 404
    assert client.post("/work-folder/yours", files={"files": ("a.txt", b"x")}).status_code == 404


def test_long_upload_names_that_shorten_alike_are_both_kept() -> None:
    long = "A" * 115 + ".pdf"
    named = route._plain_names({long: b"1", "A" * 115 + " (2).pdf": b"2"})
    assert len(named) == 2 and all(work_folder._SAFE_NAME.match(n) for n in named)


def test_adding_and_removing_your_own_files(monkeypatch: pytest.MonkeyPatch) -> None:
    caller: dict[str, str | None] = {"owner": "p2"}
    client = _client(monkeypatch, caller)
    resp = client.post("/work-folder/yours", files=[("files", ("../price list.csv", b"1")), ("files", ("b.txt", b"2")),
                                                    ("files", ("(draft) plan.xlsx", b"3"))])
    assert resp.status_code == 200 and resp.json()["kept"] == ["b.txt", "draft) plan.xlsx", "price list.csv"]
    assert work_folder.list_files("p2")[0].made_in == "added by hand"
    assert client.delete("/work-folder/yours/b.txt").json() == {"removed": True}
    assert client.delete("/work-folder/yours/b.txt").status_code == 404
    assert client.delete("/work-folder/elsewhere/price list.csv").status_code == 404


def test_job_files_download_for_the_person_they_ran_for(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_runner(monkeypatch)
    with chat_tools.in_workflow("Weekly report", 2):
        out = _run({"code": "1"})
    link = out["files"][0]["link"].split("/python-jobs/")[1]
    caller: dict[str, str | None] = {"owner": "p2"}
    client = _client(monkeypatch, caller)
    assert client.get(f"/python-jobs/{link}").status_code == 200
    caller["owner"] = "p1"
    assert client.get(f"/python-jobs/{link}").status_code == 404


def test_someone_who_starts_anothers_workflow_gets_its_job_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """A workflow made by p2 and started by p1 is p1's run: its files are
    p1's, and the maker's private folder stays shut to it."""
    from openexecutive.orchestrator import artifact_records

    _fake_runner(monkeypatch)
    work_folder.keep("p2", {"private.csv": b"x"}, made_by="chat", made_in="s")
    monkeypatch.setattr(artifact_records, "current_viewer", lambda: artifact_records.Viewer(person_id=1))
    monkeypatch.setattr(artifact_records, "turn_owner", lambda: 1)
    monkeypatch.setattr(levels, "turn_for", lambda s: levels._on_people(s.caller_person_id))
    with chat_tools.in_workflow("Weekly report", 2):
        assert "no file named" in _run({"code": "1", "work_files": ["private.csv"]})["error"]
    with chat_tools.in_workflow("Weekly report", 2):
        out = _run({"code": "1"})
    link = out["files"][0]["link"].split("/python-jobs/")[1]
    caller: dict[str, str | None] = {"owner": "p1"}
    client = _client(monkeypatch, caller)
    assert client.get(f"/python-jobs/{link}").status_code == 200
    caller["owner"] = "p2"
    assert client.get(f"/python-jobs/{link}").status_code == 404


def test_the_executives_own_passes_are_not_offered_jobs() -> None:
    from openexecutive.orchestrator.schedule_tools import unattended_toolkit

    tools, _ = unattended_toolkit([{"name": "run_python_job"}, {"name": "create_alert"}], {}, "team")
    assert [t["name"] for t in tools] == ["create_alert"]


def test_a_job_and_a_person_can_keep_files_for_the_whole_company(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_runner(monkeypatch)
    with chat_tools.in_workflow("Sales check-in", 2):
        out = _run({"code": "1", "keep_in_work_folder": ["clean.csv", "company/chart.png"]})
    assert out["kept_in_work_folder"] == ["clean.csv", "company/chart.png"]
    assert [e.name for e in work_folder.list_files("company")] == ["chart.png"]
    caller: dict[str, str | None] = {"owner": "p1"}
    client = _client(monkeypatch, caller)
    assert client.post("/work-folder/company", files={"files": ("plan.md", b"x")}).json()["kept"] == ["plan.md"]
    assert {r["name"] for r in client.get("/work-folder").json()["company"]} == {"chart.png", "plan.md"}
    # Someone else's work shows without where it happened, and "you" only to them.
    caller["owner"] = "p2"
    rows = {r["name"]: r for r in client.get("/work-folder").json()["company"]}
    assert rows["chart.png"]["made_in"] == "Sales check-in"
    assert rows["plan.md"]["made_by"] == "teammate"
    assert "from_mail" not in rows["plan.md"] and "made_for" not in rows["plan.md"]
    caller["owner"] = "p1"
    rows = {r["name"]: r for r in client.get("/work-folder").json()["company"]}
    assert (rows["plan.md"]["made_by"], rows["chart.png"]["made_in"]) == ("you", "")
    # Added by hand: checked like a chat attachment when a job takes it.
    assert next(e for e in work_folder.list_files("company") if e.name == "plan.md").from_outside


def test_a_file_made_from_mail_stays_out_of_the_company_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_runner(monkeypatch)
    monkeypatch.setattr(python_job, "_used_mail", lambda: True)
    with chat_tools.in_workflow("Board digest", 2):
        out = _run({"code": "1", "keep_in_work_folder": ["company/clean.csv"]})
    assert out["kept_in_work_folder"] == ["clean.csv"]
    assert "their own work folder" in out["work_folder_note"]
    assert work_folder.list_files("company") == []
    assert [e.name for e in work_folder.list_files("p2")] == ["clean.csv"]
