"""How a row in Home's Done for you reads: what was done and for whom, in
the past tense ("Texted Dana Ruiz: “Running ten minutes late”"), never the
order the step was given ("Send a text (after a yes)").

A step's own line (``take_the_lead.summarize``) is written for its card,
before it runs: "Email Leo Park", "Follow up Dec 2, 9:00 AM: …". Once it has
run, Done for you says it as done (``did``). That someone said yes first is
a note on the row (``DoneRow.approved``), not part of what was done, so the
"(after a yes)" the activity feed ends such a line with comes off here
(``split_yes``). ``step`` writes the fuller line for the person who approved
a held step, from the step itself: only they see it.
"""

from __future__ import annotations

import re
from typing import Any

AFTER_A_YES = "(after a yes)"

# The order a step's line opens with, and how it reads once done. Longest
# first, so "Follow up" is tried before a bare verb.
_DONE: tuple[tuple[str, str], ...] = (
    ("Follow up", "Set a follow-up for"),
    ("Send", "Sent"),
    ("Text", "Texted"),
    ("Message", "Messaged"),
    ("Email", "Emailed"),
    ("Call", "Called"),
    ("Reply", "Replied"),
    ("Draft", "Drafted"),
    ("Create", "Created"),
    ("Make", "Made"),
    ("Update", "Updated"),
    ("Add", "Added"),
    ("Write", "Wrote"),
    ("Delete", "Deleted"),
    ("Remove", "Removed"),
    ("Book", "Booked"),
    ("Schedule", "Scheduled"),
    ("Cancel", "Cancelled"),
    ("Share", "Shared"),
    ("Post", "Posted"),
    ("Invite", "Invited"),
    ("Move", "Moved"),
    ("Rename", "Renamed"),
    ("Merge", "Merged"),
    ("Start", "Started"),
    ("Open", "Opened"),
    ("Save", "Saved"),
    ("Set", "Set"),
)
# A phone number in brackets after a name ("JR (4075550100)"): the card
# shows it so a wrong number is caught before the text goes; a row about
# what went doesn't need it.
_NUMBER_AFTER_NAME = re.compile(r"(?<=\S) \(\+?[\d\s().-]{7,20}\)")
# How a repeating follow-up says so (``take_the_lead.title``).
_REPEATS = frozenset({"daily", "weekly", "monthly", "repeating"})
_TO_A_NUMBER = ("Texted ", "Called ")
SAID_MAX = 90
# ``device_of`` for a phone whose owner's name the step didn't keep.
SOMEONE_ELSE = "their"


def split_yes(line: str) -> tuple[str, bool]:
    """``line`` without the feed's "(after a yes)", and whether it had it."""
    text = (line or "").strip()
    if text.endswith(AFTER_A_YES):
        return text[: -len(AFTER_A_YES)].rstrip(), True
    return text, False


def did(line: str) -> str:
    """A step's line as something done: "Send a text" is "Sent a text",
    "Text JR (4075550100)" is "Texted JR", "Follow up Dec 2, 9:00 AM: the
    visit" is "Set a follow-up for Dec 2, 9:00 AM: the visit". A line that
    opens with no order it knows is kept as it is."""
    text, _ = split_yes(line)
    for order, done in _DONE:
        if text == order or text.startswith(order + " ") or text.startswith(order + ":"):
            rest = text[len(order):]
            if order == "Follow up" and ":" not in rest:
                break  # "Follow up with Pat" is not a follow-up it set.
            often = rest.split(None, 1)[0].rstrip(":") if rest.strip() else ""
            if order == "Follow up" and rest.startswith(":"):
                # No time on it: "Set a follow-up: the visit".
                text = "Set a follow-up" + rest
            elif order == "Follow up" and often in _REPEATS:
                # "Set a daily follow-up from Dec 2, 9:00 AM: standup notes".
                text = f"Set a {often} follow-up" + rest[len(often) + 1:]
            else:
                text = done + rest
            break
    # Only on a text or a call: "(2025-2026)" after a sheet's name stays.
    if text.startswith(_TO_A_NUMBER):
        text = _NUMBER_AFTER_NAME.sub("", text)
    return text


def _quote(value: Any) -> str:
    words = " ".join(str(value).split()) if isinstance(value, str) else ""
    if not words:
        return ""
    return words if len(words) <= SAID_MAX else words[: SAID_MAX - 1].rstrip() + "…"


def step(tool: str, tool_input: dict[str, Any], line: str, *, queued: bool = False) -> str:
    """The row for a held step its reader approved, from the step itself:
    ``line`` as done, then what a text or message said ("Texted Dana Ruiz:
    “Running ten minutes late”"). An email already reads as who it went to
    and its subject, and a file write as the job it did."""
    title = did(line)
    if queued and title.startswith("Texted "):
        # A text from someone's phone is handed to that phone on the yes;
        # whether it then went is not known here, so the row doesn't say so.
        title = "Queued a text to " + title[len("Texted "):]
    elif queued and title.startswith("Sent a text"):
        # No name on its line ("Send a text").
        title = "Queued a text" + title[len("Sent a text"):]
    if tool in ("send_text", "message_person") and "“" not in title:
        said = _quote(tool_input.get("text") or tool_input.get("message"))
        if said:
            title = f"{title}: “{said}”"
    elif title.startswith("Emailed ") and ": " not in title:
        subject = _quote(tool_input.get("subject"))
        if subject:
            title = f"{title}: {subject}"
    return title


def sent_from(
    *, own_mailbox: bool, own_device: bool, mailed: bool, sent: bool, executive: str, device_of: str = "",
) -> str:
    """Where what a row sent went out from, as its note reads after "From":
    "your mailbox", "your phone", "<the Executive>'s mailbox", the
    Executive's name for a message it sent in a chat app. A text that went
    from someone else's phone (``device_of``: the reader said yes to it,
    another person asked) is "Curt Hale’s phone". "" when the row sent
    nothing: there is nothing to say then."""
    if own_device:
        return "your phone"
    if device_of:
        return "their phone" if device_of == SOMEONE_ELSE else f"{device_of}’s phone"
    if own_mailbox:
        return "your mailbox"
    if mailed:
        return f"{executive}’s mailbox"
    return executive if sent else ""
