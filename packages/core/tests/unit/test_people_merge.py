"""Deleting a wrong People entry by folding it into the right one
(``people.merge``) and the card's routes for it."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openexecutive.api.routes import people as people_route
from openexecutive.people import registry as people_registry
from openexecutive.people import store as people_store
from openexecutive.people.merge import MergeError, handle_name, likely_same, merge_into
from openexecutive.people.models import ContactDetail


@pytest.fixture(autouse=True)
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "people.db"
    monkeypatch.setattr(people_store, "DB_PATH", path)
    # Deleting closes open loops and drops notes in the episodic DB: none here.
    monkeypatch.setattr(people_store, "after_archive", lambda person_id: None)
    people_registry.invalidate()
    people_store.initialize_db()
    return path


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    app.include_router(people_route.router)
    return TestClient(app)


def _contact(name: str, **kwargs: Any) -> int:
    return people_store.upsert_person(full_name=name, kind="contact", **kwargs)


def test_handle_name() -> None:
    assert handle_name("q117", "q117@home.example")
    assert handle_name("Q117", "Q117+news@home.example")
    assert not handle_name("Quinton", "q117@home.example")
    assert not handle_name("Priya Shah", "priya.shah@example.com")
    assert not handle_name("q117", None)
    assert not handle_name("John", "john@acme.example")
    assert not handle_name("John Smith", "johnsmith@acme.example")
    assert handle_name("jr2", "jr2@acme.example")


def test_merge_moves_addresses_details_and_empty_fields() -> None:
    wrong = _contact("q117", email="q117@home.example", role="Student")
    people_store.set_person_emails(wrong, ["quinton@school.edu"])
    people_store.set_person_details(wrong, [ContactDetail(kind="website", value="https://q.example.com")])
    right = _contact("Quinton", relationship="Son")
    people_store.set_person_details(right, [ContactDetail(kind="mobile", value="407-864-4114")])

    merged = merge_into(wrong, right)

    assert merged.email == "q117@home.example"
    assert merged.email_aliases == ["quinton@school.edu"]
    assert {d.kind for d in merged.details} == {"mobile", "website"}
    assert merged.role == "Student"
    assert merged.relationship == "Son"
    gone = people_store.get_person(wrong)
    assert gone is not None and gone.archived and gone.email == "q117@home.example"
    # Mail from the old address now reaches the right person.
    found = people_store.find_person_by_address("q117@home.example", include_contacts=True)
    assert found is not None and found.id == right


def test_merge_keeps_the_right_persons_own_address_and_fields() -> None:
    wrong = _contact("q117", email="q117@home.example", role="Student")
    right = _contact("Quinton", email="quinton@example.com", role="Engineer")
    merged = merge_into(wrong, right)
    assert merged.email == "quinton@example.com"
    assert merged.email_aliases == ["q117@home.example"]
    assert merged.role == "Engineer"


def test_merge_refuses_the_impossible() -> None:
    owner = people_store.upsert_person(full_name="Owner", is_principal=True)
    a = _contact("Quinton")
    b = _contact("Quin", email="q@example.com")
    with pytest.raises(MergeError):
        merge_into(a, a)
    with pytest.raises(MergeError):
        merge_into(owner, a)
    with pytest.raises(MergeError):
        merge_into(a, owner)
    with pytest.raises(MergeError):
        merge_into(a, 9999)
    people_store.archive_person(b)
    with pytest.raises(MergeError):
        merge_into(b, a)


def test_likely_same() -> None:
    wrong = _contact("q117", email="q117@home.example")
    quinton = _contact("Quinton")
    _contact("Casey Lee")
    assert [p.id for p in likely_same(wrong)] == [quinton]
    # Never a team member on a letter alone.
    people_store.update_person(quinton, kind="team")
    assert likely_same(wrong) == []
    people_store.update_person(quinton, kind="contact")
    # Two Q names: a letter alone can't tell which, so neither is offered.
    _contact("Quinn Lee")
    assert likely_same(wrong) == []
    casey_two = _contact("Casey")
    assert [p.id for p in likely_same(casey_two)] == [p.id for p in people_store.list_people(include_contacts=True) if p.full_name == "Casey Lee"]
    # Two people who only share a first name are not the same.
    john = _contact("John Smith")
    _contact("John Doe")
    assert likely_same(john) == []
    studio = _contact("Studio 54")
    _contact("Sarah Lee")
    assert likely_same(studio) == []
    people_store.upsert_person(full_name="Olivia Owner", is_principal=True)
    assert likely_same(_contact("Olivia")) == []
    # A real name is never matched on its first letter alone.
    assert likely_same(quinton) == []


OWNER = "owner@example.com"
MINE = {"x-caller-email": OWNER}


def test_merge_route(client: TestClient) -> None:
    people_store.upsert_person(full_name="Olivia Owner", is_principal=True, email=OWNER)
    wrong = _contact("q117", email="q117@home.example")
    right = _contact("Quinton")
    assert client.get(f"/people/{wrong}/likely-same", headers=MINE).json() == [{"id": right, "full_name": "Quinton"}]

    resp = client.post(f"/people/{wrong}/merge", headers=MINE, json={"into_person_id": right})
    assert resp.status_code == 200
    assert resp.json()["email"] == "q117@home.example"
    assert client.get(f"/people/{wrong}", headers=MINE).json()["archived"] is True
    names = [p["full_name"] for p in client.get("/people?include_contacts=true", headers=MINE).json()]
    assert "q117" not in names


def test_merge_route_bad_target(client: TestClient) -> None:
    people_store.upsert_person(full_name="Olivia Owner", is_principal=True, email=OWNER)
    wrong = _contact("q117", email="q117@home.example")
    assert client.post(f"/people/{wrong}/merge", headers=MINE, json={"into_person_id": wrong}).status_code == 400
    assert client.post(f"/people/{wrong}/merge", headers=MINE, json={"into_person_id": 9999}).status_code == 404


def test_merge_into_a_team_member_moves_what_they_owe(monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.attunement import open_loops

    moved: list[tuple[int, int]] = []
    monkeypatch.setattr(open_loops, "move_loops", lambda a, b, **_: moved.append((a, b)) or 1)
    wrong = people_store.upsert_person(full_name="Sam", email="sam@old.example")
    right = people_store.upsert_person(full_name="Sam Lee")
    merge_into(wrong, right)
    contact = _contact("Pat", email="pat@old.example")
    merge_into(contact, _contact("Pat Lee"))
    assert moved == [(wrong, right)]


def test_move_loops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.attunement import open_loops
    from openexecutive.memory import episodic

    path = tmp_path / "episodic.db"
    monkeypatch.setattr(episodic, "DB_PATH", path)
    episodic.initialize_db()
    with episodic._get_conn(path) as conn:
        conn.execute(
            "INSERT INTO scheduled_actions (kind, assigned_to_person_id, awaiting_response_since, channel,"
            " channel_ref, intent_text, run_at, status, created_at) VALUES (?, 7, '2026-11-30T00:00:00Z',"
            " 'email', 'x', 'reply', '2026-12-01T00:00:00Z', 'pending', '2026-11-30T00:00:00Z')",
            (open_loops.OPEN_LOOP_KIND,),
        )
    assert open_loops.move_loops(7, 9, db_path=path) == 1
    with episodic._get_conn(path) as conn:
        row = conn.execute("SELECT assigned_to_person_id, channel_ref, scope_key FROM scheduled_actions").fetchone()
    assert (row[0], row[1]) == (9, "person:9")
    assert row[2] == open_loops._scope_key(9, "reply")


def test_a_task_the_right_person_already_owes_is_not_moved_twice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.attunement import open_loops
    from openexecutive.memory import episodic

    path = tmp_path / "episodic.db"
    monkeypatch.setattr(episodic, "DB_PATH", path)
    episodic.initialize_db()
    with episodic._get_conn(path) as conn:
        for owner, text in ((7, "send the deck"), (7, "book the room"), (9, "send the deck")):
            conn.execute(
                "INSERT INTO scheduled_actions (kind, assigned_to_person_id, awaiting_response_since, channel,"
                " channel_ref, intent_text, scope_key, run_at, status, created_at) VALUES (?, ?,"
                " '2026-11-30T00:00:00Z', 'email', 'x', ?, ?, '2026-12-01T00:00:00Z', 'pending', '2026-11-30T00:00:00Z')",
                (open_loops.OPEN_LOOP_KIND, owner, text, open_loops._scope_key(owner, text)),
            )
    # The duplicate stays behind (it closes with the deleted entry); the rest moves.
    assert open_loops.move_loops(7, 9, db_path=path) == 1
    with episodic._get_conn(path) as conn:
        left = conn.execute(
            "SELECT intent_text FROM scheduled_actions WHERE assigned_to_person_id = 7"
        ).fetchall()
    assert [r[0] for r in left] == ["send the deck"]


def test_a_moved_task_reads_with_the_right_name() -> None:
    from openexecutive.attunement.open_loops import _renamed

    assert _renamed("q117 committed to: send the deck", "q117", "Quinton") == "Quinton committed to: send the deck"
    assert _renamed("Olivia asked q117 for: the deck", "q117", "Quinton") == "Olivia asked Quinton for: the deck"
    assert _renamed("send the deck", "q117", "Quinton") == "send the deck"


def test_a_teammate_sees_no_contacts_among_likely_same_and_cannot_merge(client: TestClient) -> None:
    people_store.upsert_person(full_name="Olivia Owner", is_principal=True, email=OWNER)
    people_store.upsert_person(full_name="Tia Mate", email="tia@example.com")
    sam = people_store.upsert_person(full_name="Sam")
    lee = _contact("Sam Lee")
    rivers = people_store.upsert_person(full_name="Sam Rivers")
    theirs = {"x-caller-email": "tia@example.com"}
    # A teammate sees no contacts, and a team member is never a guess.
    assert client.get(f"/people/{sam}/likely-same", headers=theirs).json() == []
    assert client.get(f"/people/{sam}/likely-same", headers=MINE).json() == [{"id": lee, "full_name": "Sam Lee"}]
    _contact("Sam Adams")
    # Two contacts fit as well: no guess.
    assert client.get(f"/people/{sam}/likely-same", headers=MINE).json() == []
    assert client.post(f"/people/{sam}/merge", headers=theirs, json={"into_person_id": rivers}).status_code == 403
    assert people_store.get_person(sam).archived is False  # type: ignore[union-attr]


def test_an_address_taken_mid_merge_is_a_merge_error(monkeypatch: pytest.MonkeyPatch) -> None:
    wrong = _contact("q117", email="q117@home.example")
    people_store.set_person_emails(wrong, ["q@home.example"])
    right = _contact("Quinton", email="quinton@home.example")
    other = _contact("Someone")
    real = people_store.address_holder

    def _late(address: str, *args: Any, **kwargs: Any) -> int | None:
        found = real(address, *args, **kwargs)
        if address == "q@home.example":
            # Another writer takes it between the check and the write.
            people_store.add_person_email(other, "q2@home.example")
            with people_store._get_conn() as conn:
                conn.execute("UPDATE person_emails SET email_norm = 'q@home.example-x' WHERE person_id = ?", (wrong,))
                conn.execute("UPDATE person_emails SET email_norm = 'q@home.example' WHERE person_id = ?", (other,))
        return found

    monkeypatch.setattr(people_store, "address_holder", _late)
    with pytest.raises(MergeError):
        merge_into(wrong, right)
    assert people_store.get_person(wrong).archived is False  # type: ignore[union-attr]


def test_merge_keeps_a_chat_app_id_the_right_person_lacks() -> None:
    wrong = people_store.upsert_person(full_name="Quinton R", slack_user_id="U123")
    right = people_store.upsert_person(full_name="Quinton", email="quinton@home.example", slack_user_id=None)
    merged = merge_into(wrong, right)
    assert merged.slack_user_id == "U123"
    found = people_store.find_person_by_slack_id("U123")
    assert found is not None and found.id == right


def test_a_primary_address_taken_mid_merge_is_a_merge_error(monkeypatch: pytest.MonkeyPatch) -> None:
    wrong = _contact("q117", email="q117@home.example")
    right = _contact("Quinton")
    sam = _contact("Sam")
    real = people_store.address_holder

    def _late(address: str, *args: Any, **kwargs: Any) -> int | None:
        found = real(address, *args, **kwargs)
        people_store.update_person(sam, email="q117@home.example")
        return found

    monkeypatch.setattr(people_store, "address_holder", _late)
    with pytest.raises(MergeError):
        merge_into(wrong, right)
    assert people_store.get_person(right).email is None  # type: ignore[union-attr]
    assert people_store.get_person(wrong).archived is False  # type: ignore[union-attr]


def test_another_address_given_to_someone_mid_merge_is_a_merge_error(monkeypatch: pytest.MonkeyPatch) -> None:
    wrong = _contact("q117", email="q117@home.example")
    people_store.set_person_emails(wrong, ["q@home.example"])
    right = _contact("Quinton", email="quinton@example.com")
    sam = _contact("Sam")
    real = people_store.address_holder

    def _late(address: str, *args: Any, **kwargs: Any) -> int | None:
        found = real(address, *args, **kwargs)
        people_store.update_person(sam, email="q@home.example")
        return found

    monkeypatch.setattr(people_store, "address_holder", _late)
    with pytest.raises(MergeError):
        merge_into(wrong, right)
    assert people_store.get_person(right).email_aliases == []  # type: ignore[union-attr]
    assert people_store.get_person(wrong).archived is False  # type: ignore[union-attr]


def test_a_merged_address_is_not_a_removed_one() -> None:
    from openexecutive.people.contact_keeper import _archived_address

    wrong = _contact("q117", email="q117@home.example")
    right = _contact("Quinton")
    merge_into(wrong, right)
    # The deleted row keeps it, but Quinton holds it now.
    assert not _archived_address("q117@home.example")
    gone = _contact("Old Name", email="old@home.example")
    people_store.archive_person(gone)
    assert _archived_address("old@home.example")


def test_merge_chip_names_the_right_person() -> None:
    import json

    from openexecutive.orchestrator.action_chips import summarize_action

    chip = summarize_action(
        tool_name="archive_person",
        tool_input={"person_id": 7, "merge_into_person_id": 3},
        tool_result=json.dumps({"status": "merged", "person_id": 7, "into": 3, "full_name": "Quinton"}),
    )
    assert chip is not None
    assert chip["summary"] == "Merged #7 into Quinton"
    assert chip["link"] == "/people/3"
    deleted = summarize_action(
        tool_name="archive_person", tool_input={"person_id": 7},
        tool_result=json.dumps({"status": "archived", "person_id": 7}),
    )
    assert deleted is not None and deleted["summary"] == "Deleted person #7"


def test_an_edit_saved_mid_merge_is_kept() -> None:
    from openexecutive.people import merge as merge_mod

    wrong = _contact("q117", email="q117@home.example", role="Student")
    right = _contact("Quinton")
    source, stale = people_store.get_person(wrong), people_store.get_person(right)
    assert source is not None and stale is not None
    # Saved on Quinton's card after the merge read him.
    people_store.update_person(right, role="Engineer", email="quinton@example.com")
    merge_mod._write(source, stale, "q117@home.example", [], people_store._now(), None)
    person = people_store.get_person(right)
    assert person is not None
    assert (person.role, person.email) == ("Engineer", "quinton@example.com")
    assert person.email_aliases == ["q117@home.example"]


def test_a_held_merge_says_who_gets_the_address() -> None:
    from openexecutive.orchestrator import take_the_lead as ttl

    wrong = _contact("q117", email="q117@home.example")
    right = _contact("Quinton", email="quinton@example.com")
    merge = {"person_id": wrong, "merge_into_person_id": right}
    assert ttl.summarize("archive_person", merge) == "Merge q117 into Quinton"
    assert ttl.summarize("archive_person", {"person_id": wrong}) == "Delete q117 from People"
    # A rule naming the person who gains the address sees the merge.
    addresses, names = ttl._rule_targets("archive_person", merge)
    assert "quinton@example.com" in addresses and "Quinton" in names
