"""Company documents say who added them, and a replaced or removed one is
kept as an earlier copy anyone can read and put back
(``knowledge.doc_record``, ``api/routes/documents.py``)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openexecutive.api.routes import documents
from openexecutive.knowledge import doc_record
from openexecutive.knowledge.doc_record import Who

from ._fake_store import FakeStore

PEOPLE = {1: "Dana Reyes", 2: "Sam Ortiz"}


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("VECTOR_STORE_PATH", str(tmp_path / "chroma"))
    monkeypatch.setenv("COMPANY_PROFILE_PATH", str(tmp_path / "company" / "profile.yaml"))
    monkeypatch.setattr("openexecutive.alerts.pipeline.schedule_evaluation", lambda *a, **k: None)
    caller: dict[str, int | None] = {"id": 1}
    monkeypatch.setattr(
        "openexecutive.api.routes.chat._resolve_caller_person_id", lambda request: caller["id"]
    )
    monkeypatch.setattr(
        doc_record,
        "who_for_person",
        lambda pid: Who(person_id=pid, name=PEOPLE.get(pid) if pid is not None else None),
    )
    events: list[tuple[str, str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "openexecutive.audit.log_event",
        lambda event_type, summary, **k: events.append((event_type, summary, k.get("details") or {})),
    )
    app = FastAPI()
    app.include_router(documents.router)
    app.state.store = FakeStore()
    return {
        "client": TestClient(app),
        "caller": caller,
        "events": events,
        "docs": tmp_path / "company" / "docs",
        "store": app.state.store,
    }


def _upload(client: TestClient, body: bytes, name: str = "plan.md", domain: str = "finance") -> Any:
    files = {"file": (name, io.BytesIO(body), "text/markdown")}
    return client.post("/documents", files=files, data={"domain": domain})


def _listed(client: TestClient) -> dict[str, Any]:
    return {d["filename"]: d for d in client.get("/documents").json()["documents"]}


def test_the_list_says_who_added_each_document(env: dict[str, Any]) -> None:
    client = env["client"]
    assert _upload(client, b"# Plan\nGrow 30%.").status_code == 200
    env["caller"]["id"] = 2
    assert _upload(client, b"# Notes", name="notes.md").status_code == 200

    listed = _listed(client)
    assert listed["plan.md"]["added_by"] == "Dana Reyes"
    assert listed["notes.md"]["added_by"] == "Sam Ortiz"
    assert [e[2]["how"] for e in env["events"]] == ["added", "added"]
    assert all(e[0] == "company_document_changed" for e in env["events"])


def test_the_record_and_copies_are_not_listed_as_documents(env: dict[str, Any]) -> None:
    client = env["client"]
    _upload(client, b"v1")
    _upload(client, b"v2")

    assert set(_listed(client)) == {"plan.md"}
    assert (env["docs"] / doc_record.RECORD_NAME).is_file()
    assert (env["docs"] / doc_record.EARLIER_DIR).is_dir()


def test_a_new_version_keeps_the_one_it_replaced(env: dict[str, Any]) -> None:
    client = env["client"]
    _upload(client, b"# Plan\nGrow revenue 30%.")
    env["caller"]["id"] = 2
    _upload(client, b"# Plan\nCut every budget.")

    assert (env["docs"] / "plan.md").read_bytes() == b"# Plan\nCut every budget."
    assert _listed(client)["plan.md"]["added_by"] == "Sam Ortiz"
    earlier = client.get("/documents/earlier").json()["earlier"]
    assert len(earlier) == 1
    e = earlier[0]
    assert e["filename"] == "plan.md"
    assert e["how"] == "replaced"
    assert e["by"] == "Sam Ortiz"
    assert e["added_by"] == "Dana Reyes"
    assert "Grow revenue 30%." in client.get(f"/documents/earlier/{e['id']}").json()["content"]
    assert env["events"][-1][1] == "Sam Ortiz uploaded a new version of plan.md"


def test_a_removed_document_is_kept_and_can_be_put_back(env: dict[str, Any]) -> None:
    client = env["client"]
    _upload(client, b"# Plan\nGrow revenue 30%.", domain="finance")
    env["caller"]["id"] = 2

    resp = client.delete("/documents/plan.md")
    assert resp.status_code == 200
    earlier_id = resp.json()["earlier_id"]
    assert "plan.md" not in _listed(client)
    assert "plan.md" not in env["store"].filenames()
    assert env["events"][-1][1] == "Sam Ortiz removed plan.md"

    put = client.post(f"/documents/earlier/{earlier_id}/put-back")
    assert put.status_code == 200, put.text
    assert put.json()["domain"] == "finance"
    assert (env["docs"] / "plan.md").read_bytes() == b"# Plan\nGrow revenue 30%."
    assert "plan.md" in env["store"].filenames()
    # Still Dana's document; the copy it came from is used up.
    assert _listed(client)["plan.md"]["added_by"] == "Dana Reyes"
    assert client.get("/documents/earlier").json()["earlier"] == []
    assert env["events"][-1][2]["how"] == "put_back"
    # The row names the copy put back, so it links to the removal's row.
    assert env["events"][-1][2]["earlier_id"] == earlier_id
    assert env["events"][-2][2]["set_aside_id"] == earlier_id


def test_putting_back_over_a_newer_version_keeps_that_one_too(env: dict[str, Any]) -> None:
    client = env["client"]
    _upload(client, b"v1")
    _upload(client, b"v2")
    first = client.get("/documents/earlier").json()["earlier"][0]

    assert client.post(f"/documents/earlier/{first['id']}/put-back").status_code == 200

    assert (env["docs"] / "plan.md").read_bytes() == b"v1"
    left = client.get("/documents/earlier").json()["earlier"]
    assert len(left) == 1
    assert client.get(f"/documents/earlier/{left[0]['id']}").json()["content"].strip() == "v2"


def test_an_unknown_earlier_copy_is_a_404(env: dict[str, Any]) -> None:
    client = env["client"]
    assert client.get("/documents/earlier/nope").status_code == 404
    assert client.post("/documents/earlier/nope/put-back").status_code == 404


def test_only_the_newest_copies_of_a_name_are_kept(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doc_record, "KEEP_PER_DOCUMENT", 2)
    client = env["client"]
    for n in range(4):
        _upload(client, f"v{n}".encode())
    _upload(client, b"other", name="other.md")

    assert _texts(client) == ["v2", "v1"]
    assert len(list((env["docs"] / doc_record.EARLIER_DIR).iterdir())) == 2


def test_a_copy_that_cannot_be_kept_leaves_the_document_alone(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = env["client"]
    _upload(client, b"v1")

    def broken(*a: Any, **k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(doc_record, "keep_earlier", broken)
    assert _upload(client, b"v2").status_code == 500
    assert (env["docs"] / "plan.md").read_bytes() == b"v1"


def test_a_removal_goes_ahead_when_no_copy_can_be_kept(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = env["client"]
    _upload(client, b"v1")

    def broken(*a: Any, **k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(doc_record, "keep_earlier", broken)
    resp = client.delete("/documents/plan.md")
    assert resp.status_code == 200
    assert resp.json()["earlier_id"] is None
    assert not (env["docs"] / "plan.md").exists()
    assert _texts(client) == []
    assert [e[2]["how"] for e in env["events"]][-1] == "removed"
    assert "plan.md" not in doc_record.added_by(env["docs"])


def test_a_copyless_delete_that_fails_indexes_the_document_again(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(env["client"].app, raise_server_exceptions=False)
    _upload(client, b"v1")
    real_unlink = Path.unlink

    def broken(*a: Any, **k: Any) -> None:
        raise OSError("disk full")

    def locked(self: Path, *a: Any, **k: Any) -> None:
        if self.name == "plan.md":
            raise PermissionError("read-only")
        real_unlink(self, *a, **k)

    monkeypatch.setattr(doc_record, "keep_earlier", broken)
    monkeypatch.setattr(Path, "unlink", locked)
    assert client.delete("/documents/plan.md").status_code == 500

    assert (env["docs"] / "plan.md").read_bytes() == b"v1"
    assert "plan.md" in env["store"].filenames()
    assert {m["domain"] for m in env["store"].added if m["filename"] == "plan.md"} == {"finance"}


def test_an_unreadable_new_version_leaves_the_old_one_and_its_record(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from openexecutive.knowledge import loader
    from openexecutive.knowledge.isolated import IsolatedError

    client = env["client"]
    _upload(client, b"v1")

    async def unreadable(*a: Any, **k: Any) -> int:
        raise IsolatedError("ValueError")

    monkeypatch.setattr(loader, "ingest_file", unreadable)
    env["caller"]["id"] = 2
    assert _upload(client, b"v2").status_code == 422

    assert (env["docs"] / "plan.md").read_bytes() == b"v1"
    assert _listed(client)["plan.md"]["added_by"] == "Dana Reyes"
    assert client.get("/documents/earlier").json()["earlier"] == []


def test_a_record_pointing_outside_the_folder_is_ignored(tmp_path: Path) -> None:
    entry = {"id": "../../x", "filename": "plan.md"}
    assert doc_record.earlier_path(tmp_path, entry) is None


def _texts(client: TestClient) -> list[str]:
    earlier = client.get("/documents/earlier").json()["earlier"]
    return [client.get(f"/documents/earlier/{e['id']}").json()["content"].strip() for e in earlier]


def test_putting_back_the_oldest_copy_of_a_full_list_keeps_it(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Setting the current version aside used to prune the oldest copy,
    which could be the one being put back: it was lost and the call 500'd."""
    monkeypatch.setattr(doc_record, "KEEP_PER_DOCUMENT", 2)
    client = env["client"]
    for n in range(3):
        _upload(client, f"v{n}".encode())
    oldest = client.get("/documents/earlier").json()["earlier"][-1]
    assert client.get(f"/documents/earlier/{oldest['id']}").json()["content"].strip() == "v0"

    resp = client.post(f"/documents/earlier/{oldest['id']}/put-back")

    assert resp.status_code == 200, resp.text
    assert (env["docs"] / "plan.md").read_bytes() == b"v0"
    assert _texts(client) == ["v2", "v1"]


def test_an_unreadable_version_of_a_full_list_loses_no_copy(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from openexecutive.knowledge import loader
    from openexecutive.knowledge.isolated import IsolatedError

    monkeypatch.setattr(doc_record, "KEEP_PER_DOCUMENT", 2)
    client = env["client"]
    for n in range(3):
        _upload(client, f"v{n}".encode())

    async def unreadable(*a: Any, **k: Any) -> int:
        raise IsolatedError("ValueError")

    monkeypatch.setattr(loader, "ingest_file", unreadable)
    assert _upload(client, b"v3").status_code == 422
    assert _texts(client) == ["v1", "v0"]


async def test_changes_to_one_name_run_one_at_a_time(env: dict[str, Any]) -> None:
    """Two put-backs at once each set the same current version aside, and
    the second then wrote over the first one's, losing it."""
    import httpx

    client = env["client"]
    for n in (1, 2, 3):
        _upload(client, f"v{n}".encode())
    ids = [e["id"] for e in client.get("/documents/earlier").json()["earlier"]]

    import asyncio

    transport = httpx.ASGITransport(app=client.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        results = await asyncio.gather(
            *(ac.post(f"/documents/earlier/{i}/put-back") for i in ids)
        )

    assert all(r.status_code == 200 for r in results)
    current = (env["docs"] / "plan.md").read_text()
    assert sorted([current, *_texts(client)]) == ["v1", "v2", "v3"]


def test_copies_older_than_the_keep_window_go(env: dict[str, Any]) -> None:
    from datetime import UTC, datetime, timedelta

    client = env["client"]
    _upload(client, b"v1")
    _upload(client, b"v2")
    assert len(client.get("/documents/earlier").json()["earlier"]) == 1

    later = datetime.now(UTC) + timedelta(days=doc_record.KEEP_DAYS + 1)
    doc_record.prune(env["docs"], now=later)

    assert client.get("/documents/earlier").json()["earlier"] == []
    assert list((env["docs"] / doc_record.EARLIER_DIR).iterdir()) == []


def test_an_earlier_copy_can_be_deleted_for_good(env: dict[str, Any]) -> None:
    client = env["client"]
    _upload(client, b"# Payroll")
    kept = client.delete("/documents/plan.md").json()["earlier_id"]

    assert client.delete(f"/documents/earlier/{kept}").status_code == 200

    assert client.get("/documents/earlier").json()["earlier"] == []
    assert list((env["docs"] / doc_record.EARLIER_DIR).iterdir()) == []
    assert env["events"][-1][2]["how"] == "discarded"
    assert client.delete(f"/documents/earlier/{kept}").status_code == 404


def test_a_record_naming_a_dotfile_is_ignored(tmp_path: Path) -> None:
    assert doc_record.earlier_path(tmp_path, {"id": "x", "filename": ".record.json"}) is None


async def test_pruning_leaves_a_name_mid_change_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another document's change finishing must not count copies of one
    still being changed: that change may yet be taken back."""
    monkeypatch.setattr(doc_record, "KEEP_PER_DOCUMENT", 1)
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "b.md").write_text("b0")
    doc_record.keep_earlier(docs, "b.md", "replaced", Who())
    (docs / "b.md").write_text("b1")
    async with doc_record.lock_for("b.md"):
        second = doc_record.keep_earlier(docs, "b.md", "replaced", Who())
        doc_record.prune(docs)
        assert len(doc_record.earlier_copies(docs)) == 2
        assert second is not None
        doc_record.undo_keep(docs, second)
    assert [e["how"] for e in doc_record.earlier_copies(docs)] == ["replaced"]
    doc_record.prune(docs)
    assert len(doc_record.earlier_copies(docs)) == 1


def test_a_document_from_before_the_record_is_put_back_under_its_domain(env: dict[str, Any]) -> None:
    """A document uploaded before who-added was kept has no record entry;
    its domain comes from its chunks, so putting it back doesn't retag it."""
    client = env["client"]
    _upload(client, b"# Forecast", domain="finance")
    (env["docs"] / doc_record.RECORD_NAME).unlink()

    _upload(client, b"# Forecast v2", domain="general")
    first = client.get("/documents/earlier").json()["earlier"][0]
    put = client.post(f"/documents/earlier/{first['id']}/put-back")

    assert put.status_code == 200, put.text
    assert put.json()["domain"] == "finance"
    assert all(m["domain"] == "finance" for m in env["store"].rows.values())


def test_a_removed_document_from_before_the_record_keeps_its_domain(env: dict[str, Any]) -> None:
    client = env["client"]
    _upload(client, b"# Forecast", domain="finance")
    (env["docs"] / doc_record.RECORD_NAME).unlink()

    kept = client.delete("/documents/plan.md").json()["earlier_id"]

    assert client.post(f"/documents/earlier/{kept}/put-back").json()["domain"] == "finance"


def test_an_unreadable_record_is_moved_aside_not_written_over(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / doc_record.RECORD_NAME).write_text('{"earlier": [ truncated')

    doc_record.record_added(docs, "plan.md", Who(name="Dana Reyes"))

    aside = [p for p in docs.iterdir() if p.name.startswith(f"{doc_record.RECORD_NAME}.unreadable-")]
    assert len(aside) == 1 and aside[0].read_text() == '{"earlier": [ truncated'
    assert doc_record.added_by(docs)["plan.md"]["name"] == "Dana Reyes"


def test_a_failed_index_after_setting_aside_takes_it_back(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from openexecutive.knowledge import loader

    client = TestClient(env["client"].app, raise_server_exceptions=False)
    _upload(client, b"v1")

    async def broken(*a: Any, **k: Any) -> int:
        raise RuntimeError("store down")

    monkeypatch.setattr(loader, "ingest_file", broken)
    env["caller"]["id"] = 2
    assert _upload(client, b"v2").status_code == 500

    assert (env["docs"] / "plan.md").read_bytes() == b"v1"
    assert _listed(client)["plan.md"]["added_by"] == "Dana Reyes"
    assert client.get("/documents/earlier").json()["earlier"] == []


def test_a_failed_delete_takes_the_set_aside_back(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(env["client"].app, raise_server_exceptions=False)
    _upload(client, b"v1")
    real_unlink = Path.unlink

    def locked(self: Path, *a: Any, **k: Any) -> None:
        if self.name == "plan.md":
            raise PermissionError("read-only")
        real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", locked)
    env["caller"]["id"] = 2
    assert client.delete("/documents/plan.md").status_code == 500

    assert (env["docs"] / "plan.md").read_bytes() == b"v1"
    assert _listed(client)["plan.md"]["added_by"] == "Dana Reyes"
    assert client.get("/documents/earlier").json()["earlier"] == []
    assert "plan.md" in env["store"].filenames()
    assert {m["domain"] for m in env["store"].added if m["filename"] == "plan.md"} == {"finance"}


def test_a_delete_whose_chunks_cant_be_dropped_changes_nothing(env: dict[str, Any]) -> None:
    """A removed document must never stay in retrieval: if its chunks can't
    be dropped, the delete fails and the document stays."""
    client = TestClient(env["client"].app, raise_server_exceptions=False)
    _upload(client, b"v1")

    def broken(*a: Any, **k: Any) -> None:
        raise RuntimeError("store down")

    env["store"].delete_documents = broken
    assert client.delete("/documents/plan.md").status_code == 500

    assert (env["docs"] / "plan.md").read_bytes() == b"v1"
    assert client.get("/documents/earlier").json()["earlier"] == []


def test_a_document_with_a_long_name_can_still_be_replaced_and_deleted(env: dict[str, Any]) -> None:
    """Copies are named by id on disk, so a name near the 255-byte limit
    still fits."""
    client = env["client"]
    name = "a" * 240 + ".md"
    assert _upload(client, b"v1", name=name).status_code == 200
    assert _upload(client, b"v2", name=name).status_code == 200
    assert client.delete(f"/documents/{name}").status_code == 200
    assert [e["filename"] for e in client.get("/documents/earlier").json()["earlier"]] == [name, name]


def test_a_put_back_that_went_through_succeeds_even_if_its_record_fails(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = env["client"]
    _upload(client, b"v1")
    kept = client.delete("/documents/plan.md").json()["earlier_id"]

    def broken(*a: Any, **k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(doc_record, "record_put_back", broken)
    assert client.post(f"/documents/earlier/{kept}/put-back").status_code == 200
    assert (env["docs"] / "plan.md").read_bytes() == b"v1"
    # Used up all the same, so a second Put back can't double it.
    assert client.get("/documents/earlier").json()["earlier"] == []


def test_a_put_back_still_records_who_when_dropping_the_copy_fails(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = env["client"]
    _upload(client, b"v1")
    kept = client.delete("/documents/plan.md").json()["earlier_id"]

    def broken(*a: Any, **k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(doc_record, "forget_earlier", broken)
    assert client.post(f"/documents/earlier/{kept}/put-back").status_code == 200
    assert doc_record.added_by(env["docs"]).get("plan.md") is not None


def test_a_copy_that_fails_partway_leaves_the_old_version_whole(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new version is copied beside the document and renamed over it,
    so a full disk mid-copy can't empty the document and its copy both."""
    import shutil

    client = TestClient(env["client"].app, raise_server_exceptions=False)
    _upload(client, b"the old version")
    real = shutil.copyfile

    def half(src: Any, dst: Any, *a: Any, **k: Any) -> Any:
        if Path(dst).parent == env["docs"]:
            Path(dst).write_bytes(b"")
            raise OSError(28, "No space left on device")
        return real(src, dst, *a, **k)

    monkeypatch.setattr(shutil, "copyfile", half)
    assert _upload(client, b"the new version").status_code == 500

    assert (env["docs"] / "plan.md").read_bytes() == b"the old version"
    assert not [p for p in env["docs"].iterdir() if p.name.startswith(".placing-")]


def test_a_parked_company_counts_only_its_documents(tmp_path: Path) -> None:
    from openexecutive.clients.slots import _replace_dir_copy

    src = tmp_path / "docs"
    (src / ".earlier").mkdir(parents=True)
    (src / "plan.md").write_text("plan")
    (src / "notes.md").write_text("notes")
    (src / ".record.json").write_text("{}")
    (src / ".earlier" / "abc.md").write_text("old plan")

    assert _replace_dir_copy(src, tmp_path / "slot" / "docs") == 2
    assert (tmp_path / "slot" / "docs" / ".earlier" / "abc.md").exists()


def test_a_copy_whose_record_cant_be_written_is_taken_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "plan.md").write_text("plan")

    def full(*_a: Any, **_kw: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(doc_record, "_write", full)
    with pytest.raises(OSError):
        doc_record.keep_earlier(tmp_path, "plan.md", "replaced", Who())
    assert list((tmp_path / doc_record.EARLIER_DIR).iterdir()) == []


def test_deleting_a_copy_a_put_back_used_up_is_not_found(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy is looked up again once the name's lock is held: a put-back
    that got there first leaves nothing to delete, and no Activity row."""
    client = env["client"]
    _upload(client, b"# Payroll")
    kept = client.delete("/documents/plan.md").json()["earlier_id"]
    real = documents._earlier_or_404
    calls = {"n": 0}

    def used_up_after_first(entry_id: str) -> Any:
        calls["n"] += 1
        found = real(entry_id)
        if calls["n"] == 2:
            doc_record.forget_earlier(env["docs"], entry_id)
            return real(entry_id)
        return found

    monkeypatch.setattr(documents, "_earlier_or_404", used_up_after_first)
    before = len(env["events"])

    assert client.delete(f"/documents/earlier/{kept}").status_code == 404
    assert len(env["events"]) == before


def test_a_replace_that_cant_be_placed_puts_the_index_back(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(env["client"].app, raise_server_exceptions=False)
    _upload(client, b"# Payroll v1", domain="finance")

    def full(*_a: Any, **_kw: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(documents, "_place", full)
    assert _upload(client, b"# Payroll v2", domain="marketing").status_code == 500

    assert (env["docs"] / "plan.md").read_bytes() == b"# Payroll v1"
    assert {m["domain"] for m in env["store"].added if m["filename"] == "plan.md"} == {"finance"}


def test_a_new_document_that_cant_be_placed_leaves_no_chunks(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(env["client"].app, raise_server_exceptions=False)

    def full(*_a: Any, **_kw: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(documents, "_place", full)
    assert _upload(client, b"# Payroll").status_code == 500
    assert "plan.md" not in env["store"].filenames()


async def test_a_name_lock_goes_once_no_change_holds_it() -> None:
    import gc

    async with doc_record.lock_for("gone.md"):
        assert doc_record._changing("gone.md")
    gc.collect()
    assert not any(name == "gone.md" for (_, name) in list(doc_record._NAME_LOCKS))


def test_a_failed_replace_of_a_document_with_no_text_leaves_no_new_chunks(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(env["client"].app, raise_server_exceptions=False)
    _upload(client, b"   ")  # nothing to read: no chunks
    assert "plan.md" not in env["store"].filenames()

    def full(*_a: Any, **_kw: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(documents, "_place", full)
    assert _upload(client, b"# Payroll v2").status_code == 500
    assert "plan.md" not in env["store"].filenames()


def test_replacing_a_document_with_one_with_no_text_leaves_no_old_chunks(env: dict[str, Any]) -> None:
    client = env["client"]
    _upload(client, b"# Payroll v1")
    assert "plan.md" in env["store"].filenames()

    _upload(client, b"   ")
    assert "plan.md" not in env["store"].filenames()


def test_viewing_a_copy_pruned_since_it_was_looked_up_is_not_found(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = env["client"]
    _upload(client, b"# Payroll")
    kept = client.delete("/documents/plan.md").json()["earlier_id"]
    real = documents._earlier_or_404

    def then_pruned(entry_id: str) -> Any:
        found = real(entry_id)
        for f in (env["docs"] / doc_record.EARLIER_DIR).iterdir():
            f.unlink()
        return found

    monkeypatch.setattr(documents, "_earlier_or_404", then_pruned)
    assert client.get(f"/documents/earlier/{kept}").status_code == 404


def test_a_record_that_cant_be_read_for_now_is_left_where_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc_record.record_added(tmp_path, "plan.md", Who(1, "Dana Reyes"), domain="finance")
    record = tmp_path / doc_record.RECORD_NAME
    real = Path.read_text

    def busy(self: Path, *a: Any, **k: Any) -> str:
        if self == record:
            raise PermissionError("busy")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", busy)
    with pytest.raises(OSError):
        doc_record.added_by(tmp_path)
    monkeypatch.setattr(Path, "read_text", real)

    assert doc_record.added_by(tmp_path)["plan.md"]["name"] == "Dana Reyes"
    assert [p.name for p in tmp_path.iterdir()] == [doc_record.RECORD_NAME]


async def test_a_step_cancelled_mid_thread_runs_to_its_end() -> None:
    """A cancelled request must not roll back a step whose thread still runs
    (and may yet finish): the step is waited for, and only its own error
    raises."""
    import asyncio
    import threading

    started, go = threading.Event(), threading.Event()
    done: list[str] = []

    def slow_place() -> str:
        started.set()
        go.wait(5)
        done.append("placed")
        return "placed"

    task = asyncio.create_task(documents._through(slow_place))
    await asyncio.to_thread(started.wait, 5)
    task.cancel()
    await asyncio.sleep(0.05)
    assert not task.done()
    go.set()
    assert await task == "placed"
    assert done == ["placed"]

    def broken() -> None:
        raise OSError("disk full")

    with pytest.raises(OSError):
        await documents._through(broken)


def test_a_replace_whose_indexing_fails_part_way_puts_the_index_back(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from openexecutive.knowledge import loader

    client = TestClient(env["client"].app, raise_server_exceptions=False)
    _upload(client, b"# Payroll v1", domain="finance")
    real = loader.ingest_file

    async def half(**kwargs: Any) -> int:
        await real(**kwargs)  # wrote the new chunks, then failed
        raise RuntimeError("store hiccup")

    monkeypatch.setattr(loader, "ingest_file", half)
    assert _upload(client, b"# Payroll v2", domain="marketing").status_code == 500
    monkeypatch.setattr(loader, "ingest_file", real)

    assert (env["docs"] / "plan.md").read_bytes() == b"# Payroll v1"
    assert {m["domain"] for m in env["store"].added if m["filename"] == "plan.md"} == {"finance"}


async def test_names_that_differ_only_by_case_share_a_lock() -> None:
    assert doc_record.lock_for("Plan.pdf") is doc_record.lock_for("plan.pdf")
    async with doc_record.lock_for("Plan.pdf"):
        assert doc_record._changing("plan.pdf")


def test_leftover_half_placed_files_are_removed_once_old(tmp_path: Path) -> None:
    import os
    import time

    (tmp_path / "plan.md").write_text("plan")
    old_place = tmp_path / ".placing-abc123.md"
    old_tmp = tmp_path / ".record.json.ab12.tmp"
    new_place = tmp_path / ".placing-def456.md"
    for p in (old_place, old_tmp, new_place):
        p.write_text("x")
    two_hours_ago = time.time() - 2 * 3600
    for p in (old_place, old_tmp):
        os.utime(p, (two_hours_ago, two_hours_ago))

    doc_record.prune_quietly(tmp_path)

    assert not old_place.exists()
    assert not old_tmp.exists()
    assert new_place.exists()  # a change may still be writing it
    assert (tmp_path / "plan.md").exists()


def test_a_failed_record_write_leaves_no_temp_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(self: Path, *a: Any, **k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError):
        doc_record.record_added(tmp_path, "plan.md", Who())
    assert list(tmp_path.glob(".record.json.*.tmp")) == []


async def test_a_rollback_runs_to_its_end_when_cancelled_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    started = asyncio.Event()
    release = asyncio.Event()
    undone: list[str] = []

    async def slow_index(*a: Any, **k: Any) -> None:
        started.set()
        await release.wait()

    monkeypatch.setattr(documents, "_index_as_was", slow_index)
    monkeypatch.setattr(doc_record, "undo_keep", lambda d, e: undone.append(e["id"]))

    task = asyncio.ensure_future(documents._roll_back(None, tmp_path, "plan.md", {"id": "k1"}))
    await started.wait()
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    await task  # the caller re-raises its own error once the rollback ends
    assert undone == ["k1"]


def test_earlier_copies_no_entry_points_at_are_removed_once_old(tmp_path: Path) -> None:
    import os
    import time

    (tmp_path / "plan.md").write_text("v1")
    listed = doc_record.keep_earlier(tmp_path, "plan.md", "removed", Who())
    assert listed is not None
    earlier = tmp_path / doc_record.EARLIER_DIR
    old_orphan = earlier / "deadbeef.md"
    new_orphan = earlier / "cafef00d.md"
    old_orphan.write_text("lost")
    new_orphan.write_text("lost")
    long_ago = time.time() - (doc_record.KEEP_DAYS + 1) * 86400
    os.utime(old_orphan, (long_ago, long_ago))
    listed_path = doc_record.earlier_path(tmp_path, listed)
    assert listed_path is not None
    os.utime(listed_path, (long_ago, long_ago))  # its age is the record's to judge

    doc_record.remove_leftovers(tmp_path)

    assert not old_orphan.exists()
    assert new_orphan.exists()
    assert listed_path.exists()


def test_removing_a_company_guide_stops_following_it_until_put_back(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import openexecutive.config as config
    from openexecutive.knowledge import retired_playbooks as rp
    from openexecutive.workflows import guides

    client = env["client"]
    docs: Path = env["docs"]
    company = docs.parent
    monkeypatch.setattr(
        config, "get_settings", lambda: type("S", (), {"company_profile_path": company / "profile.yaml"})()
    )
    monkeypatch.setattr(guides, "_in_review_or_rejected", lambda path: False)
    skill = company / "skills" / "general" / "weekly-review.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: weekly-review\ndescription: d\n---\n\n# Our weekly review\n")
    rp.move_company_playbooks(company)
    assert guides.load_guide("weekly-review") == "# Our weekly review"

    resp = client.delete("/documents/weekly-review.md")
    assert resp.status_code == 200, resp.text
    shipped = guides.load_guide("weekly-review")
    assert shipped and shipped != "# Our weekly review"
    # A new upload with that name is not followed.
    _upload(client, b"# Meeting notes", name="weekly-review.md")
    assert guides.load_guide("weekly-review") == shipped

    # Putting back the copy kept at removal follows it again.
    assert client.post(f"/documents/earlier/{resp.json()['earlier_id']}/put-back").status_code == 200
    assert guides.load_guide("weekly-review") == "# Our weekly review"
