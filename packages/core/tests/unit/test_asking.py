"""Who is asking on a turn has one answer (levels.asking), and the older
questions about the speaker agree with it."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from openexecutive.memory import episodic
from openexecutive.orchestrator import levels
from openexecutive.orchestrator import speaker as speaker_mod
from openexecutive.orchestrator.session import Session
from openexecutive.people import registry as people_registry
from openexecutive.people import store as people_store


@pytest.fixture(autouse=True)
def people(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, int]]:
    path = tmp_path / "episodic.db"
    for module in (episodic, people_store):
        monkeypatch.setattr(module, "DB_PATH", path)
    monkeypatch.delenv("OE_PUBLIC_DEPLOYMENT", raising=False)
    monkeypatch.delenv("CALLER_ASSERTION_PUBLIC_KEYS", raising=False)
    episodic.initialize_db(path)
    people_store.initialize_db(path)
    ids = {
        "owner": people_store.upsert_person(full_name="Olivia Owner", is_principal=True, email="olivia@co.example"),
        "ria": people_store.upsert_person(full_name="Ria Ops", email="ria@co.example", slack_user_id="U_RIA"),
        "dana": people_store.upsert_person(full_name="Dana Price", email="dana@else.example", kind="contact"),
        "gone": people_store.upsert_person(full_name="Gil Gone", email="gil@co.example"),
    }
    people_store.archive_person(ids["gone"])
    people_registry.invalidate()
    yield ids
    people_registry.invalidate()


def _web(**kw: object) -> Session:
    return Session(session_id="w", from_web_chat=True, web_caller_signed_in=True, **kw)  # type: ignore[arg-type]


# name -> (the turn, who, proven)
TURNS: dict[str, tuple[Callable[[dict[str, int]], Session | None], str, bool]] = {
    "no turn": (lambda p: None, levels.NOBODY, False),
    "a run nobody is watching": (
        lambda p: Session(session_id="u", unattended=True, caller_person_id=p["ria"]), levels.NOBODY, False,
    ),
    "a turn private to the owner": (
        lambda p: Session(session_id="p", private_to_principal=True, origin_channel="email"), levels.NOBODY, False,
    ),
    "no surface": (lambda p: Session(session_id="x"), levels.NOBODY, False),
    "the owner signed in": (lambda p: _web(caller_person_id=p["owner"]), levels.OWNER, True),
    "a teammate signed in": (lambda p: _web(caller_person_id=p["ria"]), levels.TEAMMATE, True),
    "a teammate in Slack": (
        lambda p: Session(session_id="s", origin_channel="slack", caller_person_id=p["ria"]), levels.TEAMMATE, True,
    ),
    "a teammate's mail nothing proved": (
        lambda p: Session(session_id="e", origin_channel="email", caller_person_id=p["ria"]), levels.TEAMMATE, False,
    ),
    "a teammate's proven mail": (
        lambda p: Session(
            session_id="e", origin_channel="email", caller_person_id=p["ria"], email_sender_authenticated=True,
        ),
        levels.TEAMMATE, True,
    ),
    "a page in another app": (
        lambda p: _web(caller_person_id=p["owner"], from_host=True), levels.OWNER, False,
    ),
    "a contact signed in": (lambda p: _web(caller_person_id=p["dana"]), levels.OUTSIDER, False),
    "someone archived": (lambda p: _web(caller_person_id=p["gone"]), levels.OUTSIDER, False),
    "an entry that is gone": (lambda p: _web(caller_person_id=99999), levels.OUTSIDER, False),
    "signed in on nobody's entry": (lambda p: _web(), levels.OUTSIDER, False),
    "an AI app signed in as no one": (
        lambda p: Session(session_id="m", from_mcp_client=True), levels.OUTSIDER, False,
    ),
    "a chat sender matched to no one": (
        lambda p: Session(session_id="g", origin_channel="google_chat"), levels.OUTSIDER, False,
    ),
    "mail from an address not on People": (
        lambda p: Session(session_id="e", origin_channel="email"), levels.OUTSIDER, False,
    ),
}


@pytest.mark.parametrize("name", sorted(TURNS))
def test_who_is_asking(people: dict[str, int], name: str) -> None:
    make, who, proven = TURNS[name]
    answer = levels.asking(make(people))
    assert (answer.who, answer.proven) == (who, proven)
    assert answer.on_team is (who in (levels.OWNER, levels.TEAMMATE))


@pytest.mark.parametrize("name", sorted(TURNS))
def test_the_verified_speaker_is_the_proven_team_member_asking(people: dict[str, int], name: str) -> None:
    session = TURNS[name][0](people)
    answer = levels.asking(session)
    spoke = speaker_mod.speaker(session) if session is not None else None
    assert (spoke is not None) is (answer.on_team and answer.proven)
    if spoke is not None:
        assert spoke.id == answer.person.id


@pytest.mark.parametrize("name", sorted(TURNS))
def test_not_in_people_is_an_outsider_asking(people: dict[str, int], name: str) -> None:
    session = TURNS[name][0](people)
    answer = levels.asking(session)
    # Mail from an address on nobody's entry is marked by outside_content.
    unmatched_mail = name == "mail from an address not on People"
    assert levels.unrostered_speaker(session) is (answer.who == levels.OUTSIDER and not unmatched_mail)


def test_a_replayed_turn_has_no_stranger(people: dict[str, int]) -> None:
    assert not levels.unrostered_speaker(Session(session_id="r", origin_channel="google_chat", replay=True))


def test_a_people_list_that_cant_be_read_is_an_outsider(people: dict[str, int], monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("no database")

    monkeypatch.setattr(people_store, "get_person", broken)
    session = _web(caller_person_id=people["ria"])
    assert levels.asking(session).who == levels.OUTSIDER
    assert levels.unrostered_speaker(session)


# What the department's own question makes of each turn: the teammate, a
# stand-in for someone on no People entry ("nobody's"), or no one.
DEPARTMENT_SPEAKER = {
    "a teammate signed in": "ria",
    "a teammate in Slack": "ria",
    "a teammate's mail nothing proved": "ria",
    "a teammate's proven mail": "ria",
    "signed in on nobody's entry": "nobody's",
    "a chat sender matched to no one": "nobody's",
}


@pytest.mark.parametrize("name", sorted(TURNS))
def test_the_departments_speaker_reads_the_same_answer(people: dict[str, int], name: str) -> None:
    from openexecutive.orchestrator import department_gate

    spoke = department_gate.speaker(TURNS[name][0](people))
    expected = DEPARTMENT_SPEAKER.get(name)
    if expected is None:
        assert spoke is None
    elif expected == "nobody's":
        assert spoke is not None and spoke.id is None and spoke.kind == "team"
    else:
        assert spoke is not None and spoke.id == people[expected]


def test_where_the_turn_came_from(people: dict[str, int]) -> None:
    assert levels.asking(_web(caller_person_id=people["ria"])).via == "web"
    assert levels.asking(Session(session_id="m", from_mcp_client=True)).via == "app"
    mail = levels.asking(Session(session_id="e", origin_channel="email"))
    assert mail.via == "email" and mail.by_mail
    assert levels.asking(Session(session_id="s", origin_channel="slack", caller_person_id=people["ria"])).via == "slack"


def test_an_unreadable_people_list_holds_a_named_callers_sends(
    people: dict[str, int], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openexecutive.orchestrator import department_gate

    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("no database")

    monkeypatch.setattr(people_store, "get_person", broken)
    session = _web(caller_person_id=people["ria"])
    answer = levels.asking(session)
    assert answer.unsure and answer.who == levels.OUTSIDER
    spoke = department_gate.speaker(session)
    assert spoke is not None and spoke.id == people["ria"]
    assert speaker_mod.speaker(session) is None


# Whose turn or run it is (levels.turn_for): the caller on People, whether
# or not they are there. A run nobody watches is still theirs.
TURN_FOR = {
    "a run nobody is watching": "ria",
    "the owner signed in": "owner",
    "a teammate signed in": "ria",
    "a teammate in Slack": "ria",
    "a teammate's mail nothing proved": "ria",
    "a teammate's proven mail": "ria",
    "a page in another app": "owner",
    "a contact signed in": "dana",
    "someone archived": "gone",
}


@pytest.mark.parametrize("name", sorted(TURNS))
def test_whose_turn_it_is(people: dict[str, int], name: str) -> None:
    from openexecutive.orchestrator import take_the_lead
    from openexecutive.orchestrator.schedule_tools import current_session

    session = TURNS[name][0](people)
    turn = levels.turn_for(session)
    expected = TURN_FOR.get(name)
    assert (turn.person.id if turn.person is not None else None) == (people[expected] if expected else None)
    assert not turn.proven and turn.via == ""
    token = current_session.set(session)
    try:
        on_team = expected in ("owner", "ria")
        assert take_the_lead._team_asker_id() == (people[expected] if on_team else None)
        teammate = take_the_lead._teammate_asking()
        assert (teammate.id if teammate is not None else None) == (people["ria"] if expected == "ria" else None)
    finally:
        current_session.reset(token)


@pytest.mark.parametrize("name", sorted(TURNS))
def test_the_card_names_whose_turn_it_is(people: dict[str, int], name: str) -> None:
    session = TURNS[name][0](people)
    requester = levels._requester(session)
    expected = TURN_FOR.get(name)
    assert requester.id == people[expected or "owner"]


def test_an_unreadable_people_list_names_the_owner_on_the_card(
    people: dict[str, int], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openexecutive.orchestrator import take_the_lead
    from openexecutive.orchestrator.schedule_tools import current_session

    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("no database")

    monkeypatch.setattr(people_store, "get_person", broken)
    session = _web(caller_person_id=people["ria"])
    assert levels.turn_for(session).unsure
    token = current_session.set(session)
    try:
        assert take_the_lead._team_asker_id() is None
        assert take_the_lead._teammate_asking() is None
    finally:
        current_session.reset(token)


@pytest.mark.parametrize("name", sorted(TURNS))
def test_the_teammate_on_a_verified_surface_is_the_teammate_asking(people: dict[str, int], name: str) -> None:
    from openexecutive.orchestrator import people_tools

    session = TURNS[name][0](people)
    spoke = people_tools.teammate_on_verified_surface(session)
    expected = name in ("a teammate signed in", "a teammate in Slack", "a teammate's proven mail")
    assert (spoke is not None) is expected
    if spoke is not None:
        assert spoke.id == people["ria"]
