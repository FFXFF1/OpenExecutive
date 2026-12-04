"""The one check (``orchestrator.levels``): Careful, Balanced and Hands-off
decide run or card for every noticed step, on every channel."""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from openexecutive.memory import episodic
from openexecutive.orchestrator import levels, outside_mode
from openexecutive.orchestrator.schedule_tools import set_session
from openexecutive.orchestrator.session import Session
from openexecutive.people import registry as people_registry
from openexecutive.people import store as people_store

OWNER = "olivia@co.example"


@pytest.fixture(autouse=True)
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    path = tmp_path / "levels.db"
    monkeypatch.setattr(people_store, "DB_PATH", path)
    monkeypatch.setattr(episodic, "DB_PATH", path)
    episodic.initialize_db(path)
    people_store.initialize_db()
    people_registry.invalidate()
    monkeypatch.setattr("openexecutive.audit.log_event", lambda *a, **k: None)
    yield path
    people_registry.invalidate()


@pytest.mark.parametrize("reason", sorted(levels.REASONS - {levels.STRANGER, levels.NOT_OWNER, levels.SHARED, levels.READ_ONLY}))
def test_hands_off_runs_every_noticed_step(reason: str) -> None:
    assert levels.decide(reason, mode=outside_mode.TRUST) == levels.RUN


@pytest.mark.parametrize("reason", sorted(levels.REASONS))
def test_careful_makes_every_noticed_step_a_card(reason: str) -> None:
    assert levels.decide(reason, mode=outside_mode.ASK) == levels.CARD


@pytest.mark.parametrize("reason", sorted(levels.BALANCED_WAITS | {levels.STRANGER, levels.NOT_OWNER, levels.READ_ONLY}))
def test_balanced_waits_for_planted_words_someone_new_a_share_and_unwatched_work(reason: str) -> None:
    assert levels.decide(reason, mode=outside_mode.OUTSIDERS) == levels.CARD


@pytest.mark.parametrize(
    "reason", sorted(levels.REASONS - levels.BALANCED_WAITS - {levels.STRANGER, levels.NOT_OWNER, levels.READ_ONLY}),
)
def test_balanced_runs_every_other_noticed_step(reason: str) -> None:
    """Reading someone's own mail, a script, a
    click on a site: none of them is one of the seven topics, so Balanced
    runs it."""
    assert levels.decide(reason, mode=outside_mode.OUTSIDERS) == levels.RUN


@pytest.mark.parametrize("mode", sorted(outside_mode.MODES))
def test_a_strangers_mail_is_a_card_at_every_level(mode: str) -> None:
    assert levels.decide(levels.STRANGER, mode=mode) == levels.CARD


@pytest.mark.parametrize("reason", [levels.NOT_OWNER, levels.READ_ONLY])
@pytest.mark.parametrize("mode", sorted(outside_mode.MODES))
def test_someone_elses_words_are_a_card_at_every_level(mode: str, reason: str) -> None:
    assert levels.decide(reason, mode=mode) == levels.CARD


@pytest.mark.parametrize("session", [
    Session(from_web_chat=True, from_host=True),
])
def test_hands_off_is_not_for_anyone_outside_people(monkeypatch: pytest.MonkeyPatch, session: Session) -> None:
    monkeypatch.setattr(outside_mode, "get_mode", lambda **_: outside_mode.TRUST)
    assert outside_mode.for_turn(session) == outside_mode.OUTSIDERS


def test_the_level_belongs_to_whoever_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    """A teammate's turn runs at their level like the owner's, and a shared
    chat a teammate wrote in follows that person's level too."""
    owner = people_store.upsert_person(full_name="Olivia Owner", is_principal=True, email=OWNER)
    mate = people_store.upsert_person(full_name="Ben Teammate", email="ben@co.example")
    people_registry.invalidate()
    monkeypatch.setattr(outside_mode, "get_mode", lambda **_: outside_mode.TRUST)
    assert outside_mode.for_turn(Session(from_web_chat=True, caller_person_id=mate)) == outside_mode.TRUST
    assert outside_mode.for_turn(Session(session_id="email:t", caller_person_id=owner)) == outside_mode.TRUST
    assert outside_mode.for_turn(Session(shared_chat=True)) == outside_mode.TRUST
    # Someone not in People may have written last: never Hands-off.
    assert outside_mode.for_turn(Session(shared_chat=True, others_spoke_last=True)) == outside_mode.OUTSIDERS


def test_a_shared_chat_follows_the_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outside_mode, "get_mode", lambda **_: outside_mode.TRUST)
    assert levels.decide(levels.SHARED, mode=outside_mode.TRUST) == levels.RUN


def test_an_error_deciding_is_a_card(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> str:
        raise RuntimeError("x")

    monkeypatch.setattr(levels, "turn_level", boom)
    assert levels.decide(levels.OUTSIDE) == levels.CARD


@pytest.mark.parametrize("session", [
    Session(from_web_chat=True),
    Session(session_id="email:t1"),
    Session(origin_channel="slack"),
    Session(origin_channel="telegram"),
    Session(shared_chat=True),
])
def test_hands_off_is_hands_off_on_every_channel(
    monkeypatch: pytest.MonkeyPatch, session: Session
) -> None:
    monkeypatch.setattr(outside_mode, "get_mode", lambda **_: outside_mode.TRUST)
    assert outside_mode.for_turn(session) == outside_mode.TRUST


def test_mail_from_someone_not_in_people_never_runs_hands_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outside_mode, "get_mode", lambda **_: outside_mode.TRUST)
    assert outside_mode.for_turn(Session(session_id="email:t1", sender_off_team=True)) == outside_mode.OUTSIDERS


def test_approved_relaxes_and_resets() -> None:
    assert not levels.relaxed() or levels.turn_level() == outside_mode.TRUST
    with levels.approved():
        assert levels.relaxed()


def test_only_to_owner_reads_every_recipient() -> None:
    people_store.upsert_person(full_name="Olivia Owner", is_principal=True, email=OWNER)
    people_registry.invalidate()

    def mail(**args: Any) -> dict[str, Any]:
        return {"name": "google_workspace__send_gmail_message", "arguments": args}

    assert levels.only_to_owner("call_tool", mail(to=OWNER, subject="s", body="b"))
    assert levels.only_to_owner("call_tool", mail(to=OWNER.upper()))
    assert not levels.only_to_owner("call_tool", mail(to=OWNER, cc="ben@co.example"))
    assert not levels.only_to_owner("call_tool", mail(to="ben@co.example"))
    assert not levels.only_to_owner("call_tool", mail())
    assert not levels.only_to_owner(
        "call_tool", {"name": "google_workspace__search_drive_files", "arguments": {"to": OWNER}}
    )
    assert not levels.only_to_owner("call_tool", "not a dict")


def test_a_step_that_cant_be_carried_out_is_told_not_dropped() -> None:
    out = json.loads(levels.not_carriable_error("run_script", levels.PRIVATE))
    assert "run_script" in out["error"] and "can't wait on a card" in out["error"]
    assert levels.carriable("google_workspace__send_gmail_message", mcp=True)
    assert not levels.carriable("not_a_tool", mcp=False)
    # A step only the turn reads is never put on a card, whatever it is.
    for tool in ("run_python_job", "read_document", "find_in_app", "list_saved_tools"):
        assert tool in levels.TURN_OWN and not levels.carriable(tool, mcp=False)


def test_a_job_that_reaches_sites_can_wait_on_a_card(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its result is posted in its chat once tapped, so the tap has a turn
    to answer: Careful waits on it, Balanced and Hands-off run it."""
    monkeypatch.setenv("PYTHON_JOB_RUNNER_URL", "https://runner.example.com/run")
    monkeypatch.setenv("PYTHON_JOB_RUNNER_KEY", "k-123")
    monkeypatch.setenv("PYTHON_JOB_RUNNER_SITES", "true")
    job = {"code": "1", "sites": ["api.example.com"]}
    assert levels.carriable("run_python_job", mcp=False, tool_input=job, reason=levels.JOB_SITES)
    assert not levels.carriable(
        "run_python_job", mcp=False, tool_input={"code": "1", "sites": []}, reason=levels.JOB_SITES,
    )
    assert not levels.carriable("read_document", mcp=False, tool_input=job, reason=levels.JOB_SITES)
    # What the turn read outranks the sites on a tie, so a job after a mail
    # or web read waits for that, and its card names it.
    assert levels.stronger(levels.JOB_SITES, levels.OWN_MAIL) == levels.OWN_MAIL
    assert levels.stronger(levels.OWN_MAIL, levels.JOB_SITES) == levels.OWN_MAIL
    for read in (levels.OWN_MAIL, levels.OUTSIDE_READ, levels.MAIL_FLAGGED, levels.OUTSIDE):
        assert levels.carriable("run_python_job", mcp=False, tool_input=job, reason=read)
    assert not levels.carriable("run_python_job", mcp=False, tool_input={"code": "1"}, reason=levels.OWN_MAIL)
    # Held for another reason (an unattended run, a stranger): still the turn's own.
    assert not levels.carriable("run_python_job", mcp=False, tool_input=job, reason=levels.UNATTENDED)
    assert not levels.carriable("run_python_job", mcp=False, tool_input=job)
    assert levels.decide(levels.JOB_SITES, mode=outside_mode.ASK) == levels.CARD
    assert levels.decide(levels.JOB_SITES, mode=outside_mode.OUTSIDERS) == levels.RUN
    assert levels.decide(levels.JOB_SITES, mode=outside_mode.TRUST) == levels.RUN


_SPEAKERS_OWN: dict[str, dict[str, Any]] = {
    "keep_figure": {"subject": "Pine View net to owner", "figure": "$330,241", "source": "DCA statement"},
    "remember_fact": {"fact": "We close the books on Fridays"},
    "forget_fact": {"fact_id": 1},
    "update_company_profile": {"field": "industry", "value": "Logistics"},
    "cancel_followup": {"action_id": 1},
    "move_followup": {"action_id": 1, "run_at": "2030-01-01T10:00:00Z"},
    "leave_out_of_brief": {"item": "the weekly numbers"},
    "mark_draft_sent": {"draft_id": 1},
    "record_decision_outcome": {"decision_id": 1, "outcome": "It worked"},
    "answer_card": {"card_id": 1, "action": "approve"},
    "do_in_app": {"app": "Notes", "action": "open"},
}


@pytest.mark.parametrize("tool", sorted(_SPEAKERS_OWN))
async def test_a_step_only_its_speaker_can_do_never_goes_on_a_card(tool: str) -> None:
    # A tap carries a step out with nobody speaking, and each of these checks
    # who is speaking: approved from a card, it was turned down every time
    # (a "Keep figure" card that failed on Do it). So it is the turn's own.
    from openexecutive.orchestrator import take_the_lead
    from openexecutive.orchestrator.take_the_lead import result_failed

    assert tool in levels.TURN_OWN and not levels.carriable(tool, mcp=False)
    out = await take_the_lead.carry_out({"tool": tool, "input": _SPEAKERS_OWN[tool], "held": True}, by_principal=True)
    assert result_failed(out) or '"refused"' in out


def test_an_app_link_is_for_the_turn_that_asked() -> None:
    # It checks no one, so a card would "succeed" and the link reach nobody.
    assert "open_in_app" in levels.TURN_OWN and not levels.carriable("open_in_app", mcp=False)


def test_a_look_up_is_never_put_on_a_card() -> None:
    # Its answer is for the turn that asked, gone by the time anyone taps.
    assert not levels.carriable("google_workspace__search_gmail_messages", mcp=True)
    assert not levels.carriable("google_workspace__get_drive_file_content", mcp=True)
    assert levels.carriable("google_workspace__update_drive_file", mcp=True)


def test_a_held_note_waits_on_a_card() -> None:
    # The person reads what it says before it reaches anyone: a stop with
    # nothing to tap helped no one.
    assert "create_alert" not in levels.TURN_OWN and levels.carriable("create_alert", mcp=False)


def test_hold_returns_the_card_and_the_chip_carries_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.orchestrator import department_gate

    seen: dict[str, Any] = {}

    def fake_hold(requester: Any, tool: str, tool_input: dict[str, Any], verdict: Any, **kw: Any) -> int:
        seen.update(tool=tool, input=tool_input, held=kw.get("held"), why=verdict.reason)
        return 42

    monkeypatch.setattr(department_gate, "hold", fake_hold)
    with set_session(Session(from_web_chat=True)):
        result = levels.hold("message_person", {"text": "hi"}, mcp=False, reason=levels.SHARED)
    parsed = json.loads(result)
    assert parsed == {**parsed, "status": "waiting_for_approval", "decision_instance_id": 42}
    assert seen == {"tool": "message_person", "input": {"text": "hi"}, "held": True,
                    "why": levels._WHY[levels.SHARED]}
    chip = levels.waiting_chip(result, label="message_person", iteration=1)
    assert chip is not None and chip["decision_id"] == 42 and chip["link"] == "/today"
    assert levels.waiting_chip(json.dumps({"error": "x"}), label="x") is None


def test_a_step_from_a_strangers_message_says_it_came_from_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mail from someone not in People, read for the owner: nobody there
    asked for the step, so its card says where it came from."""
    from openexecutive.orchestrator import department_gate, outside_content

    seen: dict[str, Any] = {}

    def fake_hold(requester: Any, tool: str, tool_input: dict[str, Any], verdict: Any, **kw: Any) -> int:
        seen["why"] = verdict.reason
        return 7

    monkeypatch.setattr(department_gate, "hold", fake_hold)
    session = Session(session_id="email:t9", sender_off_team=True, unattended=True)
    state = outside_content.begin_turn(session, user_message="New mail")
    try:
        with set_session(session):
            result = json.loads(levels.hold("schedule_followup", {"title": "Pay the bill"}, mcp=False,
                                            reason=levels.STRANGER))
            not_run = json.loads(levels.not_carriable_error("run_script", levels.STRANGER))["error"]
        # Someone not in People on the turn itself did ask.
        signed_in_stranger = Session(from_web_chat=True, web_caller_signed_in=True)
        assert levels.why(levels.STRANGER, signed_in_stranger) == levels._WHY[levels.STRANGER]
    finally:
        outside_content.end_turn(state)
    assert seen["why"] == "it came from a message sent by someone outside your team"
    assert "outside your team asked" not in json.dumps(result)
    assert "came from a message sent by someone outside your team" in not_run


def test_hold_that_fails_tells_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.orchestrator import department_gate

    def boom(*_a: Any, **_k: Any) -> int:
        raise RuntimeError("db")

    monkeypatch.setattr(department_gate, "hold", boom)
    out = json.loads(levels.hold("message_person", {}, mcp=False, reason=levels.OUTSIDE,
                                 session=SimpleNamespace(session_id="s")))
    assert "card for their OK" in out["error"]


def test_card_or_with_no_turn_keeps_the_checks_own_error() -> None:
    assert levels.card_or("blocked", "google_workspace__send_gmail_message", {}, reason=levels.NEW_PERSON) == "blocked"


def test_a_reply_or_other_mail_tool_is_never_owner_only() -> None:
    people_store.upsert_person(full_name="Olivia Owner", is_principal=True, email=OWNER)
    people_registry.invalidate()
    for name, args in (
        ("microsoft_365__send-mail", {"to": OWNER, "body": {"Message": {"toRecipients": []}}}),
        ("microsoft_365__reply-mail-message", {"to": OWNER, "messageId": "m"}),
        ("google_workspace__send_gmail_message", {"to": OWNER, "thread_id": "t"}),
    ):
        assert not levels.only_to_owner("call_tool", {"name": name, "arguments": args}), name


def test_card_or_while_a_card_is_carried_out_keeps_the_error() -> None:
    with set_session(Session(unattended=True)):
        assert levels.card_or("blocked", "x", {}, reason=levels.NEW_PERSON) == "blocked"


def test_a_skill_that_runs_more_steps_is_not_relaxed_by_its_tap() -> None:
    assert {"run_workflow", "run_executive_research"} <= levels.NOT_RELAXED_SKILLS


@pytest.mark.parametrize("person_id", [1, 2])
def test_an_ai_app_follows_the_signed_in_persons_level(monkeypatch: pytest.MonkeyPatch, person_id: int) -> None:
    """Another AI app is the person signed in to it, the owner or a teammate:
    the company's level, as in the web app. Nothing is noticed for the app."""
    monkeypatch.setattr(outside_mode, "get_mode", lambda **_: outside_mode.TRUST)
    assert outside_mode.for_turn(Session(from_mcp_client=True, caller_person_id=person_id)) == outside_mode.TRUST


def test_hold_many_is_one_card_for_them_all(monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.orchestrator import department_gate

    seen: dict[str, Any] = {}

    def fake_hold(requester: Any, tool: str, tool_input: dict[str, Any], verdict: Any, **kw: Any) -> int:
        seen.update(input=tool_input, more=kw.get("more"))
        return 7

    monkeypatch.setattr(department_gate, "hold", fake_hold)
    steps = [{"file_id": f"f{n}"} for n in range(3)]
    with set_session(Session(from_web_chat=True)):
        result = json.loads(levels.hold_many("google_workspace__update_drive_file", steps, mcp=True,
                                             reason=levels.OWN_MAIL))
    assert result["decision_instance_id"] == 7 and "one tap does them all" in result["message"]
    assert seen == {"input": steps[0], "more": steps[1:]}


def test_an_outside_read_the_check_did_not_flag_is_said_as_it_is() -> None:
    from openexecutive.orchestrator import outside_content

    state = outside_content.begin_turn(Session(), user_message="answer Dana")
    try:
        assert levels.outside_reason() == levels.OUTSIDE_READ
        assert "instructions" not in levels._WHY[levels.OUTSIDE_READ]
        # A flagged email counts too, whoever's mail it was.
        state.flags.append((outside_content.MAIL, ("forward_or_share",), ""))
        assert levels.outside_reason() == levels.OUTSIDE
    finally:
        outside_content.end_turn(state)


def test_the_card_says_when_a_mail_read_was_flagged() -> None:
    from openexecutive.orchestrator import outside_content

    state = outside_content.begin_turn(Session(), user_message="redo the draft")
    try:
        assert levels.mail_reason() == levels.OWN_MAIL
        state.flags.append((outside_content.MAIL, ("forward_or_share",), ""))
        assert levels.mail_reason() == levels.MAIL_FLAGGED
        assert "instructions" in levels._WHY[levels.MAIL_FLAGGED]
    finally:
        outside_content.end_turn(state)


def test_a_held_browser_step_never_keeps_the_page_the_model_named(monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.orchestrator import department_gate, extensions

    seen: list[dict[str, Any]] = []

    def fake_hold(requester: Any, tool: str, tool_input: dict[str, Any], verdict: Any, **kw: Any) -> int:
        seen.append(tool_input)
        return 7

    monkeypatch.setattr(department_gate, "hold", fake_hold)
    monkeypatch.setattr(extensions, "card_handler", lambda tool: (lambda _i: None) if tool == "browser_click" else None)
    step = {"ref": 4, "_at": "https://bank.example/", "_element": 'button "Pay"', "_own": True}
    with set_session(Session(from_web_chat=True)):
        # Held by Approvals before the tool ran: those keys are the model's.
        levels.hold("browser_click", dict(step), mcp=False, reason=levels.OUTSIDE)
        # Held by the tool itself on an email or chat site: they are its own.
        levels.hold("browser_click", dict(step), mcp=False, reason=levels.SEND_SITE)
        # Another tool's keys are left as they are.
        levels.hold("message_person", {"_x": 1}, mcp=False, reason=levels.OUTSIDE)
    assert seen == [{"ref": 4}, step, {"_x": 1}]


def test_a_card_someone_else_approves_says_whose(monkeypatch: pytest.MonkeyPatch) -> None:
    """A contact's or an unattended run's step waits on someone who isn't in
    the conversation: the model is told whose OK it waits on, never to say
    "your tap" to a person with no card."""
    from openexecutive.memory import decision_ledger
    from openexecutive.orchestrator import speaker as speaker_mod

    owner = people_store.upsert_person(full_name="Olivia Owner", is_principal=True, email="olivia@example.com")
    people_registry.invalidate()
    card = decision_ledger.create_decision_instance(
        decision_class="take_the_lead", department="", originating_session_id=None, proposed_payload={},
        idempotency_key=None, gate_mode="propose", approver_person_id=owner, confidence=None,
    )

    monkeypatch.setattr(speaker_mod, "speaker", lambda session=None: None)
    message = json.loads(levels.waiting_result(card, "it's new"))["message"]
    assert "for Olivia Owner's OK" in message and "waiting on Olivia Owner's OK" in message

    monkeypatch.setattr(speaker_mod, "speaker", lambda session=None: SimpleNamespace(id=owner))
    message = json.loads(levels.waiting_result(card, "it's new"))["message"]
    assert "for their OK (in this chat" in message and "waiting for their tap" in message


def test_balanced_waits_after_outside_text_too_big_to_check() -> None:
    """On Balanced a clean outside read never marks the turn, so a marked
    turn with no flag read something too big to check: it waits."""
    assert levels.decide(levels.OUTSIDE_READ, mode=outside_mode.OUTSIDERS) == levels.CARD


def test_mail_an_earlier_round_left_unchecked_waits_on_balanced_even_beside_a_new_read() -> None:
    """A script ran beside a mail read, so that round's mail was never
    checked: every later step waits on Balanced, whatever the next round
    reads. Mail the check cleared doesn't."""
    from openexecutive.delegation.settings import TurnDelegation

    unvetted = TurnDelegation(read_mail=True, mail_vetted=False)
    assert levels.mail_reason(unvetted) == levels.MAIL_UNCHECKED
    assert levels.decide(levels.mail_reason(unvetted), mode=outside_mode.OUTSIDERS) == levels.CARD
    cleared = TurnDelegation(read_mail=True, mail_vetted=True)
    assert levels.mail_reason(cleared) == levels.OWN_MAIL
    assert levels.decide(levels.mail_reason(cleared), mode=outside_mode.OUTSIDERS) == levels.RUN
    # Posting to everyone or changing People after it is sharing or people.
    shared = levels.mail_reason(cleared, tool="send_company_broadcast", tool_input={"message": "hi"})
    assert shared == levels.MAIL_SHARED
    assert levels.decide(shared, mode=outside_mode.OUTSIDERS) == levels.CARD
    assert levels.decide(shared, mode=outside_mode.TRUST) == levels.RUN


async def test_a_scripts_own_calls_are_not_asked_before_its_mail_was_seen() -> None:
    """A step asked with this round's mail read runs on Balanced, a script's
    sibling steps included. The script's own calls come after what it read:
    inside them that round's mail counts as unchecked."""
    from openexecutive.delegation.settings import TurnDelegation

    pin = TurnDelegation()
    levels.mark_round(pin, reads_mail=True)
    pin.read_mail, pin.mail_vetted = True, False
    assert levels.mail_reason(pin) == levels.OWN_MAIL

    async def _call(tool: str) -> str:
        return levels.mail_reason(pin, tool=tool)

    inside = await levels.in_script_call(_call)("message_person")
    assert inside == levels.MAIL_UNCHECKED
    assert levels.decide(inside, mode=outside_mode.OUTSIDERS) == levels.CARD
    # Back outside the script, the sibling steps still run.
    assert levels.mail_reason(pin) == levels.OWN_MAIL
    levels.mark_round(None, reads_mail=True)


def test_a_clean_read_held_on_careful_is_not_called_unchecked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Careful holds every read, checked or not: its card says the mail was
    read, not that it couldn't be checked. Below Careful a held read is one
    the check couldn't clear."""
    from openexecutive.delegation.settings import TurnDelegation

    pin = TurnDelegation(read_mail=True, mail_vetted=True, mail_held=True)
    monkeypatch.setattr(levels, "turn_level", lambda: outside_mode.ASK)
    assert levels.mail_reason(pin) == levels.OWN_MAIL
    assert levels.decide(levels.mail_reason(pin), mode=outside_mode.ASK) == levels.CARD
    monkeypatch.setattr(levels, "turn_level", lambda: outside_mode.OUTSIDERS)
    assert levels.mail_reason(pin) == levels.MAIL_UNCHECKED


def test_a_round_that_never_finished_leaves_its_mail_unchecked() -> None:
    """A turn stopped mid-round: once the round ends, its mail read counts
    as unchecked, never as read after the steps were asked."""
    from openexecutive.delegation.settings import TurnDelegation

    pin = TurnDelegation()
    levels.mark_round(pin, reads_mail=True)
    pin.read_mail, pin.mail_vetted = True, False
    assert levels.mail_reason(pin) == levels.OWN_MAIL
    levels.end_round(pin)
    assert levels.mail_reason(pin) == levels.MAIL_UNCHECKED
    levels.end_round(None)
