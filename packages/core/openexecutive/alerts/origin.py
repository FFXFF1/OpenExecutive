"""Why a card is in front of its reader: the ask that made it.

A card made during a person's own turn (a chat, a direct message) keeps
which chat it came from, who was speaking and what they said
(``Alert.origin_*``). The card then opens with that ("You asked for it in
chat: “Make a demo video”" and a link back to the chat), and the Executive,
asked later why a card is there, reads the same thing on its board instead
of guessing.

Privacy: the words are the asker's own. They show only to the asker; anyone
else reading the card sees who asked, never what they said or a link to
their chat.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel

# What a card keeps of the ask that made it: one line, this long at most.
ASK_MAX_CHARS = 200
# What the card shows of it.
SHOWN_ASK_CHARS = 140


class Origin(BaseModel):
    # The web chat it came from, which the card links back to; "" for an
    # ask in another app (Slack, a text), which the web can't open.
    session_id: str = ""
    person_id: int
    ask: str = ""


def _one_line(text: str, limit: int) -> str:
    line = " ".join(str(text or "").split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def from_turn() -> Origin | None:
    """The ask behind a card made right now: the live turn's chat, speaker
    and their own words, when a person is speaking for themselves. None on a
    run nobody is in (a scheduled follow-up, a review, a background job),
    and when the speaker isn't someone on People."""
    from openexecutive.orchestrator.schedule_tools import current_session

    session = current_session.get()
    if session is None or getattr(session, "unattended", False) is True:
        return None
    person_id = getattr(session, "caller_person_id", None)
    ask = getattr(session, "turn_ask", "")
    session_id = getattr(session, "session_id", "")
    if not isinstance(person_id, int) or not isinstance(ask, str) or not ask.strip():
        return None
    in_web_chat = getattr(session, "from_web_chat", False) is True
    return Origin(
        session_id=session_id if in_web_chat and isinstance(session_id, str) else "",
        person_id=person_id,
        ask=_one_line(ask, ASK_MAX_CHARS),
    )


def why_text(
    origin_person_id: int | None,
    origin_ask: str,
    *,
    in_chat: bool = True,
    viewer_id: int | None,
    asker_name: str = "",
) -> str:
    """The card's "Why you" line, or "" when nothing made it on someone's
    ask. The asker reads their own words; anyone else (no one on People
    included) only who asked."""
    if origin_person_id is None:
        return ""
    if viewer_id is not None and origin_person_id == viewer_id:
        shown = _one_line(origin_ask, SHOWN_ASK_CHARS)
        where = " in chat" if in_chat else ""
        return f"You asked for it{where}: “{shown}”" if shown else f"You asked for it{where}."
    first = (asker_name or "").strip().split(" ")[0]
    return f"{first} asked for it." if first else "A teammate asked for it."


def prompt_note(alert: Any, viewer_id: int | None, *, quote: bool = True) -> str:
    """The same, for the Executive's board (``briefing.context``), so it
    says where a card came from instead of guessing. The asker's words only
    on their own turn, and not in a chat others read (``quote``)."""
    pid = getattr(alert, "origin_person_id", None)
    if pid is None:
        return ""
    if viewer_id is not None and pid == viewer_id:
        if not quote:
            return " | made because this person asked for it"
        ask = _one_line(getattr(alert, "origin_ask", "") or "", SHOWN_ASK_CHARS)
        said = f": “{ask}”" if ask else ""
        return f" | made because this person asked for it{said}"
    return " | made because a teammate asked for it"
