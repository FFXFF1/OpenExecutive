"""Changing the agents, their voices and the company's initiatives is
administration: the principal (or anyone while no principal is on the roster
yet, for the agents). A teammate can read them but gets 403 on a change, and
nothing is written."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("ANTHROPIC_API_KEY", "sk-test-not-used")

from openexecutive.agents import overrides as ov_mod  # noqa: E402
from openexecutive.api.routes import agents as agents_route  # noqa: E402
from openexecutive.api.routes import episodic as episodic_route  # noqa: E402
from openexecutive.api.routes import personas as personas_route  # noqa: E402
from openexecutive.memory import episodic  # noqa: E402
from openexecutive.people import store as people_store  # noqa: E402
from openexecutive.personas import loader as persona_loader  # noqa: E402

PRINCIPAL = {"x-caller-email": "ceo@example.com"}
TEAMMATE = {"x-caller-email": "tia@example.com"}


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    path = tmp_path / "episodic.db"
    monkeypatch.setattr(episodic, "DB_PATH", path)
    monkeypatch.setattr(people_store, "DB_PATH", path)
    monkeypatch.setattr(persona_loader, "DB_PATH", path)
    monkeypatch.setattr(ov_mod, "DB_PATH", tmp_path / "agents.db")
    monkeypatch.setattr("openexecutive.audit.log_event", lambda *a, **k: None)
    episodic.initialize_db(path)
    people_store.initialize_db(path)
    ov_mod.invalidate_cache()
    app = FastAPI()
    app.include_router(agents_route.router)
    app.include_router(personas_route.router)
    app.include_router(episodic_route.router)
    yield TestClient(app)
    ov_mod.invalidate_cache()


def _roster() -> None:
    people_store.upsert_person(full_name="Pat Principal", is_principal=True, email="ceo@example.com")
    people_store.upsert_person(full_name="Tia Teammate", email="tia@example.com")


def test_teammate_cannot_change_an_agent(client: TestClient) -> None:
    _roster()
    res = client.patch("/agents/executive", json={"instructions": "Always say X."}, headers=TEAMMATE)
    assert res.status_code == 403
    assert client.get("/agents/executive", headers=TEAMMATE).json()["has_override"] is False
    assert client.post("/agents/presets/fast", headers=TEAMMATE).status_code == 403
    assert client.delete("/agents/cso/override", headers=TEAMMATE).status_code == 403
    assert client.post("/agents/cso/rollback/1", headers=TEAMMATE).status_code == 403


def test_principal_changes_and_rolls_back_an_agent(client: TestClient) -> None:
    _roster()
    assert client.patch("/agents/cfo", json={"role": "v1"}, headers=PRINCIPAL).status_code == 200
    assert client.patch("/agents/cfo", json={"role": "v2"}, headers=PRINCIPAL).status_code == 200
    target = next(h for h in client.get("/agents/cfo/history").json() if h["role"] == "v1")
    # A teammate can't roll it back; the principal can.
    assert client.post(f"/agents/cfo/rollback/{target['id']}", headers=TEAMMATE).status_code == 403
    assert client.get("/agents/cfo").json()["role"] == "v2"
    assert client.post(f"/agents/cfo/rollback/{target['id']}", headers=PRINCIPAL).status_code == 200
    assert client.get("/agents/cfo").json()["role"] == "v1"
    assert client.delete("/agents/cfo/override", headers=PRINCIPAL).status_code == 204


def test_agents_open_before_anyone_owns_the_install(client: TestClient) -> None:
    # A first-run install with no principal yet is never locked out.
    res = client.patch("/agents/cso", json={"role": "Strategy"}, headers=TEAMMATE)
    assert res.status_code == 200


def test_teammate_cannot_change_a_voice(client: TestClient) -> None:
    _roster()
    body = {"display_name": "Blunt", "body": "Talk bluntly."}
    assert client.put("/personas/blunt", json=body, headers=TEAMMATE).status_code == 403
    assert client.post("/personas", json=body, headers=TEAMMATE).status_code == 403
    assert client.post("/personas/default/reset", headers=TEAMMATE).status_code == 403
    assert client.delete("/personas/blunt", headers=TEAMMATE).status_code == 403


def test_initiatives_are_changed_by_the_principal(client: TestClient) -> None:
    _roster()
    episodic.store_initiative(title="Launch EU", status="active", summary="Q1 push")
    (initiative,) = client.get("/memories/initiatives", headers=TEAMMATE).json()
    iid = initiative["id"]
    assert client.patch(
        f"/memories/initiatives/{iid}", json={"summary": "dropped"}, headers=TEAMMATE
    ).status_code == 403
    assert client.delete(f"/memories/initiatives/{iid}", headers=TEAMMATE).status_code == 403
    assert client.get("/memories/initiatives").json()[0]["summary"] == "Q1 push"
    assert client.patch(
        f"/memories/initiatives/{iid}", json={"summary": "Q2 push"}, headers=PRINCIPAL
    ).status_code == 200
    assert client.delete(f"/memories/initiatives/{iid}", headers=PRINCIPAL).status_code == 204
    assert client.get("/memories/initiatives").json() == []


def test_rollback_with_another_agents_entry_changes_nothing(client: TestClient) -> None:
    _roster()
    client.patch("/agents/cfo", json={"role": "v1"}, headers=PRINCIPAL)
    client.patch("/agents/cfo", json={"role": "v2"}, headers=PRINCIPAL)
    target = next(h for h in client.get("/agents/cfo/history").json() if h["role"] == "v1")
    assert client.post(f"/agents/cso/rollback/{target['id']}", headers=PRINCIPAL).status_code == 404
    assert client.get("/agents/cfo").json()["role"] == "v2"
