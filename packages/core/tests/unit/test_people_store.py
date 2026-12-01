"""Store-level tests for the People feature."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from openexecutive.people import store as people_store
from openexecutive.people.models import AuthorityScope, AvailabilityWindow


@pytest.fixture()
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "people.db"
    monkeypatch.setattr(people_store, "DB_PATH", path)
    people_store.initialize_db()
    return path


def test_initialize_db_idempotent(db: Path) -> None:
    people_store.initialize_db()
    people_store.initialize_db()
    assert people_store.list_people() == []


def test_upsert_insert_returns_id(db: Path) -> None:
    pid = people_store.upsert_person(full_name="Alex Rivera", role="CEO", is_principal=True)
    assert pid > 0
    p = people_store.get_person(pid)
    assert p is not None
    assert p.full_name == "Alex Rivera"
    assert p.role == "CEO"
    assert p.is_principal is True
    assert p.archived is False


def test_company_and_relationship_survive_a_whole_row_upsert(db: Path) -> None:
    pid = people_store.upsert_person(full_name="Casey", company="Disney", relationship="Wife", kind="contact")
    people_store.upsert_person(full_name="Casey Johnson", person_id=pid)
    p = people_store.get_person(pid)
    assert p is not None
    assert (p.full_name, p.company, p.relationship) == ("Casey Johnson", "Disney", "Wife")
    assert people_store.update_person(pid, relationship="Spouse")
    p = people_store.get_person(pid)
    assert p is not None and p.relationship == "Spouse"


def test_an_older_people_table_gains_company_and_relationship(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE people (id INTEGER PRIMARY KEY AUTOINCREMENT, full_name TEXT NOT NULL,"
            " role TEXT NOT NULL DEFAULT '', is_principal INTEGER NOT NULL DEFAULT 0,"
            " department_slugs_json TEXT NOT NULL DEFAULT '[]', email TEXT, slack_user_id TEXT,"
            " telegram_chat_id TEXT, preferred_channel TEXT NOT NULL DEFAULT 'any',"
            " response_sla_hours INTEGER NOT NULL DEFAULT 24, on_leave_until TEXT,"
            " reports_to_person_id INTEGER, archived INTEGER NOT NULL DEFAULT 0,"
            " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        conn.execute("INSERT INTO people (full_name, created_at, updated_at) VALUES ('Old', 'x', 'x')")
    monkeypatch.setattr(people_store, "DB_PATH", path)
    people_store.initialize_db()
    [old] = people_store.list_people()
    assert (old.company, old.relationship) == ("", "")



def test_a_relation_told_before_relationship_existed_moves_out_of_the_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from openexecutive.people import contact_changes

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE people (id INTEGER PRIMARY KEY AUTOINCREMENT, full_name TEXT NOT NULL,"
            " role TEXT NOT NULL DEFAULT '', is_principal INTEGER NOT NULL DEFAULT 0,"
            " department_slugs_json TEXT NOT NULL DEFAULT '[]', email TEXT, slack_user_id TEXT,"
            " telegram_chat_id TEXT, preferred_channel TEXT NOT NULL DEFAULT 'any',"
            " response_sla_hours INTEGER NOT NULL DEFAULT 24, on_leave_until TEXT,"
            " reports_to_person_id INTEGER, archived INTEGER NOT NULL DEFAULT 0,"
            " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        for name, role in (
            ("JR", "Son"), ("Dana", "Accountant"), ("Lee", "CFO"), ("Pat", "Accountant"), ("Max", "Business partner"),
            ("Ana", "Wife"),
        ):
            conn.execute(
                "INSERT INTO people (full_name, role, created_at, updated_at) VALUES (?, ?, 'x', 'x')",
                (name, role),
            )
    monkeypatch.setattr(people_store, "DB_PATH", path)
    # Undo writes an audit row; keep it out of the default database.
    monkeypatch.setattr("openexecutive.audit.log_event", lambda *a, **k: None)
    # JR: told, still says so. Dana: told, then typed over. Lee: read from mail.
    told_jr = contact_changes.record(
        action="update", field="role", reason="told", status="applied", person_id=1, new_value="Son", db_path=path,
    )
    contact_changes.record(
        action="update", field="role", reason="told", status="applied", person_id=2, new_value="Wife", db_path=path,
    )
    contact_changes.record(
        action="update", field="role", reason="signature", status="applied", person_id=3, new_value="CFO",
        db_path=path,
    )
    # Pat: a signature role ("Controller") that the told relation replaced.
    pat_told = contact_changes.record(
        action="update", field="role", reason="told", status="applied", person_id=4,
        old_value="Controller", new_value="Accountant", db_path=path,
    )
    # Max: told twice in a row, over a signature role ("Director").
    for old_value, new_value in (("Director", "Son"), ("Son", "Business partner")):
        contact_changes.record(
            action="update", field="role", reason="told", status="applied", person_id=5,
            old_value=old_value, new_value=new_value, db_path=path,
        )
    # Ana: a signature role "CFO" the principal took back, then a told "Wife",
    # and a told "Épouse" they turned down.
    contact_changes.record(
        action="update", field="role", reason="signature", status="undone", person_id=6, new_value="CFO",
        db_path=path,
    )
    contact_changes.record(
        action="update", field="role", reason="told", status="applied", person_id=6,
        old_value="CFO", new_value="Wife", db_path=path,
    )
    contact_changes.record(
        action="update", field="role", reason="told", status="undone", person_id=6, new_value="Épouse",
        email="ana@x.example", db_path=path,
    )
    contact_changes.block("ana@x.example", "role", "Épouse", db_path=path)
    # A told relation still suggested, and one turned down (undone) for Lee.
    waiting = contact_changes.record(
        action="update", field="role", reason="told", status="suggested", person_id=3,
        old_value="CFO", new_value="Brother",
        email="lee@x.example", db_path=path,
    )
    contact_changes.record(
        action="update", field="role", reason="told", status="undone", person_id=3, new_value="Cousin",
        email="lee@x.example", db_path=path,
    )
    contact_changes.block("lee@x.example", "role", "Cousin", db_path=path)
    people_store.initialize_db()
    suggested = contact_changes.get_change(waiting, db_path=path)
    assert suggested is not None and (suggested.field, suggested.old_value) == ("relationship", "")
    assert contact_changes.is_blocked("lee@x.example", "relationship", "cousin", db_path=path)
    jr, dana, lee = (people_store.get_person(i) for i in (1, 2, 3))
    assert jr is not None and (jr.role, jr.relationship) == ("", "Son")
    assert dana is not None and (dana.role, dana.relationship) == ("Accountant", "")
    assert lee is not None and (lee.role, lee.relationship) == ("CFO", "")
    ana = people_store.get_person(6)
    assert ana is not None and (ana.role, ana.relationship) == ("", "Wife")
    assert contact_changes.is_blocked("ana@x.example", "relationship", "épouse", db_path=path)
    max_ = people_store.get_person(5)
    assert max_ is not None and (max_.role, max_.relationship) == ("Director", "Business partner")
    assert {
        (c.field, c.old_value, c.new_value) for c in contact_changes.list_changes(db_path=path) if c.person_id == 5
    } == {("relationship", "", "Son"), ("relationship", "Son", "Business partner")}
    pat = people_store.get_person(4)
    assert pat is not None and (pat.role, pat.relationship) == ("Controller", "Accountant")
    pat_change = contact_changes.get_change(pat_told, db_path=path)
    assert pat_change is not None and (pat_change.field, pat_change.old_value) == ("relationship", "")
    with sqlite3.connect(path) as conn:  # Undo is the keeper's on a contact
        conn.execute("UPDATE people SET kind = 'contact' WHERE id = 4")
    contact_changes.undo(pat_told, db_path=path)
    pat = people_store.get_person(4)
    assert pat is not None and (pat.role, pat.relationship) == ("Controller", "")
    moved = contact_changes.get_change(told_jr, db_path=path)
    assert moved is not None and moved.field == "relationship"
    people_store.initialize_db()  # once only: a later start leaves it alone
    jr = people_store.get_person(1)
    assert jr is not None and (jr.role, jr.relationship) == ("", "Son")

def test_upsert_update_existing(db: Path) -> None:
    pid = people_store.upsert_person(full_name="Alex", role="CEO")
    people_store.upsert_person(full_name="Alex Rivera", role="Founder & CEO", person_id=pid)
    p = people_store.get_person(pid)
    assert p is not None
    assert p.full_name == "Alex Rivera"
    assert p.role == "Founder & CEO"


def test_list_people_excludes_archived_by_default(db: Path) -> None:
    pid1 = people_store.upsert_person(full_name="Active Person", role="CTO")
    pid2 = people_store.upsert_person(full_name="Archived Person", role="Ex-CFO")
    people_store.archive_person(pid2)

    active = people_store.list_people()
    assert len(active) == 1
    assert active[0].id == pid1

    all_people = people_store.list_people(include_archived=True)
    assert len(all_people) == 2


def test_archive_person_sets_flag(db: Path) -> None:
    pid = people_store.upsert_person(full_name="Jamie Park")
    assert people_store.archive_person(pid) is True
    p = people_store.get_person(pid)
    assert p is not None
    assert p.archived is True


def test_archive_person_returns_false_for_unknown(db: Path) -> None:
    assert people_store.archive_person(9999) is False


def test_authority_scope_round_trip(db: Path) -> None:
    pid = people_store.upsert_person(full_name="Sarah Chen", role="CFO (fractional)")
    people_store.set_authority_scope(
        pid, [AuthorityScope.SPEND_GT_10K, AuthorityScope.BOARD_COMMS]
    )
    p = people_store.get_person(pid)
    assert p is not None
    assert set(p.authority_scope) == {AuthorityScope.SPEND_GT_10K, AuthorityScope.BOARD_COMMS}


def test_set_authority_scope_replaces_existing(db: Path) -> None:
    pid = people_store.upsert_person(full_name="Sarah Chen")
    people_store.set_authority_scope(pid, [AuthorityScope.SPEND_GT_10K])
    people_store.set_authority_scope(pid, [AuthorityScope.LEGAL_SIGN])
    p = people_store.get_person(pid)
    assert p is not None
    assert p.authority_scope == [AuthorityScope.LEGAL_SIGN]


def test_availability_round_trip(db: Path) -> None:
    pid = people_store.upsert_person(full_name="Sarah Chen")
    win = AvailabilityWindow(
        weekdays=[1],  # Tuesday
        start_local="09:00",
        end_local="13:00",
        timezone="America/Los_Angeles",
    )
    people_store.set_availability(pid, [win])
    p = people_store.get_person(pid)
    assert p is not None
    assert len(p.availability) == 1
    assert p.availability[0].weekdays == [1]
    assert p.availability[0].start_local == "09:00"
    assert p.availability[0].timezone == "America/Los_Angeles"


def test_on_leave_stored_and_retrieved(db: Path) -> None:
    pid = people_store.upsert_person(
        full_name="Devon Liu",
        on_leave_until=date(2026, 8, 1),
    )
    p = people_store.get_person(pid)
    assert p is not None
    assert p.on_leave_until == date(2026, 8, 1)


def test_update_person_partial(db: Path) -> None:
    pid = people_store.upsert_person(full_name="Alex", role="CEO")
    people_store.update_person(pid, role="Founder & CEO", email="alex@example.com")
    p = people_store.get_person(pid)
    assert p is not None
    assert p.role == "Founder & CEO"
    assert p.email == "alex@example.com"
    assert p.full_name == "Alex"  # unchanged


def test_update_person_clear_on_leave(db: Path) -> None:
    pid = people_store.upsert_person(
        full_name="Alex", on_leave_until=date(2026, 8, 1)
    )
    people_store.update_person(pid, clear_on_leave=True)
    p = people_store.get_person(pid)
    assert p is not None
    assert p.on_leave_until is None


# --------------------------------------------------------------------------- #
# find_approvers
# --------------------------------------------------------------------------- #

def test_find_approvers_returns_matching_scope(db: Path) -> None:
    pid = people_store.upsert_person(full_name="Sarah Chen", role="CFO")
    people_store.set_authority_scope(pid, [AuthorityScope.SPEND_GT_10K])

    approvers = people_store.find_approvers(AuthorityScope.SPEND_GT_10K)
    assert len(approvers) == 1
    assert approvers[0].full_name == "Sarah Chen"


def test_find_approvers_wildcard_matches_any_token(db: Path) -> None:
    principal_id = people_store.upsert_person(
        full_name="Alex Rivera", role="CEO", is_principal=True
    )
    people_store.set_authority_scope(principal_id, [AuthorityScope.WILDCARD])

    approvers = people_store.find_approvers(AuthorityScope.LEGAL_SIGN)
    assert any(a.id == principal_id for a in approvers)


def test_find_approvers_excludes_archived(db: Path) -> None:
    pid = people_store.upsert_person(full_name="Ex-CFO")
    people_store.set_authority_scope(pid, [AuthorityScope.SPEND_GT_10K])
    people_store.archive_person(pid)

    approvers = people_store.find_approvers(AuthorityScope.SPEND_GT_10K)
    assert not any(a.id == pid for a in approvers)


def test_find_approvers_non_principal_sorts_before_principal(db: Path) -> None:
    """Humans (non-principals) should appear before the fallback principal."""
    principal_id = people_store.upsert_person(
        full_name="Founder", role="CEO", is_principal=True
    )
    people_store.set_authority_scope(principal_id, [AuthorityScope.WILDCARD])

    cfo_id = people_store.upsert_person(
        full_name="Sarah CFO", role="CFO", is_principal=False, response_sla_hours=4
    )
    people_store.set_authority_scope(cfo_id, [AuthorityScope.SPEND_GT_10K])

    approvers = people_store.find_approvers(AuthorityScope.SPEND_GT_10K)
    assert len(approvers) == 2
    # Non-principal (Sarah) must be first.
    assert approvers[0].is_principal is False
    assert approvers[0].full_name == "Sarah CFO"
    assert approvers[1].is_principal is True


def test_find_approvers_sla_sort_within_non_principals(db: Path) -> None:
    """Among non-principals, lower SLA should come first."""
    pid_slow = people_store.upsert_person(
        full_name="Slow Approver", response_sla_hours=48
    )
    pid_fast = people_store.upsert_person(
        full_name="Fast Approver", response_sla_hours=4
    )
    people_store.set_authority_scope(pid_slow, [AuthorityScope.HIRING_SIGNOFF])
    people_store.set_authority_scope(pid_fast, [AuthorityScope.HIRING_SIGNOFF])

    approvers = people_store.find_approvers(AuthorityScope.HIRING_SIGNOFF)
    assert approvers[0].full_name == "Fast Approver"
    assert approvers[1].full_name == "Slow Approver"


def test_find_approvers_returns_empty_when_none(db: Path) -> None:
    people_store.upsert_person(full_name="No Scope Person")
    approvers = people_store.find_approvers(AuthorityScope.LEGAL_SIGN)
    assert approvers == []


def test_get_person_returns_none_for_unknown(db: Path) -> None:
    assert people_store.get_person(9999) is None


def test_upsert_person_id_zero_inserts_not_updates(db: Path) -> None:
    """person_id=0 should not silently no-op as an UPDATE; it should insert."""
    pid = people_store.upsert_person(full_name="Real Person")
    # id=0 is treated as None (no valid row with id=0 in AUTOINCREMENT tables).
    pid2 = people_store.upsert_person(full_name="Another", person_id=0)
    # Should insert a new row, not silently fail.
    assert pid2 > 0
    assert pid2 != pid


def test_list_people_principal_first(db: Path) -> None:
    """Principal row should be returned before regular staff."""
    people_store.upsert_person(full_name="Staff A", is_principal=False)
    people_store.upsert_person(full_name="The Principal", is_principal=True)
    people_store.upsert_person(full_name="Staff B", is_principal=False)

    people = people_store.list_people()
    assert people[0].is_principal is True


def test_find_principal_returns_principal_row(db: Path) -> None:
    people_store.upsert_person(full_name="Staff", is_principal=False)
    pid = people_store.upsert_person(full_name="The Boss", is_principal=True)
    found = people_store.find_principal_person()
    assert found is not None
    assert found.id == pid


def test_find_principal_returns_none_when_absent(db: Path) -> None:
    people_store.upsert_person(full_name="Staff", is_principal=False)
    assert people_store.find_principal_person() is None


def test_find_principal_skips_archived(db: Path) -> None:
    pid = people_store.upsert_person(full_name="Ex Boss", is_principal=True)
    people_store.archive_person(pid)
    assert people_store.find_principal_person() is None


def test_find_principal_no_db_file_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Before initialize_db() runs, the helper must not crash."""
    missing = tmp_path / "never_created.db"
    monkeypatch.setattr(people_store, "DB_PATH", missing)
    assert people_store.find_principal_person() is None


def test_find_person_by_email_returns_none_when_table_missing(tmp_path: Path) -> None:
    # Shared episodic DB file exists (created by a sibling subsystem) but the
    # people table was never initialized — email intake must treat this as an
    # unknown sender, not raise OperationalError.
    import sqlite3
    shared = tmp_path / "shared.db"
    conn = sqlite3.connect(str(shared))
    conn.execute("CREATE TABLE audit_log (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    assert people_store.find_person_by_email("a@b.com", db_path=shared) is None
