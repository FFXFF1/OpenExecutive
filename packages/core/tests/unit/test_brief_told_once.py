"""The morning brief's fixes: closed cards, whose list a card is on, lines
from chats told once, notes that name nobody, and card links on the wrong
line."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from openexecutive.alerts import card_refs
from openexecutive.briefing import brief_requests, brief_state

# --------------------------------------------------------------------------- #
# Lines raised from chats: told once
# --------------------------------------------------------------------------- #


def _raise(db: Path, text: str, *, kind: str = brief_requests.KIND_RAISE, person: int = 1) -> int:
    row, why = brief_requests.place(kind, text, source_quote="q", person_id=person, db_path=db)
    assert row is not None, why
    return row.id


def test_a_raised_line_a_brief_told_is_left_out_of_the_next(tmp_path: Path) -> None:
    db = tmp_path / "br.db"
    rid = _raise(db, "The booking details are still not retrieved. Want me to try again?")
    first, _ = brief_requests.render_parts(1, told={}, db_path=db)
    assert "booking details" in first

    told = brief_requests.told_states(1, {}, "- The booking details still aren't retrieved.", db_path=db)
    assert told == {brief_requests.ask_key(rid): "told"}
    again, _ = brief_requests.render_parts(1, told=told, db_path=db)
    assert again == ""
    # Kept as told while it is in force, whatever the next brief says.
    assert brief_requests.told_states(1, told, "Nothing about it.", db_path=db) == told
    # Without what was told (Home's header), it still shows.
    assert "booking details" in brief_requests.render_parts(1, db_path=db)[0]


def test_a_brief_for_no_one_keeps_what_was_told(tmp_path: Path) -> None:
    told = {"ask:12": "told", "card:5": "abc"}
    assert brief_requests.told_states(None, told, "anything", db_path=tmp_path / "br.db") == {"ask:12": "told"}


def test_a_line_the_brief_left_out_stays_untold(tmp_path: Path) -> None:
    db = tmp_path / "br.db"
    _raise(db, "Jamie's contact name may be misspelled. Want me to change it?")
    assert "told" not in brief_requests.told_states(1, {}, "**Do today**\n1. Sign the lease.", db_path=db).values()


def test_an_unrelated_brief_with_the_same_boilerplate_tells_nothing(tmp_path: Path) -> None:
    db = tmp_path / "br.db"
    _raise(db, "You said the vendor invoice was handled. Want me to close it?")
    _raise(db, "I can't confirm a web search ran for the hiring tips. Want me to search and check them?")
    said = (
        "- Sam said the launch post is flat. Want me to nudge him?\n"
        "- I can't confirm the search for venues ran. Want me to check?"
    )
    assert "told" not in brief_requests.told_states(1, {}, said, db_path=db).values()


def test_a_short_line_can_be_told(tmp_path: Path) -> None:
    db = tmp_path / "br.db"
    rid = _raise(db, "You said Priya had it. Want me to check?")
    told = brief_requests.told_states(1, {}, "- You said Priya had it. Want me to check?", db_path=db)
    assert told == {brief_requests.ask_key(rid): "told"}


def test_a_line_the_context_never_showed_stays_untold(tmp_path: Path) -> None:
    db = tmp_path / "br.db"
    _raise(db, "You said the Acme invoice was paid. Want me to close it?")
    said = "- The Acme invoice card is still open."
    assert "told" not in brief_requests.told_states(1, {}, said, rendered="NEEDS YOU: Acme invoice", db_path=db).values()


def test_a_card_on_the_same_subject_doesnt_tell_the_line(tmp_path: Path) -> None:
    db = tmp_path / "br.db"
    line = "You said the vendor invoice was handled. Want me to close it?"
    rid = _raise(db, line)
    rendered = f"NEEDS YOU:\n- Vendor invoice from Acme is overdue (close it once paid)\n\nRAISE:\n- {line}"
    card_only = "**Needs you**\n1. Vendor invoice from Acme is overdue: close it once the payment clears."
    assert "told" not in brief_requests.told_states(1, {}, card_only, rendered=rendered, db_path=db).values()
    raised = card_only + "\n\nYou said the vendor invoice was handled. Should I close it?"
    assert brief_requests.told_states(1, {}, raised, rendered=rendered, db_path=db) == {
        brief_requests.ask_key(rid): "told"
    }


def test_a_line_brought_up_again_in_new_words_is_raised_again(tmp_path: Path) -> None:
    db = tmp_path / "br.db"
    line = "You said the vendor invoice was handled. Want me to close it?"
    row, _ = brief_requests.place(
        brief_requests.KIND_RAISE, line, source_quote="q", person_id=1, session_id="s1", db_path=db
    )
    assert row is not None
    rid = row.id
    told = {brief_requests.ask_key(rid): "told"}
    assert brief_requests.render_parts(1, told=told, db_path=db)[0] == ""
    # The same chat reviewed again: the same words, still told.
    for quote in ("q", "another excerpt"):
        again, why = brief_requests.place(
            brief_requests.KIND_RAISE, line, source_quote=quote, person_id=1, session_id="s1", db_path=db
        )
        assert again is None and why == brief_requests.ALREADY
    # The person raised it again in another chat: a new, untold line.
    new, why = brief_requests.place(
        brief_requests.KIND_RAISE, line, source_quote="the invoice is done", person_id=1, session_id="s2", db_path=db
    )
    assert new is not None and why == "" and new.id != rid
    assert line in brief_requests.render_parts(1, told=told, db_path=db)[0]
    assert [r.id for r in brief_requests.active(db_path=db)] == [new.id]


def test_a_line_whose_words_are_all_on_a_card_is_told_when_asked(tmp_path: Path) -> None:
    db = tmp_path / "br.db"
    line = "You said the vendor invoice was paid. Want me to close it?"
    rid = _raise(db, line)
    rendered = f"NEEDS YOU:\n- Vendor invoice overdue (needs: close it once paid)\n\nRAISE:\n- {line}"
    card_only = "1. Vendor invoice overdue: close it once paid."
    assert "told" not in brief_requests.told_states(1, {}, card_only, rendered=rendered, db_path=db).values()
    asked = card_only + "\nYou said the vendor invoice was paid, so should I close it?"
    assert brief_requests.told_states(1, {}, asked, rendered=rendered, db_path=db) == {
        brief_requests.ask_key(rid): "told"
    }


def test_the_fingerprint_moves_only_for_a_line_to_tell(tmp_path: Path) -> None:
    db = tmp_path / "br.db"
    assert brief_requests.in_force_key(1, db_path=db) == ""
    rid = _raise(db, "You said the Acme invoice was paid. Want me to close it?")
    key = brief_requests.in_force_key(1, db_path=db)
    assert key.endswith(str(rid))
    _raise(db, "Leave the parking statement out of my brief", kind=brief_requests.KIND_LEAVE_OUT)
    assert brief_requests.in_force_key(1, db_path=db) == key
    # A line filed and taken back before any brief: no news.
    gone = _raise(db, "You said the Lakeside lease was signed. Want me to file it?")
    assert brief_requests.remove(gone, db_path=db)
    assert brief_requests.in_force_key(1, db_path=db) == key
    # One filed again from another chat replaces the old row: news.
    again, _ = brief_requests.place(
        brief_requests.KIND_RAISE, "You said the Acme invoice was paid. Want me to close it?",
        source_quote="other", person_id=1, session_id="s2", db_path=db,
    )
    assert again is not None and brief_requests.in_force_key(1, db_path=db) != key
    assert rid != again.id
    # A delivered brief left it out: news once, so the next brief says it.
    before = brief_requests.in_force_key(1, db_path=db)
    brief_requests.mark_seen(
        {brief_requests.ask_key(again.id): brief_requests.SEEN, "card:9": "x"}, db_path=db
    )
    seen_key = brief_requests.in_force_key(1, db_path=db)
    assert seen_key == f"{before}; left out: {again.id}"
    # That brief tells it: no news again.
    brief_requests.mark_seen({brief_requests.ask_key(again.id): brief_requests.TOLD}, db_path=db)
    assert brief_requests.in_force_key(1, db_path=db) == seen_key
    # Then it is taken back: the key stays, not back to an older line, across briefs.
    assert brief_requests.remove(again.id, db_path=db)
    assert brief_requests.in_force_key(1, db_path=db) == seen_key
    brief_requests.mark_seen({}, db_path=db)  # the next brief has nothing of it
    assert brief_requests.in_force_key(1, db_path=db) == seen_key
    # Filed and taken back between two briefs: still no news.
    brief = _raise(db, "You said the Lakeside keys came back. Want me to note it?")
    assert brief_requests.remove(brief, db_path=db)
    assert brief_requests.in_force_key(1, db_path=db) == seen_key


def test_two_connections_adding_the_seen_column_at_once_both_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    db = tmp_path / "br.db"
    brief_requests._connect(db).close()  # the column is there already
    real_connect = sqlite3.connect

    class _Stale:
        """A connection that read the columns before another added one."""

        def __init__(self, conn: sqlite3.Connection) -> None:
            self._conn = conn

        def execute(self, sql: str, *args: Any) -> Any:
            if sql.startswith("PRAGMA table_info"):
                return [r for r in self._conn.execute(sql, *args) if r[1] != "seen_at"]
            return self._conn.execute(sql, *args)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._conn, name)

        def __setattr__(self, name: str, value: Any) -> None:
            if name == "_conn":
                object.__setattr__(self, name, value)
            else:
                setattr(self._conn, name, value)

    monkeypatch.setattr(brief_requests.sqlite3, "connect", lambda *a, **k: _Stale(real_connect(*a, **k)))
    conn = brief_requests._connect(db)  # no "duplicate column" error
    conn.close()


def test_a_leave_out_line_is_never_told_away(tmp_path: Path) -> None:
    db = tmp_path / "br.db"
    rid = _raise(db, "the Halcyon renewal", kind=brief_requests.KIND_LEAVE_OUT)
    _, leave = brief_requests.render_parts(1, told={brief_requests.ask_key(rid): "told"}, db_path=db)
    assert "Halcyon" in leave
    assert brief_requests.told_states(1, {}, "the Halcyon renewal", db_path=db) == {}


def test_a_put_right_line_that_asks_is_not_stored_as_done(tmp_path: Path) -> None:
    db = tmp_path / "br.db"
    row, _ = brief_requests.place(
        brief_requests.KIND_FIXED,
        "I can't confirm a web search ran for the hiring tips. Want me to search and check them?",
        source_quote="q", person_id=1, db_path=db,
    )
    assert row is None


# --------------------------------------------------------------------------- #
# Whose list a card is on
# --------------------------------------------------------------------------- #


def _card(alert_id: int, routed: int | None, headline: str = "Third-party post claims a release") -> dict[str, Any]:
    return {
        "alert_id": alert_id, "headline": headline, "suggested_action": "Email Sam",
        "routed_to_person_id": routed, "created_at": "2026-01-01T00:00:00+00:00",
    }


def test_a_teammates_card_says_whose_it_is_and_has_no_link(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(card_refs, "_base", lambda: "https://app.example")
    from openexecutive.people import store as people_store

    monkeypatch.setattr(
        people_store, "get_person",
        lambda pid, db_path=None: SimpleNamespace(full_name="Sam Rivera") if pid == 12 else None,
    )
    owners = brief_state.CardOwners(1)
    assert owners.with_link(_card(875, 12)) == " [on Sam Rivera's list, not the reader's]"
    assert owners.with_link(_card(824, 1)) == " — link: https://app.example/?card=824"
    assert owners.with_link(_card(861, None)) == " — link: https://app.example/?card=861"
    lines = brief_state.carried_lines([_card(875, 12)], datetime(2026, 1, 3, tzinfo=UTC), owners=owners)
    assert "Sam Rivera's list" in lines[0] and "link:" not in lines[0]


def test_the_brief_context_marks_a_teammates_card_and_words_the_next_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openexecutive.briefing.narrative import render_briefing_context
    from openexecutive.people import store as people_store

    monkeypatch.setattr(
        people_store, "get_person",
        lambda pid, db_path=None: SimpleNamespace(full_name="Sam Rivera") if pid == 12 else None,
    )
    monkeypatch.setattr(brief_state, "principal_person_id", lambda: 1)
    card = {
        **_card(875, 12), "created_at": datetime.now(UTC).isoformat(),
        "recommended_move": "route", "review_verdict": "routed",
    }
    text = render_briefing_context(
        period_label="2026-12-03",
        today_data={"departments": [], "people": [], "proposals": [card]},
        activity=[], since=datetime.now(UTC) - timedelta(hours=1),
    )
    assert "[on Sam Rivera's list, not the reader's]" in text
    assert "next move: route" not in text
    # The review already routed it: the brief says so, not that it will.
    assert "(my review: I passed it to whoever should handle it)" in text
    assert "I plan to" not in text and "my next step" not in text

    # Told before and unchanged, or rewritten overnight: still Sam's, still
    # no link.
    from openexecutive.briefing.narrative import _already_told_lines

    owners = brief_state.CardOwners(1)
    told_line = _already_told_lines([card], datetime.now(UTC), owners)[0]
    assert "[on Sam Rivera's list, not the reader's]" in told_line and "card=" not in told_line
    rewritten = {**card, "review_verdict": "changed", "reviewed_at": datetime.now(UTC).isoformat(),
                 "review_note": "Now about the March claim"}
    lines = brief_state.rewritten_lines([rewritten], datetime.now(UTC) - timedelta(hours=1), owners=owners)
    assert lines and "Sam Rivera's list" in lines[0] and "card=" not in lines[0]

    escalated = {**card, "recommended_move": "escalate"}
    text = render_briefing_context(
        period_label="2026-12-03",
        today_data={"departments": [], "people": [], "proposals": [escalated]},
        activity=[], since=datetime.now(UTC) - timedelta(hours=1),
    )
    assert "(needs a decision) [on Sam Rivera's list, not the reader's]" in text
    assert "reader's decision" not in text


# --------------------------------------------------------------------------- #
# Card links only on their own line
# --------------------------------------------------------------------------- #


def test_a_card_link_on_a_line_about_something_else_is_dropped() -> None:
    cards = card_refs.card_words([
        {"alert_id": 824, "headline": "Open Executive v0.8.1 release notes", "suggested_action": "Review the notes"},
        {"alert_id": 861, "headline": "Sam's launch post is flat", "suggested_action": ""},
    ])
    text = (
        "- Sign in to the rental site so I can pull the booking. [Approve](https://a.x/?card=824&company=c)\n"
        "- The v0.8.1 release notes are waiting on your review. [Review](https://a.x/?card=824&company=c)\n"
        "- Sam's launch post is flat at 900 reactions. [Review](https://a.x/?card=861)\n"
        "- Something about card nine. [Open](https://a.x/?card=999)"
    )
    out = card_refs.drop_misplaced_card_links(text, cards).splitlines()
    assert out[0] == "- Sign in to the rental site so I can pull the booking."
    assert out[1].endswith("[Review](https://a.x/?card=824&company=c)")
    assert out[2].endswith("[Review](https://a.x/?card=861)")
    assert out[3].endswith("[Open](https://a.x/?card=999)")  # not a card it knows: left alone


def test_a_card_named_by_its_headline_as_the_link_keeps_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(card_refs, "_base", lambda: "https://app")
    cards = {5: ["Vendor invoice", "Pay it"]}
    text = "I closed the [“Vendor invoice”](https://app/?card=5) card yesterday."
    assert card_refs.drop_misplaced_card_links(text, cards) == text


def test_a_dropped_link_inside_a_sentence_keeps_its_words() -> None:
    cards = {824: ["Open Executive v0.8.1 release notes", "Review the notes"]}
    text = "Please [check the site sign-in](https://a.x/?card=824) before 10am."
    assert card_refs.drop_misplaced_card_links(text, cards) == "Please check the site sign-in before 10am."


def test_a_link_on_its_own_line_under_its_card_keeps_it() -> None:
    cards = {5: ["Vendor invoice from Acme", "Approve the payment"]}
    text = "- **Vendor invoice from Acme** is overdue\n  [Review](https://a.x/?card=5)\n"
    assert card_refs.drop_misplaced_card_links(text, cards) == text
    nested = "- **Vendor invoice from Acme** is overdue\n  - [Review](https://a.x/?card=5)"
    assert card_refs.drop_misplaced_card_links(nested, cards) == nested
    other = "- Site sign-in needs you\n  [Review](https://a.x/?card=5)\n"
    assert card_refs.drop_misplaced_card_links(other, cards) == "- Site sign-in needs you\n"
    nested_other = "- Site sign-in needs you\n  - [Review](https://a.x/?card=5)"
    assert card_refs.drop_misplaced_card_links(nested_other, cards) == "- Site sign-in needs you"


def test_a_button_at_the_end_goes_and_a_word_in_a_sentence_stays() -> None:
    cards = {7: ["Release notes for 2.0", "Publish the notes"]}
    drop = card_refs.drop_misplaced_card_links
    assert drop("- The site sign-in works again. [Read it](https://a.x/?card=7)", cards) == (
        "- The site sign-in works again."
    )
    assert drop("you can [approve](https://a.x/?card=7) it today.", cards) == "you can approve it today."


def test_a_short_line_about_its_own_card_keeps_the_link() -> None:
    cards = {
        5: ["Vendor invoice from Acme overdue", "Pay the Acme invoice"],
        7: ["Release notes for v2.3", "Publish them"],
    }
    drop = card_refs.drop_misplaced_card_links
    for line in (
        "- Pay Acme today [Review](https://a.x/?card=5)",
        "1. **Acme** — [Review](https://a.x/?card=5)",
        "- Publish v2.3 notes: [Open](https://a.x/?card=7)",
        "- The invoices are late [Review](https://a.x/?card=5)",
    ):
        assert drop(line, cards) == line
    expense = {824: ["Expense approval: $450 team dinner", "Approve or reject the expense"]}
    for line in (
        "- Approve Sam's request. [Review](https://a.x/?card=824)",
        "- Sam's approval is waiting [Approve](https://a.x/?card=824)",
    ):
        assert drop(line, expense) == line
    # The button's own word is not the line naming the card.
    assert drop("- Sign in to the rental site [Approve](https://a.x/?card=824)", expense) == (
        "- Sign in to the rental site"
    )
    # The verb a card's action opens with names no card.
    notes = {5: ["Release notes for v2.4", "Review and approve the draft"]}
    assert "card=5" not in drop("1. Review the site sign-in issue [Review](https://a.x/?card=5)", notes)
    assert "card=5" not in drop("1. Approve the sign-in fix [Open](https://a.x/?card=5)", notes)
    assert "card=5" in drop("1. Approve the v2.4 draft [Open](https://a.x/?card=5)", notes)
    for action, line in (
        ("Review and send", "- Send the deck to Kim [Review](https://a.x/?card=1)"),
        ("Sign it", "- The site sign-in is broken, fix it today [Review](https://a.x/?card=1)"),
        ("Call Bob", "- Call the landlord about the leak [Review](https://a.x/?card=1)"),
    ):
        assert "card=1" not in drop(line, {1: ["Vendor invoice from Acme", action]})
    assert "card=1" in drop("- Bob is waiting [Review](https://a.x/?card=1)", {1: ["Vendor invoice", "Call Bob"]})
    # A short name on the card counts, whole.
    sam = {5: ["Expense report from Sam Rivera", "Approve the expense report"]}
    for line in (
        "1. Sam is waiting on you [Review](https://a.x/?card=5)",
        "1. Sam needs a yes on his $420 dinner [Approve](https://a.x/?card=5)",
    ):
        assert drop(line, sam) == line
    assert "card=5" not in drop("1. Samantha's lease is up [Review](https://a.x/?card=5)", sam)
    # A possessive name, a short word beside it, a name that opens it.
    kim = {6: ["Kim's NDA", "Sign it"], 5: ["Sam needs the Q3 budget signed off", "Approve the budget"]}
    for line in (
        "- The NDA [Review](https://a.x/?card=6)",
        "- Kim is waiting. [Review](https://a.x/?card=6)",
        "- Sam is waiting on you. [Review](https://a.x/?card=5)",
    ):
        assert drop(line, kim) == line
    # A short verb opening it, or what it needs, names no card.
    pay = {6: ["Pay Sam's invoice", "Pay it by Friday"]}
    assert "card=6" not in drop("1. Pay the landlord [Review](https://a.x/?card=6)", pay)
    assert "card=6" in drop("1. Sam sent it again [Review](https://a.x/?card=6)", pay)
    # A short headline goes by its short words, whole; a card with no word
    # to judge by keeps its link.
    crm = {5: ["CRM bug in API", "Fix it"], 6: ["", ""]}
    assert drop("- CRM bug in API: fix it today [Review](http://x/?card=5)", crm) == (
        "- CRM bug in API: fix it today [Review](http://x/?card=5)"
    )
    assert drop("- The rapid launch [Review](http://x/?card=5)", crm) == "- The rapid launch"
    assert drop("- Anything at all [Review](http://x/?card=6)", crm) == (
        "- Anything at all [Review](http://x/?card=6)"
    )
    # A line about something else still loses it: "v2.30" is not "v2.3".
    assert drop("- Ship v2.30 [Open](https://a.x/?card=7)", cards) == "- Ship v2.30"


def test_a_dropped_button_takes_what_wrapped_it() -> None:
    cards = {9: ["Release notes for 2.0", "Publish the notes"]}
    drop = card_refs.drop_misplaced_card_links
    assert drop("- Pay the vendor ([Review](https://a.x/?card=9)).", cards) == "- Pay the vendor."
    assert drop("- Pay the vendor — [Review](https://a.x/?card=9)", cards) == "- Pay the vendor"
    assert drop("- Pay the vendor: [Review](https://a.x/?card=9)", cards) == "- Pay the vendor"
    assert drop("- Pay the vendor. [Pay now](https://a.x/?card=9)", cards) == "- Pay the vendor."
    # A link that ends a sentence keeps its words.
    assert drop("- Your call with Sam moved, the agenda is [in the doc](https://a.x/?card=9).", cards) == (
        "- Your call with Sam moved, the agenda is in the doc."
    )


def test_each_link_on_a_line_goes_with_its_own_words() -> None:
    cards = {5: ["Vendor invoice from Acme overdue", "Pay the Acme invoice"],
             7: ["Site sign-in broken", "Reset the SSO config"]}
    drop = card_refs.drop_misplaced_card_links
    line = "- Payroll: [Review](https://a.x/?card=7) and the Acme invoice [Review](https://a.x/?card=5)"
    assert drop(line, cards) == "- Payroll: and the Acme invoice [Review](https://a.x/?card=5)"
    both = (
        "- The Acme invoice and the site sign-in both need you: "
        "[Review](https://a.x/?card=5) [Open](https://a.x/?card=7)"
    )
    assert drop(both, cards) == both
    swapped = "- The site sign-in [Review](https://a.x/?card=5), the Acme invoice [Open](https://a.x/?card=7)"
    assert drop(swapped, cards) == "- The site sign-in, the Acme invoice"
    right = "- The site sign-in is broken [Review](https://a.x/?card=7), pay the Acme invoice [Open](https://a.x/?card=5)"
    assert drop(right, cards) == right


def test_a_link_under_a_multi_line_item_goes_with_the_item() -> None:
    cards = {7: ["Invoice 123 overdue", "Pay invoice"], 9: ["Release notes for 2.0", "Publish the notes"]}
    drop = card_refs.drop_misplaced_card_links
    item = "- **Invoice 123 overdue**\n  Pay it today.\n  [Review](https://a.x/?card=7)"
    assert drop(item, cards) == item
    other = "- **Invoice 123 overdue**\n  Pay it today.\n  [Review](https://a.x/?card=9)"
    assert "card=9" not in drop(other, cards)
    # A loose list: the item goes on past a blank line.
    loose = "1. **Invoice 123 overdue**, pay it today\n\n   [Review](https://a.x/?card=7)"
    assert drop(loose, cards) == loose
    # A new item starts fresh: the one above doesn't vouch for it.
    two = "- **Invoice 123 overdue**\n- The site sign-in works again. [Review](https://a.x/?card=7)"
    assert "card=7" not in drop(two, cards)
    # An unindented line is its own paragraph.
    para = "Invoice 123 is overdue.\nThe site sign-in works again. [Review](https://a.x/?card=7)"
    assert "card=7" not in drop(para, cards)


def test_text_without_card_links_comes_back_unchanged() -> None:
    assert card_refs.drop_misplaced_card_links("Quiet day.", {1: ["x"]}) == "Quiet day."


# --------------------------------------------------------------------------- #
# Notes that name nobody, and old ones
# --------------------------------------------------------------------------- #


def test_a_note_days_past_its_date_is_asked_about_and_names_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.memory import history, history_brief

    note = SimpleNamespace(
        id=183, counterpart="", channel="chat", kind="promised", correction=None,
        quote="I'll walk through the costs with him on our daily tomorrow",
        summary="Said they will walk through the costs with him on their daily tomorrow.",
        occurred_at="2026-11-28T23:03:06+00:00", due_date="2026-11-29",
    )
    monkeypatch.setattr(history, "due_notes", lambda *_a, **_k: [note])
    block = history_brief.due_soon_block(1, date(2026, 12, 3))
    assert "past its date (2026-11-29), ask the reader if they did it:" in block.text
    assert "(don't guess who 'him', 'her' or 'them' is)" in block.text

    yesterday = SimpleNamespace(**{**note.__dict__, "due_date": "2026-12-02", "counterpart": "Sam Rivera"})
    monkeypatch.setattr(history, "due_notes", lambda *_a, **_k: [yesterday])
    block = history_brief.due_soon_block(1, date(2026, 12, 3))
    assert "overdue since 2026-12-02: " in block.text
    assert "ask the reader" not in block.text and "don't guess who" not in block.text

    # A note whose own words name the person isn't marked.
    named = SimpleNamespace(**{**note.__dict__, "counterpart": "", "quote": "I'll send the price list to Dana on Friday",
                               "summary": "Said they will send Dana the price list."})
    monkeypatch.setattr(history, "due_notes", lambda *_a, **_k: [named])
    assert "don't guess who" not in history_brief.due_soon_block(1, date(2026, 12, 3)).text

    # A correction is what the line shows, so it is what is checked.
    corrected = SimpleNamespace(**{**note.__dict__, "correction": "x", "corrected": "Walk through the costs with Dana"})
    monkeypatch.setattr(history, "due_notes", lambda *_a, **_k: [corrected])
    assert "don't guess who" not in history_brief.due_soon_block(1, date(2026, 12, 3)).text
    corrected_pronoun = SimpleNamespace(**{**named.__dict__, "correction": "x", "corrected": "Send the price list to her"})
    monkeypatch.setattr(history, "due_notes", lambda *_a, **_k: [corrected_pronoun])
    assert "don't guess who" in history_brief.due_soon_block(1, date(2026, 12, 3)).text


# --------------------------------------------------------------------------- #
# Closed cards stay out of the briefs' activity
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_the_briefs_read_activity_without_raised_cards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openexecutive.api.routes import today as today_route
    from openexecutive.api.routes.today import ActivityResponse, TodayResponse
    from openexecutive.briefing import narrative as briefing_narrative
    from openexecutive.briefing import narrative_cache
    from openexecutive.workflows.end_of_day_digest import (
        EndOfDayDigestInput,
        EndOfDayDigestWorkflow,
    )
    from openexecutive.workflows.morning_brief import MorningBriefInput, MorningBriefWorkflow

    monkeypatch.setattr(narrative_cache, "DB_PATH", tmp_path / "cache.db")
    monkeypatch.setattr(brief_state, "handled_since", lambda since, limit=20: [])
    seen: list[Any] = []

    def _activity(limit: int, since: Any = None, **kw: Any) -> ActivityResponse:
        seen.append(kw.get("include_alert_raised", True))
        return ActivityResponse(items=[])

    async def _synth(**_kw: object) -> str:
        return "BRIEF"

    monkeypatch.setattr(today_route, "_build_activity", _activity)
    monkeypatch.setattr(
        today_route, "_build_today", lambda **_kw: TodayResponse(departments=[], people=[], proposals=[]),
    )
    monkeypatch.setattr(briefing_narrative, "synthesize_briefing_narrative", _synth)
    from openexecutive.briefing import live_signals

    async def _no_calendar(*_a: object, **_k: object) -> None:
        return None

    monkeypatch.setattr(live_signals, "refresh_calendar", _no_calendar)

    [e async for e in MorningBriefWorkflow().run(MorningBriefInput(), MagicMock())]
    [e async for e in EndOfDayDigestWorkflow().run(EndOfDayDigestInput(), MagicMock())]
    assert seen and all(v is False for v in seen)


def test_the_evening_notes_are_marked_too(monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.memory import history, history_brief
    from openexecutive.workflows import end_of_day_digest

    note = SimpleNamespace(
        id=7, counterpart="", channel="chat", kind="promised", correction=None,
        quote="I'll send the deck over to him", summary="Said they will send him the deck.",
        occurred_at="2026-12-03T15:00:00+00:00", due_date=None,
    )
    monkeypatch.setattr(history, "notes_since", lambda *_a, **_k: [note])
    monkeypatch.setattr(history, "due_notes", lambda *_a, **_k: [])
    block = history_brief.noted_today_block(1, datetime(2026, 12, 3, tzinfo=UTC), date(2026, 12, 3))
    assert "(don't guess who 'him', 'her' or 'them' is)" in block.text
    from openexecutive.briefing.narrative import NOTES_RULE

    prompts = [v for k, v in vars(end_of_day_digest).items() if k.isupper() and isinstance(v, str) and "CARD" not in k]
    assert sum(NOTES_RULE in p for p in prompts) >= 2


def test_the_home_header_knows_a_review_note_is_not_the_readers_job() -> None:
    # A teammate's Right now renders "(my review: …)" and owner notes too.
    from openexecutive.briefing import narrative

    for system in (narrative.BRIEFING_NARRATIVE_SYSTEM, narrative.BRIEFING_NARRATIVE_SOLO_SYSTEM):
        assert narrative.CARD_OWNER_RULE in system
