"""alerts.origin: a card made on a person's own turn says why it's there.

The card keeps the ask that made it (whose turn, their words, the web chat),
shows it as "Why you" to the asker only, and the Executive's board says the
same so it never has to guess."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from openexecutive.alerts import store as alerts_store
from openexecutive.alerts.origin import from_turn, prompt_note
from openexecutive.api.routes import artifacts as artifacts_route
from openexecutive.api.routes.today import ProposalItem, proposal_item
from openexecutive.briefing.card_view import card_view
from openexecutive.orchestrator.artifact_records import Viewer
from openexecutive.orchestrator.schedule_tools import set_session
from openexecutive.orchestrator.session import Session

NOW = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
DANA, LEE = 3, 4


def _chat(**kw: Any) -> Session:
    base: dict[str, Any] = {
        "session_id": "chat-1", "caller_person_id": DANA, "from_web_chat": True,
        "turn_ask": "  Make a\n demo video  ",
    }
    return Session(**{**base, **kw})


def item(**kw: Any) -> ProposalItem:
    base: dict[str, Any] = {
        "alert_id": 7, "source": "artifact", "headline": "Demo video script",
        "body": "## Script", "routed_to_person_id": DANA,
        "suggested_action": "A 60-second script and shot list.",
        "created_at": (NOW - timedelta(hours=2)).isoformat(),
        "topic_tags": ["artifact"],
        "origin_person_id": DANA, "origin_ask": "Make a demo video",
        "origin_session_id": "chat-1",
    }
    return ProposalItem(**{**base, **kw})


# --- what a turn leaves on its cards --------------------------------------


def test_a_web_chat_turn_keeps_the_ask_and_its_chat() -> None:
    with set_session(_chat()):
        origin = from_turn()
    assert origin is not None
    assert (origin.person_id, origin.ask, origin.session_id) == (DANA, "Make a demo video", "chat-1")


def test_an_ask_in_another_app_keeps_no_chat_to_link() -> None:
    with set_session(_chat(from_web_chat=False, speaker_verified=True)):
        origin = from_turn()
    assert origin is not None and origin.session_id == ""


@pytest.mark.parametrize("session", [
    None,
    _chat(unattended=True),  # a scheduled run nobody is in
    _chat(caller_person_id=None),  # nobody on People
    _chat(turn_ask=""),  # no words of theirs this turn
])
def test_no_ask_without_a_person_speaking(session: Session | None) -> None:
    with set_session(session):
        assert from_turn() is None


def test_long_asks_are_kept_to_one_short_line() -> None:
    with set_session(_chat(turn_ask="word " * 200)):
        origin = from_turn()
    assert origin is not None and len(origin.ask) <= 200 and "\n" not in origin.ask


def test_insert_alert_stores_the_turns_ask(tmp_path: Path) -> None:
    db = tmp_path / "e.db"
    alerts_store.initialize_db(db)
    with set_session(_chat()):
        made = alerts_store.insert_alert(
            source="artifact", external_id="a", severity="medium",
            headline="Demo video script", body="x", db_path=db,
        )
    unasked = alerts_store.insert_alert(
        source="email", external_id="b", severity="medium", headline="Inbound", body="y", db_path=db,
    )
    assert made is not None and unasked is not None
    card = alerts_store.get_alert(made, db_path=db)
    other = alerts_store.get_alert(unasked, db_path=db)
    assert card is not None and other is not None
    assert (card.origin_person_id, card.origin_ask, card.origin_session_id) == (
        DANA, "Make a demo video", "chat-1",
    )
    assert other.origin_person_id is None and other.origin_ask == ""
    # The card carries it to its view, never out raw.
    proposal = proposal_item(card)
    assert proposal.origin_person_id == DANA
    assert "origin_ask" not in proposal.model_dump()
    # Nor does a route that returns the alert itself (ack, snooze, reopen).
    dumped = card.model_dump(mode="json")
    assert not {"origin_person_id", "origin_ask", "origin_session_id"} & dumped.keys()


# --- what the card says ----------------------------------------------------


def test_the_asker_reads_their_own_words_and_a_link_back() -> None:
    why = card_view(item(), now=NOW, viewer_id=DANA, asker_name="Dana Ruiz").why
    assert why is not None
    assert why.text == "You asked for it in chat: “Make a demo video”"
    assert why.session_id == "chat-1"


def test_someone_else_reads_only_who_asked() -> None:
    why = card_view(item(), now=NOW, viewer_id=LEE, asker_name="Dana Ruiz").why
    assert why is not None
    assert why.text == "Dana asked for it."
    assert why.session_id == ""
    assert "demo" not in why.text


def test_an_ask_from_another_app_says_so_without_a_link() -> None:
    why = card_view(item(origin_session_id=""), now=NOW, viewer_id=DANA).why
    assert why is not None
    assert why.text == "You asked for it: “Make a demo video”"
    assert why.session_id == ""


def test_a_reader_not_on_people_never_reads_the_words() -> None:
    why = card_view(item(), now=NOW, viewer_id=None, asker_name="Dana Ruiz").why
    assert why is not None
    assert why.text == "Dana asked for it." and why.session_id == ""


def test_a_card_nobody_asked_for_has_no_why() -> None:
    assert card_view(item(origin_person_id=None, origin_ask=""), now=NOW, viewer_id=DANA).why is None


# --- what the Executive reads on its board ---------------------------------


def test_the_board_says_where_a_card_came_from() -> None:
    card = SimpleNamespace(origin_person_id=DANA, origin_ask="Make a demo video")
    assert prompt_note(card, DANA) == " | made because this person asked for it: “Make a demo video”"
    assert prompt_note(card, DANA, quote=False) == " | made because this person asked for it"
    assert prompt_note(card, LEE) == " | made because a teammate asked for it"
    assert prompt_note(SimpleNamespace(origin_person_id=None), DANA) == ""


# --- opening the document settles its card ---------------------------------


@pytest.fixture()
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "episodic.db"
    alerts_store.initialize_db(path)
    monkeypatch.setattr(alerts_store, "DB_PATH", path)
    return path


def _draft(db: Path, owner: int | None) -> int:
    aid = alerts_store.insert_alert(
        source="artifact", external_id=f"d-{owner}", severity="medium",
        headline="Demo video script", body="## Script", suggested_action="Why.",
        topic_tags=["artifact"], owner_person_id=owner, routed_to_person_id=owner, db_path=db,
    )
    assert aid is not None
    return aid


async def test_opening_your_document_takes_its_card_off_the_board(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    aid = _draft(db, DANA)
    monkeypatch.setattr(artifacts_route, "_viewer", lambda request: Viewer(person_id=DANA))
    await artifacts_route.artifact_opened(f"alert:{aid}", object())  # type: ignore[arg-type]
    card = alerts_store.get_alert(aid, db_path=db)
    assert card is not None and card.status == "read"


async def test_the_principal_opening_their_unowned_draft_settles_it(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    aid = _draft(db, None)
    monkeypatch.setattr(artifacts_route, "_viewer", lambda request: Viewer(person_id=1, is_principal=True))
    await artifacts_route.artifact_opened(f"alert:{aid}", object())  # type: ignore[arg-type]
    card = alerts_store.get_alert(aid, db_path=db)
    assert card is not None and card.status == "read"


async def test_reading_the_document_elsewhere_settles_nothing(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    aid = _draft(db, DANA)
    monkeypatch.setattr(artifacts_route, "_viewer", lambda request: Viewer(person_id=DANA))
    await artifacts_route.get_artifact(f"alert:{aid}", object())  # type: ignore[arg-type]
    card = alerts_store.get_alert(aid, db_path=db)
    assert card is not None and card.status == "unread"


async def test_someone_elses_open_leaves_the_owners_card(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    aid = _draft(db, None)
    # A teammate who can't see the principal's draft gets a 404 and changes nothing.
    monkeypatch.setattr(artifacts_route, "_viewer", lambda request: Viewer(person_id=LEE))
    with pytest.raises(Exception):  # noqa: B017 - the route's not-found
        await artifacts_route.artifact_opened(f"alert:{aid}", object())  # type: ignore[arg-type]
    card = alerts_store.get_alert(aid, db_path=db)
    assert card is not None and card.status == "unread"


async def test_an_answered_card_stays_as_it_was(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    aid = _draft(db, DANA)
    alerts_store.set_status(aid, "dismissed", db_path=db)
    monkeypatch.setattr(artifacts_route, "_viewer", lambda request: Viewer(person_id=DANA))
    await artifacts_route.artifact_opened(f"alert:{aid}", object())  # type: ignore[arg-type]
    card = alerts_store.get_alert(aid, db_path=db)
    assert card is not None and card.status == "dismissed"


def test_a_shared_chat_never_hears_the_askers_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openexecutive.briefing.context import render_and_trust

    path = tmp_path / "board.db"
    alerts_store.initialize_db(path)
    monkeypatch.setattr(alerts_store, "DB_PATH", path)
    with set_session(_chat()):
        alerts_store.insert_alert(
            source="triage", external_id="w", severity="high",
            headline="Draft the demo video", body="Draft the demo video", db_path=path,
        )
    own = render_and_trust(Session(caller_person_id=DANA, from_web_chat=True), db_path=path)
    shared = render_and_trust(Session(caller_person_id=DANA, from_web_chat=True, shared_chat=True), db_path=path)
    assert "asked for it: “Make a demo video”" in own
    assert "made because this person asked for it" in shared
    assert "Make a demo video" not in shared
