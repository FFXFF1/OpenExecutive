"""people.you: the reader reads "you", never their own name."""

from __future__ import annotations

import pytest

from openexecutive.people.you import is_reader, names_of, title_to_reader, to_reader

RUFUS = names_of("Rufus")
DANA = names_of("Dana Lee")


@pytest.mark.parametrize(
    ("text", "reader", "want"),
    [
        ("Call to Rufus", RUFUS, "Call to you"),
        ("My call to Rufus ended, but I didn't hear how it went.", RUFUS,
         "My call to you ended, but I didn't hear how it went."),
        ("Rufus", RUFUS, "You"),
        ("Rufus's words", RUFUS, "Your words"),
        ("Notes on Rufus's plan", RUFUS, "Notes on your plan"),
        ("Rufus asked for the deck.", RUFUS, "You asked for the deck."),
        ("Rufus is out today", RUFUS, "You are out today"),
        ("Calling Rufus", RUFUS, "Calling you"),
        ("Text from Rufus", RUFUS, "Text from you"),
        ("Texted Dana from the office line.", DANA, "Texted you from the office line."),
        ("Meeting with Dana Lee and Sam", DANA, "Meeting with you and Sam"),
        ("Dana Lee's report", DANA, "Your report"),
        # A bare verb mid-sentence takes an object.
        # A command keeps the name; the sentence after it still changes.
        # A name kept anywhere (here in a command) keeps it everywhere.
        ("Reply to Rufus. Sam emailed Rufus.", RUFUS, "Reply to Rufus. Sam emailed Rufus."),
        ("Email to Rufus", RUFUS, "Email to you"),
        # Someone of theirs, in a row's title.
        ("Call to Quinton, Rufus's son", RUFUS, "Call to Quinton, your son"),
    ],
)
def test_the_reader_reads_you(text: str, reader: tuple[str, ...], want: str) -> None:
    assert to_reader(text, reader) == want


@pytest.mark.parametrize(
    ("text", "reader"),
    [
        # Someone else with the same first name, or a longer full name.
        ("Call to Dana Kim", DANA),
        ("Call to Rufus Smith", RUFUS),
        ("Email Dana Lee Park", DANA),
        # A command opening a line stays a command about them.
        ("Ask Rufus", RUFUS),
        ("Email Rufus the deck", RUFUS),
        ("Done. Ask Dana for the file", DANA),
        # Any command, wherever the name sits in it.
        ("Follow up with Rufus", RUFUS),
        ("Reply to Rufus about the invoice", RUFUS),
        ("Send the deck to Rufus", RUFUS),
        ("Please send Rufus's deck to Sam.", RUFUS),
        # A sentence that already means someone else by "you".
        ("Dana Lee wrote to you.", DANA),
        ("Rufus emailed you.", RUFUS),
        ("Dana asked you to review the deck", DANA),
        # A command not at the very start.
        ("Then ask Dana for the file", DANA),
        ("Remember to email Dana the deck", DANA),
        ("Decide whether to call Dana back", DANA),
        ("Remember to follow up with Dana", DANA),
        ("It's time to call Dana about the lease", DANA),
        # A pronoun that may point back at the name.
        ("Rufus said he would send it.", RUFUS),
        ("Dana Lee asked about her invoice.", DANA),
        ("Dana Lee booked a room for herself.", DANA),
        ("Rufus has his deck.", RUFUS),
        ("Call to Rufus about their lease", RUFUS),
        # "'s" for is/has, or a possessive with nothing after it.
        ("Rufus's waiting on the contract", RUFUS),
        ("Rufus's been asked twice", RUFUS),
        ("Dinner at Rufus's", RUFUS),
        ("The deck is Rufus's.", RUFUS),
        ("Dana's sick today", DANA),
        ("Call to José Álvarez", names_of("José Pérez")),
        ("Emailed Dana Østergaard", DANA),
        ("Call to Dana van der Berg", DANA),
        ("Called Dana de la Cruz", DANA),
        ("Dr. Dana Lee confirmed the visit", DANA),
        ("Sam replied and Dana has signed", DANA),
        ("Sam called, and Dana was out", DANA),
        ("Sam or Dana is covering", DANA),
        ("Sam and Dana has a call", DANA),
        ("Sam and Dana signs today", DANA),
        ("Sam emailed Dana.Lee@acme.com", DANA),
        ("Dana called. She wants the deck moved.", DANA),
        ("Invoice due by May 5", names_of("May Lee")),
        ("Question about Bill payment", names_of("Bill Ng")),
        ("Grant approved for the Q3 lab", names_of("Grant Lee")),
        ("Max is 40 seats per room", names_of("Max Hill")),
        ("Renewal due by June.", names_of("June")),
        ("Train from Paris delayed", names_of("Paris Hilton")),
        ("Dana replied and is waiting on the contract", DANA),
        ("Dana signed and has sent it back", DANA),
        ("Dana called and wants a reply", DANA),
        # Commands no word list holds: anything that doesn't open like a
        # statement keeps the name.
        ("Join the call with Dana", DANA),
        ("Hand the deck to Dana", DANA),
        ("Escalate to Dana", DANA),
        ("Delegate to Dana", DANA),
        ("Assign it to Dana", DANA),
        ("Sync with Dana", DANA),
        ("Catch up with Dana", DANA),
        ("Submit the report to Dana", DANA),
        ("Show the deck to Dana", DANA),
        ("Pass this to Dana", DANA),
        ("Return Dana's call", DANA),
        ("Should I reply to Dana?", DANA),
        ("Extended for Grace period", names_of("Grace")),
        ("Sam emailed Dana and Dana replied", DANA),
        ("Called Dana. Then ask Dana for the file.", DANA),
        ("Meeting at June", names_of("June Park")),
        ("Call to Dana 2", DANA),
        ("Sam and Dana's meeting", DANA),
        ("Ms. Dana Lee has the deck", DANA),
        ("Booked with Dr. Dana Lee", DANA),
        ("Dana's happy with it", DANA),
        ("Dana's sure", DANA),
        ("Dana's unavailable Friday", DANA),
        # A bare verb mid-sentence is left alone.
        ("I'll call Rufus at 9.", RUFUS),
        # A longer name, or the name inside an address.
        ("Rufusson called", RUFUS),
        ("Email to rufus@example.com", RUFUS),
        # Not the reader at all.
        ("Call to Sam", RUFUS),
        # A name mid-sentence as the subject of a present-tense verb is left
        # alone rather than guessed at.
        ("Then Rufus wants the deck", RUFUS),
    ],
)
def test_other_names_and_unsure_places_stay(text: str, reader: tuple[str, ...]) -> None:
    assert to_reader(text, reader) == text


def test_no_reader_changes_nothing() -> None:
    assert to_reader("Call to Rufus", ()) == "Call to Rufus"
    assert names_of("") == ()
    assert names_of("Dana Lee") == ("Dana Lee", "Dana")


def test_is_reader() -> None:
    assert is_reader("dana", DANA)
    assert is_reader(" Dana  Lee ", DANA)
    assert not is_reader("Sam", DANA)


def test_a_shared_first_name_counts_only_in_full(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.people import store as people_store
    from openexecutive.people.you import names_for

    monkeypatch.setattr(people_store, "DB_PATH", tmp_path / "people.db")
    people_store.initialize_db()
    lee = people_store.upsert_person(full_name="Dana Lee", email="lee@example.com")
    sam = people_store.upsert_person(full_name="Sam Reyes", email="sam@example.com")
    assert names_for(lee) == ("Dana Lee", "Dana")
    people_store.upsert_person(full_name="Dana Kim", email="kim@example.com")
    assert names_for(lee) == ("Dana Lee",)
    assert to_reader("Call to Dana", names_for(lee)) == "Call to Dana"
    assert names_for(sam) == ("Sam Reyes", "Sam")
    # Someone archived still shows in older rows, so they count too.
    old_sam = people_store.upsert_person(full_name="Sam Ito", email="ito@example.com")
    people_store.archive_person(old_sam)
    assert names_for(sam) == ("Sam Reyes",)
    assert names_for(None) == ()
    # A contact counts, and a reader with one name that someone else's
    # first name matches isn't matched at all.
    solo = people_store.upsert_person(full_name="Sammy", email="sam2@example.com")
    people_store.upsert_person(full_name="Sammy Ko", email="ko@example.com", kind="contact")
    assert names_for(solo) == ()
    people_store.upsert_person(full_name="Rufus Smith", email="rs@example.com", kind="contact")
    rufus = people_store.upsert_person(full_name="Rufus", email="rufus@example.com")
    assert names_for(rufus) == ()
    # Someone else with the same full name: no name counts.
    people_store.upsert_person(full_name="dana lee", email="lee2@example.com", kind="contact")
    assert names_for(lee) == ()


def test_any_text_keeps_what_it_quotes() -> None:
    assert to_reader("Re: Rufus is out", RUFUS) == "Re: Rufus is out"
    assert to_reader("Call to Rufus: Rufus asked", RUFUS) == "Call to you: Rufus asked"
    assert to_reader("Sam forwarded: Rufus is out Friday", RUFUS) == "Sam forwarded: Rufus is out Friday"


def test_a_title_keeps_what_it_quotes() -> None:
    assert title_to_reader("Replied to Rufus: Rufus is out Friday", RUFUS) == "Replied to you: Rufus is out Friday"
    assert title_to_reader("Called Rufus", RUFUS) == "Called you"
