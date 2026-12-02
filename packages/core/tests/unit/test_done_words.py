"""How a Done for you row reads: what was done, for whom, as done."""

from __future__ import annotations

import pytest

from openexecutive.briefing import done_words


@pytest.mark.parametrize(("line", "done"), [
    ("Send a text (after a yes)", "Sent a text"),
    ("Text JR (4075550100)", "Texted JR"),
    ("Text Dana Ruiz (+1 407 555 0100) (after a yes)", "Texted Dana Ruiz"),
    ("Email Leo Park", "Emailed Leo Park"),
    ("Message Riley Park", "Messaged Riley Park"),
    ("Messaged Riley Park", "Messaged Riley Park"),
    ("Follow up Dec 2, 9:00 AM: Atrium Health visit", "Set a follow-up for Dec 2, 9:00 AM: Atrium Health visit"),
    ("Follow up: the visit", "Set a follow-up: the visit"),
    ("Write 6 rows to Launch tracker (Google Sheets)", "Wrote 6 rows to Launch tracker (Google Sheets)"),
    ("Sender of the note", "Sender of the note"),
    ("Kept your contacts up to date", "Kept your contacts up to date"),
])
def test_a_steps_line_reads_as_done(line: str, done: str) -> None:
    assert done_words.did(line) == done


def test_a_yes_is_a_note_not_part_of_the_line() -> None:
    assert done_words.split_yes("Email Dana Price (after a yes)") == ("Email Dana Price", True)
    assert done_words.split_yes("Email Dana Price") == ("Email Dana Price", False)


def test_an_approved_text_says_what_it_said() -> None:
    title = done_words.step("send_text", {"to": "4075550100", "text": "Running  ten minutes late"}, "Text JR (4075550100)")
    assert title == "Texted JR: “Running ten minutes late”"
    long = done_words.step("send_text", {"text": "word " * 60}, "Send a text")
    assert long.startswith("Sent a text: “word word") and long.endswith("…”") and len(long) < 120
    assert done_words.step("send_text", {}, "Send a text") == "Sent a text"
    assert done_words.step(
        "google_workspace__send_gmail_message", {"subject": "Re: Dock", "body": "Hi Dana"}, "Email Dana Price",
    ) == "Emailed Dana Price: Re: Dock"


def test_where_it_went_from() -> None:
    said = {"executive": "Ada"}
    assert done_words.sent_from(own_mailbox=False, own_device=True, mailed=False, sent=True, **said) == "your phone"
    assert done_words.sent_from(own_mailbox=True, own_device=False, mailed=True, sent=True, **said) == "your mailbox"
    assert done_words.sent_from(own_mailbox=False, own_device=False, mailed=True, sent=True, **said) == "Ada’s mailbox"
    assert done_words.sent_from(own_mailbox=False, own_device=False, mailed=False, sent=True, **said) == "Ada"
    assert done_words.sent_from(own_mailbox=False, own_device=False, mailed=False, sent=False, **said) == ""
    assert done_words.sent_from(
        own_mailbox=False, own_device=False, mailed=False, sent=True, device_of="Curt Hale", **said,
    ) == "Curt Hale’s phone"


def test_brackets_that_are_not_a_phone_number_stay() -> None:
    assert done_words.did("Write 6 rows to Budget (2025-2026)") == "Wrote 6 rows to Budget (2025-2026)"
    assert done_words.did("Update the plan (2026-12-02)") == "Updated the plan (2026-12-02)"
    assert done_words.did("Text JR (4075550100)") == "Texted JR"
    assert done_words.did("Follow up with Pat") == "Follow up with Pat"


def test_a_text_handed_to_a_phone_on_a_yes_is_queued_not_sent() -> None:
    said = {"to": "Dana Ruiz", "text": "Running late"}
    assert done_words.step("send_text", said, "Text Dana Ruiz", queued=True) == "Queued a text to Dana Ruiz: “Running late”"
    assert done_words.step("send_text", said, "Text Dana Ruiz") == "Texted Dana Ruiz: “Running late”"
    assert done_words.step("send_text", {"text": "Running late"}, "Send a text", queued=True) == (
        "Queued a text: “Running late”"
    )


@pytest.mark.parametrize(("line", "done"), [
    ("Follow up daily from Dec 2, 9:00 AM: standup notes", "Set a daily follow-up from Dec 2, 9:00 AM: standup notes"),
    ("Follow up weekly: the pipeline", "Set a weekly follow-up: the pipeline"),
    ("Follow up monthly from Jan 1, 8:00 AM: the close", "Set a monthly follow-up from Jan 1, 8:00 AM: the close"),
    ("Follow up repeating: the check", "Set a repeating follow-up: the check"),
])
def test_a_repeating_follow_up_says_so(line: str, done: str) -> None:
    assert done_words.did(line) == done
