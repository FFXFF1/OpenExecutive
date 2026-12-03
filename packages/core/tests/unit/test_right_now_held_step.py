"""Right now says what a held decision is, and never makes NOW a deadline.

From a Test lab header (names changed): the only card waiting was a held
call ("Call to Logan Brooks", in training), so the header said only that
"something new needs your decision", and told the reader to decide "before
the 16:00 end of this window": NOW read "between 15:00 and 16:00".
"""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from openexecutive.briefing.header_context import render_header_context
from openexecutive.briefing.live_signals import LiveSignals
from openexecutive.briefing.narrative import (
    BRIEFING_NARRATIVE_SOLO_SYSTEM,
    BRIEFING_NARRATIVE_SYSTEM,
)
from openexecutive.orchestrator.card_details import step_words

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 2, 20, 56, tzinfo=UTC)

CALL = {
    "tool": "call_for_me",
    "input": {
        "to": "(605) 555-0147",
        "who": "Logan Brooks (teammate, asked for this call)",
        "at": "2026-12-03T10:30:00-05:00",
        "brief": "Do not share: anything beyond what's below.\n\nYou are calling Logan Brooks to talk "
                 "through the holiday reorder before confirming it.",
    },
    "kind": "training",
    "headline": "Call to Logan Brooks",
}


def test_step_words_names_who_and_when_and_leaves_the_brief_out() -> None:
    words = step_words(CALL, NY)
    assert "Who: Logan Brooks (teammate, asked for this call)" in words
    assert "To: (605) 555-0147" in words
    assert "Thu Dec 3, 10:30 AM" in words
    assert "Do not share" not in words and "Brief" not in words


def test_step_words_leaves_out_a_short_brief_or_message() -> None:
    short = {"tool": "call_for_me", "input": {**CALL["input"], "brief": "Do not share our floor of $38k."}}
    assert "$38k" not in step_words(short, NY)
    mail = {"tool": "send_gmail_message", "input": {
        "to": "dana@acme.com", "subject": "Lease", "body": "See you at 3.", "notes": "Don't mention the floor",
    }}
    words = step_words(mail, NY)
    assert "To: dana@acme.com" in words and "Subject: Lease" in words
    assert "See you" not in words and "floor" not in words


def test_step_words_is_empty_without_a_step() -> None:
    assert step_words({}, NY) == ""
    assert step_words({"tool": "call_for_me", "input": "x"}, NY) == ""


def test_a_held_step_line_says_what_the_step_does() -> None:
    ctx = render_header_context(
        period_label="2026-12-02",
        today_data={"proposals": [{
            "alert_id": 1, "headline": "Call to Logan Brooks", "created_at": NOW.isoformat(),
            "step": step_words(CALL, NY),
        }]},
        live=LiveSignals(), activity=[], now=NOW, tz=NY,
    )
    line = next(ln for ln in ctx.text.splitlines() if ln.startswith("[M1]"))
    assert "Call to Logan Brooks (the step: " in line
    assert "Thu Dec 3, 10:30 AM" in line


def test_the_header_reads_held_steps_for_their_cards(monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.alerts import store
    from openexecutive.api.routes import today as today_route
    from openexecutive.memory import decision_ledger
    from openexecutive.orchestrator import card_details

    alert = SimpleNamespace(source=decision_ledger.DECISION_ALERT_SOURCE)
    monkeypatch.setattr(store, "get_alert", lambda alert_id: alert if alert_id == 1 else None)
    monkeypatch.setattr(decision_ledger, "instance_id_of", lambda a: 7 if a is alert else None)
    seen: list[tuple[int, int | None, bool]] = []

    def _payload(d: int, *, viewer_id: int | None, principal: bool) -> dict[str, Any] | None:
        seen.append((d, viewer_id, principal))
        return CALL if d == 7 else None

    monkeypatch.setattr(card_details, "step_payload", _payload)
    data: dict[str, Any] = {"proposals": [
        {"alert_id": 1, "source": decision_ledger.DECISION_ALERT_SOURCE, "headline": "Call to Logan Brooks"},
        # Not a held step's card: never read.
        {"alert_id": 2, "source": "triage", "headline": "Acme wrote in"},
    ]}
    out = today_route._with_step_lines(data, NY, viewer_id=4, principal=True)
    assert "Thu Dec 3, 10:30 AM" in out["proposals"][0]["step"]
    assert "step" not in out["proposals"][1]
    assert "step" not in data["proposals"][0]  # the snapshot itself is left as it was
    assert seen == [(7, 4, True)]
    # The whole-company header (no reader) never reads a held step.
    assert today_route._with_step_lines(data, NY, viewer_id=None, principal=False) is data
    assert len(seen) == 1


def test_only_who_may_open_the_decision_gets_its_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.memory import decision_ledger, episodic
    from openexecutive.orchestrator import card_details

    db = tmp_path / "held.db"
    # own_chat reads episodic.DB_PATH itself.
    monkeypatch.setattr(episodic, "DB_PATH", db)
    episodic.initialize_db(db)
    decision = decision_ledger.create_decision_instance(
        decision_class="take_the_lead_action", department="", originating_session_id=None,
        proposed_payload={**CALL, "requested_by_person_id": 4}, idempotency_key=None,
        gate_mode="", approver_person_id=5, confidence=None, db_path=db,
    )

    def read(viewer_id: int | None, principal: bool) -> dict[str, Any] | None:
        with pytest.MonkeyPatch.context() as mp:
            real = decision_ledger.get_decision_instance
            mp.setattr(decision_ledger, "get_decision_instance", lambda i: real(i, db_path=db))
            return card_details.step_payload(decision, viewer_id=viewer_id, principal=principal)

    # take_the_lead_action is the principal's and its approver's alone.
    assert read(5, False) is not None  # its OK is theirs
    assert read(None, True) is not None  # the principal
    assert read(4, False) is None  # asking alone doesn't open it
    assert read(9, False) is None  # anyone else
    assert read(None, False) is None


def test_an_older_held_step_still_says_what_it_is() -> None:
    ctx = render_header_context(
        period_label="2026-12-02",
        today_data={"proposals": [{
            "alert_id": 1, "headline": "Call to Logan Brooks", "created_at": "2026-11-30T15:00:00+00:00",
            "step": step_words(CALL, NY),
        }]},
        live=LiveSignals(), activity=[], now=NOW, tz=NY,
    )
    assert "Call to Logan Brooks (the step: " in ctx.text


def test_now_is_a_time_not_a_window(monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.api.routes import today as today_route
    from openexecutive.briefing import live_signals
    from openexecutive.memory import workspace_settings

    monkeypatch.setattr(workspace_settings, "get_user_timezone", lambda: NY)
    monkeypatch.setattr(live_signals, "gather_live_signals", lambda *_a, **_kw: LiveSignals())
    _signals, _window, now_label = today_route._header_live(include_private=False, now=NOW)
    assert now_label == "Wednesday 02 December, some time after 15:00 local time"
    assert "16:00" not in now_label and "between" not in now_label


@pytest.mark.parametrize("prompt", [BRIEFING_NARRATIVE_SYSTEM, BRIEFING_NARRATIVE_SOLO_SYSTEM])
def test_the_prompt_keeps_now_from_becoming_a_deadline(prompt: str) -> None:
    assert "NOW is only when you are writing: never a deadline" in prompt
    assert "says what the decision is" in prompt
