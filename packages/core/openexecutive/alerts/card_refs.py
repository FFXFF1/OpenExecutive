"""Cards named by what they are, never by their number.

The Executive sees each card on the board as ``[220] headline`` (its tools
answer, snooze or clear a card by that id), and the morning reflection reads
them as ``alert_id=220``. Its prompts say to leave the number out, but a
reply or brief that says "Review card 220" still got through, and the reader
has no way to know which card that is.

``name_cards`` is the plain code that catches it before a message goes out:
"card 220" (or "alert #220", "cards 220 and 221", "alert_id=220") becomes the
card's own headline, ``the “Pine Street lease renewal” card``, linked to that
card on Home where the message can carry a link. A number that is no card on
record is left as written ("card 4242" may well be a payment card), and a
card the reader may not see (a teammate's drafted document, a card private
to the principal, any card for someone off the roster) becomes "that card"
with no headline and no link.

``link_format`` picks how a link is written: Markdown for the web, Telegram,
Discord and email, ``<url|text>`` for Slack and Google Chat, and none where
the text is read by a model rather than a person (``"plain"``).
Never raises: on any error the text comes back as it was.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote, urlsplit

logger = logging.getLogger(__name__)

LinkFormat = Literal["markdown", "slack", "plain"]

# "card 220", "Card #220", "the card 220", "alert no. 220", "cards 220 and 221",
# "alert_id=220". The word must come right before the number, so "/cards/220"
# (a link) and "card ending 4242" are left alone, and so is a link's own
# "?card=220" (``card_url``, which the briefs now write themselves).
_MENTION = re.compile(
    r"(?P<the>\b(?:the|that)\s+)?"
    r"(?P<word>(?<![?&/])\b(?:card|alert)(?P<plural>s)?(?:\s*_?id)?)"
    r"(?:\s*[=:]\s*|\s*#\s*|\s+no\.\s*|\s+number\s+|\s+)"
    r"(?P<ids>#?\d{1,9}(?:(?:\s*,\s*|\s+and\s+|\s+or\s+|\s*&\s*)#?\d{1,9})*)\b"
    # "an alert 30 minutes before", "card 2 of 5": a count, not a card.
    r"(?!\s*(?:%|percent\b|of\b|(?:sec(?:ond)?|min(?:ute)?|h(?:ou)?r|day|week|month|year)s?\b))",
    re.IGNORECASE,
)
_ID = re.compile(r"\d{1,9}")
# Characters that would break the link or the formatting around a headline,
# which comes from inbound mail and chat and so is not ours to trust.
_LABEL_STRIP = re.compile(r"[\[\]()<>|*_`\\]")
_LABEL_MAX = 80
_LABEL_LINK = re.compile(r"(?:[a-z][a-z0-9+.-]*://|www\.)\S*", re.IGNORECASE)
_LOOPBACK = frozenset({"localhost", "::1", "0.0.0.0"})


@dataclass(frozen=True)
class _Viewer:
    person_id: int | None
    is_principal: bool


def link_format(channel: str | None) -> LinkFormat:
    """How a link is written in a message sent on ``channel`` (a session's
    ``origin_channel`` or a delivery channel such as ``slack_dm``)."""
    name = (channel or "").lower()
    if name.startswith("slack") or name.startswith("google_chat"):
        return "slack"
    return "markdown"


def _base() -> str:
    try:
        from openexecutive.config import get_settings

        base = str(getattr(get_settings(), "ui_base_url", "") or "").rstrip("/")
    except Exception:
        logger.warning("card_refs: no ui_base_url", exc_info=True)
        return ""
    if not base.startswith(("https://", "http://")):
        return ""
    # The default (http://localhost:3000) is no address a reader can open.
    host = (urlsplit(base).hostname or "").lower()
    if host in _LOOPBACK or host.startswith("127."):
        return ""
    return base


def card_url(alert_id: int) -> str:
    """The address that opens Home on this card, or "" when the app has no
    web address set."""
    base = _base()
    return f"{base}/?card={alert_id}" if base else ""


# What a link to a card opens (``card_target``): the web chat a step was held
# in, where its card shows under the reply that left it; the workflow run a
# failure card is about; or the card itself on Home.
CHAT = "chat"
RUN = "run"
CARD = "card"
_SESSION_ID = re.compile(r"^[\w.-]{1,200}$")
_RUN_ID = re.compile(r"^[\w.-]{1,120}$")


def web_chat(session_id: str) -> bool:
    """A chat the web (or the phone app) opens, not a chat app's, an email's
    or a call's conversation ("slack:…", "email:…")."""
    return ":" not in session_id and bool(_SESSION_ID.match(session_id))


def card_target(alert: object, reader_id: int | None = None) -> tuple[str, str]:
    """Where a link or notification about ``alert`` should open for
    ``reader_id``, as (``CHAT``, session id), (``RUN``, run id) or
    (``CARD``, ""). A held step's chat only when it is the reader's own and
    still there (the card may be routed to someone else, an approver, whose
    chat it isn't). The card when nothing better is known or anything goes
    wrong."""
    try:
        from openexecutive.memory.decision_ledger import DECISION_ALERT_SOURCE
        from openexecutive.workflows.failure_alerts import SOURCE as FAILED_RUN_SOURCE
        from openexecutive.workflows.failure_alerts import failed_run_id

        source = getattr(alert, "source", None)
        tags = list(getattr(alert, "topic_tags", None) or [])
        if source == DECISION_ALERT_SOURCE:
            chat = _asked_in(tags)
            return (CHAT, chat) if chat and _owns(reader_id, chat) else (CARD, "")
        if source == FAILED_RUN_SOURCE:
            run = failed_run_id(tags) or ""
            return (RUN, run) if _RUN_ID.match(run) else (CARD, "")
    except Exception:
        logger.warning("card_refs: couldn't tell where a card opens", exc_info=True)
    return CARD, ""


def _asked_in(tags: list[str]) -> str:
    """The web chat the held step a decision card carries was asked in, or ""."""
    from openexecutive.api.routes.today import _parse_decision_instance_id
    from openexecutive.memory.decision_ledger import get_decision_instance

    decision = _parse_decision_instance_id(tags)
    instance = get_decision_instance(decision) if decision is not None else None
    chat = str(getattr(instance, "originating_session_id", "") or "") if instance is not None else ""
    return chat if web_chat(chat) else ""


def _owns(reader_id: int | None, chat: str) -> bool:
    """Whether ``chat`` is still there and is ``reader_id``'s own. A chat
    from before owners were kept isn't on anyone's chat list
    (``session_store.list_sessions``), so a link to it would open nothing."""
    if reader_id is None:
        return False
    from openexecutive.memory import episodic, session_store

    exists, owner = session_store.get_session_owner(chat, db_path=episodic.DB_PATH)
    return exists and owner is not None and int(owner) == int(reader_id)


def target_path(target: tuple[str, str], alert_id: int | None) -> str:
    """The web path, from the site's root, that ``card_target`` names."""
    kind, ref = target
    if kind == CHAT:
        return f"/?session={quote(ref, safe='')}"
    if kind == RUN:
        return f"/jobs/runs/{quote(ref, safe='')}"
    return f"/?card={int(alert_id)}" if alert_id is not None else "/"


def open_link(alert: object, reader_id: int | None = None) -> tuple[str, str]:
    """(address, words) for a link that opens ``alert`` for ``reader_id``
    where it is answered: "Open it in your chat", "Open the run" or "Open it
    on Home". ("", "") when the app has no web address set."""
    base = _base()
    alert_id = getattr(alert, "id", None)
    if not base or not isinstance(alert_id, int):
        return "", ""
    target = card_target(alert, reader_id)
    words = {CHAT: "Open it in your chat", RUN: "Open the run"}.get(target[0], "Open it on Home")
    return f"{base}{target_path(target, alert_id)}", words


def home_url() -> str:
    """Home's address, or "" when the app has no web address set."""
    base = _base()
    return f"{base}/" if base else ""


# Every form of link a brief could carry, matched in one pass so an address
# inside a link is not matched again on its own: an inline Markdown link
# (any address: scheme-relative, javascript:, mailto:), an <address>
# autolink, a reference definition ("[1]: address") and a bare address,
# which chat apps and mail clients link on their own.
_ANY_LINK = re.compile(
    r"(?P<md>\[(?P<md_text>[^\]\n]*)\]\(\s*<?(?P<md_url>(?:[^()\s<>]|\([^()\s]*\))*)>?[^)\n]*\))"
    r"|(?P<auto><(?P<auto_url>[a-z][a-z0-9+.-]*:[^>\s]*|//[^>\s]*)>)"
    r"|(?P<ref>^[ \t]*\[[^\]\n]+\]:[ \t]*<?(?P<ref_url>\S+?)>?(?:[ \t].*)?$)"
    r"|(?P<bare>(?:https?://|www\.)[^\s<>()\[\]]+)",
    re.IGNORECASE | re.MULTILINE,
)


# A Markdown link that opens a card on Home ("[Review](…/?card=824…)").
_CARD_MD_LINK = re.compile(r"\s?\[([^\]\n]{1,40})\]\(([^)\s]*[?&]card=(\d+)[^)\s]*)\)")


# Where a new item starts: a bullet, a numbered line or a heading.
_ITEM_START = re.compile(r"(?:[-*•]|\d+[.)]|#+)\s")


# The words a brief writes on a card's button (narrative.LINK_RULE and the
# app's own buttons), told apart from a link on words of a sentence.
_BUTTON_LABELS = frozenset({
    "answer", "approve", "review", "read it", "open", "view", "skip", "do it", "send", "call",
})


# Words that say nothing about which card a line is on.
_NOT_A_CARD_WORD = frozenset({
    "with", "from", "that", "this", "your", "their", "them", "they", "about", "into",
    "over", "have", "been", "will", "what", "when", "which", "there", "here", "just",
    "needs", "need", "today", "card", "item", "please", "check", "still", "waiting",
})


def _label_words(m: re.Match[str]) -> str:
    """What a card link adds to its line's words: its label, unless it is a
    button ("[Approve](…)" says nothing about which card it opens)."""
    return " " if m.group(1).strip().casefold() in _BUTTON_LABELS else " " + m.group(1)


# The verbs a card's suggested action opens with ("Review and approve the
# draft"): any card might ask them, so they don't say which card a line is on.
# The headline's own words still count ("Expense approval" for "Approve").
_ACTION_VERBS = frozenset({
    "review", "approve", "reply", "respond", "send", "schedule", "confirm", "follow",
    "decide", "answer", "call", "read", "open", "sign", "check", "update", "share",
})


# Short verbs a headline or an action may open with ("Pay the vendor",
# "Fix SSO"), and short words any line has: any card might, so they don't
# say which card a line is on.
_SHORT_VERBS = frozenset({
    "pay", "fix", "get", "set", "add", "buy", "run", "ask", "see", "let", "put",
    "try", "use", "cut", "owe", "say", "sign", "call", "send", "read", "open",
    # and short words any line has
    "his", "her", "him", "its", "all", "any", "one", "two", "off", "per", "via",
    "old", "big", "top", "day", "way", "few", "own", "our", "too", "yes", "not",
    "but", "how", "who", "why", "had", "did", "may", "yet", "got", "end",
})


def _card_tokens(words: str, *, action: bool = False) -> set[tuple[str, bool]]:
    """A card's distinctive words, each with whether it must stand whole:
    words of four letters or more (and the stem of a long one, "approv" for
    "approval"), tokens with a digit ("v2.3", "123") and short words ("Sam",
    "NDA", "API"), a possessive taken off ("Kim's" is "Kim"). From what the
    card needs, short words only when it has nothing longer ("Call Bob")."""
    from openexecutive.briefing.brief_items import _SHORT_STOP

    label = re.sub(r"'s\b", "", (words or "").lower())
    skip = _NOT_A_CARD_WORD | _ACTION_VERBS if action else _NOT_A_CARD_WORD
    tokens = {w for w in re.findall(r"[a-z][a-z'-]{3,}", label) if w not in skip}
    tokens |= {w[:6] for w in tokens if len(w) >= 7}
    digits = {t.strip(".-") for t in re.findall(r"[a-z]*\d[a-z0-9.-]*", label) if len(t.strip(".-")) > 1}
    short = {
        w for w in re.findall(r"(?<![a-z0-9'-])[a-z]{2,3}(?![a-z0-9'-])", label)
        if w not in _SHORT_STOP and w not in skip and w not in _SHORT_VERBS
    }
    if action and (tokens or digits):
        short = set()
    return {(t, False) for t in tokens} | {(t, True) for t in digits | short}


def _about_card(words: list[str], prose: str) -> bool | None:
    """Whether ``prose`` names any distinctive word of a card's ``words``
    (headline, what it needs). One is enough: the model writes a card in a
    few words of its own ("Pay Acme today"), and a miss here drops the
    line's only way to the card. None when the card has no word to judge
    by: then the link stays."""
    lowered = prose.lower()
    judged = False
    for i, text in enumerate(words):
        # The first of a card's words is its headline, the rest what it needs.
        tokens = _card_tokens(text or "", action=i > 0)
        judged = judged or bool(tokens)
        for t, whole in tokens:
            # A long word may take an ending ("invoice" in "invoices"); a
            # short word or a digit token must stand whole, of a hyphen
            # too, or "api" would name "rapid", "sign" "sign-in" and "2.3"
            # "v2.30".
            end = r"(?![a-z0-9.-])" if whole else ""
            if re.search(rf"(?<![a-z0-9]){re.escape(t)}{end}", lowered):
                return True
    return False if judged else None


def drop_misplaced_card_links(text: str, cards: dict[int, list[str]]) -> str:
    """``text`` without any card link on a line that isn't about that card.

    ``cards`` maps a card's id to its words (headline, what it needs). The
    model copies a card's link onto the line it writes, and once put the
    release-notes card's link on a line about a site sign-in. A line keeps a
    card's link when it names any distinctive word of the card
    (:func:`_about_card`); a card not in ``cards`` is left as it is. Text
    with nothing to drop comes back unchanged."""
    if not cards or "card=" not in (text or ""):
        return text
    out: list[str] = []
    item = ""
    for line in text.split("\n"):
        # A link's own text counts: ``name_cards_for`` names a card by its
        # headline as the link ("[“Vendor invoice”](…)").
        prose = _CARD_MD_LINK.sub(_label_words, line)
        link_only = bool(line.strip()) and bool(re.fullmatch(r"[-*•\d.)\s]*", _CARD_MD_LINK.sub("", line)))
        if not line.strip():
            pass  # a loose list: the item goes on past a blank line
        elif link_only or (item and line[:1].isspace() and not _ITEM_START.match(line.lstrip())):
            # A line under an item ("  Pay it today.", "  [Review](…)")
            # belongs to it: judged with the item's lines so far.
            item = f"{item} {prose}"
            prose = item
        else:
            item = prose

        links = list(_CARD_MD_LINK.finditer(line))

        def keep(m: re.Match[str], prose: str = prose, line: str = line,
                 links: list[re.Match[str]] = links, link_only: bool = link_only) -> str:
            words = cards.get(int(m.group(3)))
            if words is None:
                return m.group(0)
            if len(links) > 1 and not link_only:
                # Several links on a line ("the invoice [Review](…), the
                # sign-in [Open](…)"): each goes with the words since the one
                # before it.
                i = next(k for k, other in enumerate(links) if other.start() == m.start())
                clause = line[links[i - 1].end() if i else 0: m.start()]
                if not re.search(r"[^\W\d_]", clause):
                    # Buttons side by side ("… need you: [Review](…)
                    # [Open](…)"): each goes with the words before them all.
                    clause = _CARD_MD_LINK.sub(_label_words, line[: m.start()])
                prose = clause + _label_words(m)
            if _about_card(words, prose) is not False:
                return m.group(0)
            # A paraphrase names none of the card's words too: logged, so a
            # link dropped from the line it belonged on shows up.
            logger.info("card_refs: dropped card %s's link from a line not about it", m.group(3))
            # A button ("[Review](…)", "[Read it](…)"), or a link set apart
            # at the end of the line ("… vendor. [Pay now](…)"), goes with
            # its link wherever it sits; in a sentence ("Please [check the
            # sign-in](…) first", "notes are [in the doc](…).") the words
            # stay.
            label = m.group(1).strip()
            at_end = not re.sub(r"[\W_]+", "", _CARD_MD_LINK.sub("", line[m.end():]))
            before = line[: m.start()].rstrip()
            apart = not before or before[-1] in ".!?:;—–-(" or bool(_ITEM_START.fullmatch(before.lstrip() + " "))
            if (at_end and apart) or (label[:1].isupper() and label.casefold() in _BUTTON_LABELS):
                return ""
            return m.group(0)[: len(m.group(0)) - len(m.group(0).lstrip())] + m.group(1)

        kept = _CARD_MD_LINK.sub(keep, line)
        if link_only and not _CARD_MD_LINK.search(kept):
            continue  # a bullet that only held a dropped link goes with it
        if kept != line:
            # What wrapped a dropped button goes too: "Pay the vendor ().",
            # "Pay the vendor —", "the invoice , the sign-in".
            kept = re.sub(r"\s*\(\s*\)", "", kept)
            kept = re.sub(r"\s+([,;])", r"\1", kept)
            kept = re.sub(r"(?:\s+[—–-]+|\s*:)(\s*[.!]?)\s*$", r"\1", kept)
        out.append(kept)
    return "\n".join(out)


def card_words(proposals: list[dict[str, Any]]) -> dict[int, list[str]]:
    """What :func:`drop_misplaced_card_links` matches a card on: its
    headline and what it needs, by id."""
    out: dict[int, list[str]] = {}
    for p in proposals or []:
        alert_id = p.get("alert_id")
        if isinstance(alert_id, int):
            out[alert_id] = [str(p.get("headline") or ""), str(p.get("suggested_action") or "")]
    return out


def keep_app_links(text: str) -> str:
    """A brief with every link that doesn't point into this app taken out:
    an inline link becomes its text, any other form "(link removed)". A brief
    links only to the app's own pages (cards, write-ups), so a link anywhere
    else came from quoted mail or chat."""
    base = _base()

    def ours(url: str) -> bool:
        return bool(base) and (
            url == base or url.startswith(base + "/") or url.startswith(base + "?")
        )

    def keep(m: re.Match[str]) -> str:
        if m.group("md") is not None:
            if not ours(m.group("md_url")):
                return m.group("md_text")
            # An app link keeps its address; its text is cleaned too, so an
            # address shown as the text doesn't ride along.
            text = m.group("md_text")
            return f"[{_ANY_LINK.sub(keep, text)}]" + m.group(0)[len(text) + 2:]
        if m.group("auto") is not None:
            url = m.group("auto_url")
        elif m.group("ref") is not None:
            url = m.group("ref_url")
        else:
            url = m.group("bare").rstrip(".,;:!?'\"")
        return m.group(0) if ours(url) else "(link removed)"

    return _ANY_LINK.sub(keep, text or "")


def write_up_url(artifact_id: str) -> str:
    """The address of a run's write-up (``run_outcome.write_up_id``), or ""
    when the app has no web address set."""
    from urllib.parse import quote

    base = _base()
    if not base or not artifact_id:
        return ""
    return f"{base}/artifacts/{quote(artifact_id, safe='')}"


def _label(headline: str) -> str:
    # A headline comes from inbound mail and chat and is added after the
    # outbound checks ran: no link or @-mention of its own rides along.
    text = _LABEL_LINK.sub(" ", headline or "").replace("@", " ")
    text = " ".join(_LABEL_STRIP.sub(" ", text).split())
    if len(text) > _LABEL_MAX:
        text = text[: _LABEL_MAX - 1].rstrip() + "…"
    return text


def _linked(text: str, url: str, fmt: LinkFormat) -> str:
    if not url or fmt == "plain":
        return text
    if fmt == "slack":
        return f"<{url}|{text}>"
    return f"[{text}]({url})"


def _shown(alert: object, viewer: _Viewer, include_private: bool) -> bool:
    from openexecutive.alerts.models import is_private_alert, visible_alert

    if viewer.person_id is None:
        return False  # someone off the roster: the board isn't theirs to see
    if is_private_alert(alert) and not (include_private and viewer.is_principal):
        return False
    return visible_alert(alert, viewer)


def _cap(word: str, like: str) -> str:
    return word[:1].upper() + word[1:] if like[:1].isupper() else word


def _join(labels: list[str]) -> str:
    if len(labels) <= 2:
        return " and ".join(labels)
    return ", ".join(labels[:-1]) + " and " + labels[-1]


def name_cards(
    text: str,
    *,
    viewer_person_id: int | None = None,
    is_principal: bool = False,
    include_private: bool = False,
    fmt: LinkFormat = "markdown",
) -> str:
    """``text`` with every card number written as the card's headline.

    ``viewer_person_id`` / ``is_principal`` say who reads it: a card they may
    not see is called "that card" with no headline. ``include_private`` lets
    the principal's private cards be named (only where the message is for
    them alone). ``fmt`` is how the link to the card is written."""
    if not text or not _MENTION.search(text):
        return text
    try:
        from openexecutive.alerts.store import get_alert

        viewer = _Viewer(viewer_person_id, is_principal)
        cache: dict[int, object | None] = {}

        def lookup(alert_id: int) -> object | None:
            if alert_id not in cache:
                cache[alert_id] = get_alert(alert_id)
            return cache[alert_id]

        def replace(m: re.Match[str]) -> str:
            ids = [int(n) for n in _ID.findall(m.group("ids"))]
            found = [(i, a) for i in ids if (a := lookup(i)) is not None]
            if len(found) < len(ids):
                # A number that is no card is left as written, and so is the
                # list it sits in, so no number goes missing.
                return m.group(0)
            shown = [
                _linked(f"“{label}”", card_url(i), fmt)
                for i, a in found
                if _shown(a, viewer, include_private) and (label := _label(str(getattr(a, "headline", ""))))
            ]
            lead = m.group("the") or m.group("word")
            plural = len(found) > 1
            if not shown:
                phrase = "those cards" if plural else "that card"
                return _cap(phrase, lead)
            noun = "cards" if len(shown) > 1 else "card"
            the = (m.group("the") or "the ").strip()
            if the.lower() == "that" and len(shown) > 1:
                the = "those"
            # Cards the reader may not see still count, unnamed.
            hidden = len(found) - len(shown)
            more = f" and {hidden} other{'s' if hidden > 1 else ''}" if hidden else ""
            return f"{_cap(the, lead)} {_join(shown)} {noun}{more}"

        return _MENTION.sub(replace, text)
    except Exception:
        logger.warning("card_refs: couldn't name the cards; text left as written", exc_info=True)
        return text


_MD_LINK = re.compile(r"\[([^\[\]\n]{1,200})\]\((https?://[^\s()<>]{1,500})\)")


def slack_links(text: str) -> str:
    """Markdown links (``[text](https://…)``) written the way Slack and
    Google Chat show a link (``<https://…|text>``); they show Markdown's
    form as typed."""
    return _MD_LINK.sub(lambda m: f"<{m.group(2)}|{m.group(1).replace('|', ' ')}>", text)


def name_cards_for(
    text: str,
    person_id: int | None,
    *,
    principal: bool = False,
    include_private: bool = False,
    fmt: LinkFormat = "markdown",
) -> str:
    """``name_cards`` for a message read by ``person_id`` (None: someone not
    on the roster), or by the principal when ``principal`` is set, as the
    briefs are. Works out whether the reader is the principal; their private
    cards are named only with ``include_private``. Never raises."""
    if not text or not _MENTION.search(text):
        return text
    try:
        from openexecutive.people.store import find_principal_person

        owner = find_principal_person()
        principal_id = owner.id if owner is not None else None
    except Exception:
        logger.warning("card_refs: principal lookup failed", exc_info=True)
        principal_id = None
    reader = principal_id if principal else person_id
    is_principal = reader is not None and reader == principal_id
    return name_cards(
        text,
        viewer_person_id=reader,
        is_principal=is_principal,
        include_private=include_private and is_principal,
        fmt=fmt,
    )


def on_home_note() -> str:
    """Where carried-over cards are, for a brief's CARRIED OVER line: Home,
    with its address when the app has one, so the brief can link it rather
    than name a path ("see /today") the reader can't tap."""
    url = home_url()
    return f"on Home ({url})" if url else "on Home"


def name_cards_in_reply(
    text: str, session: object, person_id: int | None, co_present_person_ids: list[int] | None,
) -> str:
    """``name_cards_for`` for a chat-app or email reply (``Executive.chat``):
    links in the form ``session``'s channel shows, and the principal's
    private cards named only in a conversation nobody else reads."""
    if not text or not _MENTION.search(text):
        return text
    try:
        from openexecutive.delegation.settings import private_conversation

        alone = not co_present_person_ids and private_conversation(session)
    except Exception:
        logger.warning("card_refs: privacy check failed; private cards stay unnamed", exc_info=True)
        alone = False
    return name_cards_for(
        text, person_id, include_private=alone,
        fmt=link_format(str(getattr(session, "origin_channel", "") or "")),
    )
