"""GET /python-jobs/running: the long jobs still running in a chat, for a
caller who may write in it; anyone else's chat lists none, never an error."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openexecutive.api.routes import chat as chat_route
from openexecutive.api.routes import python_jobs
from openexecutive.memory import episodic, session_store
from openexecutive.people import registry as people_registry
from openexecutive.people import store as people_store
from openexecutive.workflows import python_job_later

SARAS = "11111111-2222-3333-4444-555555555555"
PATS = "66666666-7777-8888-9999-000000000000"
PAT = {"x-caller-email": "pat@northwind.test"}
SARA = {"x-caller-email": "sara@northwind.test"}


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    # Modules that bind DB_PATH as a default read ./episodic_memory.db.
    monkeypatch.chdir(tmp_path)
    db = Path("./episodic_memory.db").resolve()
    for module in (episodic, session_store, people_store):
        monkeypatch.setattr(module, "DB_PATH", db)
    monkeypatch.setattr("openexecutive.audit.log_event", lambda *a, **k: None)
    for var in ("BACKEND_SHARED_SECRET", "OE_LOCAL_LOGIN", "OE_PUBLIC_DEPLOYMENT"):
        monkeypatch.delenv(var, raising=False)
    episodic.initialize_db(db)
    people_store.initialize_db(db)
    people_registry.invalidate()
    chat_route._sessions.clear()
    pat = people_store.upsert_person(full_name="Pat Principal", is_principal=True, email="pat@northwind.test")
    sara = people_store.upsert_person(full_name="Sara Kim", email="sara@northwind.test")
    for session_id, owner in ((SARAS, sara), (PATS, pat)):
        session_store.create_session(
            session_id, "Chat", "2026-12-02T00:00:00+00:00", caller_person_id=owner, db_path=db,
        )
        python_job_later._record(
            python_job_later._Job(session_id[:8], session_id, owner, "promo video", 0.0),
        )
    app = FastAPI()
    app.include_router(python_jobs.router)
    with TestClient(app) as test_client:
        yield test_client
    people_registry.invalidate()


def test_the_callers_own_chat_lists_its_job(client: TestClient) -> None:
    for headers, session_id in ((SARA, SARAS), (PAT, PATS)):
        resp = client.get("/python-jobs/running", params={"session_id": session_id}, headers=headers)
        assert resp.status_code == 200
        assert [job["label"] for job in resp.json()["jobs"]] == ["promo video"]


def test_anyone_elses_chat_lists_none(client: TestClient) -> None:
    for headers, session_id in (
        (SARA, PATS), (PAT, SARAS), ({"x-caller-email": "nobody@x.test"}, SARAS), (SARA, "not-a-chat"),
    ):
        resp = client.get("/python-jobs/running", params={"session_id": session_id}, headers=headers)
        assert resp.status_code == 200
        assert resp.json() == {"jobs": []}
