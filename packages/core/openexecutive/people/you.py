"""Speak to the reader as "you", never by their own name.

Cards, Done for you rows, chat steps and notes name people: "Call to Dana",
"Texted Sam", "Dana's words". When the person named is the one reading,
that reads as if the app didn't know who they are. Every screen that shows
someone their own things passes its words through :func:`to_reader` with the
reader's names (:func:`names_of`), so "Call to Dana" reads "Call to you" for
Dana and stays "Call to Dana" for everyone else.

Words are kept with names and turned for each reader when shown, never
when written: the same card, row or step reads "you" to the person it names
and their name to everyone else. A model writing something more than one
person may read names people, and this does the rest.

Only what can safely change is changed: the name after a word that takes an
object ("to", "with", "Called", "Calling"...), the name with "'s", the name opening a
sentence before a past-tense verb or is/was/has, and a line that is only the
name. A sentence that is or holds a command ("Follow up with Dana", "Then ask
Dana", "Remember to email Dana") is left whole: said to Dana it would tell them to follow up with
themselves. So is one that already says "you" about someone else ("Dana
wrote to you"), or "he", "her" or "their" that may mean them ("Dana said
she would"). Anything else keeps the name: a wrong "you" is worse than a name.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

# Words after which a name is the object: "to Dana" -> "to you".
_BEFORE_OBJECT = (
    "to", "with", "from", "for", "by", "about", "at", "and", "or", "cc", "between",
    "called", "calling", "texted", "texting", "emailed", "emailing", "messaged", "messaging",
    "reminded", "reminding", "asked", "asking", "told", "telling", "invited", "inviting", "met", "meeting",
    "pinged", "nudged", "notified", "thanked", "reached", "updated", "briefed", "phoned", "rang", "answered",
)
# A sentence opening with one of these is a command ("Reply to Dana"), and
# keeps every name. "please" too.
_COMMANDS = frozenset({
    "accept", "add", "answer", "approve", "arrange", "ask", "book", "brief", "call", "cancel", "cc",
    "chase", "check", "confirm", "connect", "contact", "decline", "draft", "email", "find", "follow",
    "forward", "get", "give", "help", "introduce", "invite", "let", "loop", "make", "meet", "message",
    "move", "notify", "nudge", "pay", "phone", "ping", "plan", "please", "prepare", "reach", "read",
    "remind", "reply", "respond", "review", "ring", "schedule", "see", "send", "set", "share", "sign",
    "speak", "talk", "tell", "text", "thank", "update", "write",
})
# ... unless it is one of these nouns before "to", "from" or "with": a title
# ("Call to Dana", "Text from Dana").
_TITLE_NOUNS = frozenset({"call", "text", "email", "message", "meeting", "chat", "note", "notes"})
# Other ways a sentence tells someone to do something: opening with one of
# these ("Remember to...", "Decide whether..."), a command after one of the
# short openers ("Then ask Dana"), or "to" before a command anywhere ("time
# to call Dana").
_COMMAND_OPENERS = frozenset({
    "remember", "decide", "consider", "try", "don't", "dont", "do", "be", "keep", "make", "forget",
    "avoid", "wait", "go", "find", "think", "choose", "pick", "use", "start", "stop", "hold", "push",
})
_SOFT_OPENERS = frozenset({"then", "also", "next", "first", "now", "just", "and", "so", "maybe", "perhaps"})
# A sentence that already says "you" means someone else by it ("Dana wrote
# to you", on a card for the owner): it keeps every name.
_YOU = re.compile(r"\b(?:you|your|yours|yourself)\b", re.IGNORECASE)
# One with "he", "her", "their"... may point back at the name ("Rufus said
# he would"), which "you" would leave in the third person: it keeps every
# name too.
_THIRD = re.compile(r"\b(?:he|she|him|her|his|hers|himself|herself|they|them|their|theirs|themselves)\b", re.IGNORECASE)
# "Dana's" reads "your" only before one of these: "Dana's" is often "Dana
# is" or "Dana has" ("Dana's sick", "Dana's been asked"), so any other word
# keeps the name.
_OWNED = (
    "words", "word", "note", "notes", "report", "plan", "plans", "deck", "invoice", "invoices", "email",
    "emails", "mail", "inbox", "call", "calls", "meeting", "meetings", "message", "messages", "text",
    "texts", "request", "requests", "reply", "replies", "question", "questions", "number", "phone",
    "calendar", "schedule", "task", "tasks", "chat", "chats", "card", "cards", "contract", "team",
    "draft", "drafts", "file", "files", "doc", "docs", "document", "notes", "list", "account", "order",
    "trip", "flight", "booking", "lease", "budget", "review", "approval", "answer", "voicemail",
    # Their family and the people around them ("Call Quinton, Rufus's son").
    "son", "sons", "daughter", "daughters", "kid", "kids", "child", "children", "wife", "husband",
    "partner", "mom", "mother", "dad", "father", "parents", "brother", "sister", "family", "boss",
    "assistant",
)
_TITLES = ("Dr", "Mr", "Mrs", "Ms", "Mx", "Prof", "St", "Sir", "Dame", "Rev", "Hon")
# Sentences end at . ! ? or a new line, but not at a title's "." ("Dr.").
_SENTENCES = re.compile(r"((?<=[.!?])" + "".join(rf"(?<!\b{t}\.)" for t in _TITLES) + r"\s+|\n)")
# Lowercase words that start a surname.
_PARTICLES = "|".join((
    "van", "von", "de", "del", "della", "der", "den", "di", "da", "du", "dos", "das", "la", "le", "ter",
    "ten", "bin", "ibn", "al", "el", "st", "mc", "mac", "o",
))
# A name opening a sentence, then one of these: "Dana asked" -> "You asked".
_SUBJECT_VERBS = {"is": "are", "was": "were", "has": "have"}
_IRREGULAR_PAST = (
    "said", "sent", "wrote", "made", "told", "set", "left", "met", "got", "took", "gave", "paid", "put",
    "read", "saw", "spoke", "came", "went", "began", "heard", "knew", "found", "kept", "brought", "chose",
    "did", "had", "won", "lost", "felt", "thought", "bought", "rang",
)


_VERB_NEXT = re.compile(
    rf"\s+(?:is|was|has|are|were|have|had|does|did|will|would|can|could|should|[a-z]+(?:ed|s)|{'|'.join(_IRREGULAR_PAST)})\b"
)


_WORD_NAMES = frozenset({
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
    "november", "december", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    # First names that are also everyday words ("about Bill payment").
    "bill", "will", "mark", "grace", "hope", "faith", "joy", "rose", "art", "sky", "summer", "autumn",
    "dawn", "ray", "pat", "rob", "sue", "chase", "hunter", "frank", "earl", "page", "brook", "drew",
    "gene", "jack", "lane", "miles", "penny", "sandy", "victor", "amber", "ivy", "jade", "ruby", "river",
    "grant", "max", "rich", "sterling", "major", "cash", "bud", "stone", "glen", "norm", "guy", "price",
    # ... or places ("Train from Paris"). Names more often a person's (Jordan,
    # Austin, Madison) stay, so they still read "you" to that person.
    "paris", "dallas", "georgia", "india", "china", "israel", "houston", "denver", "kent", "orlando",
    "york", "camden", "phoenix",
})


# "... and is waiting": a second verb whose subject is the name, which
# "you" would leave in the third person. Such a sentence keeps every name.
_AND_VERB = re.compile(r"\b(?:and|but|then)" + _VERB_NEXT.pattern)


def _clean(name: str) -> str:
    return " ".join((name or "").split())


def names_of(full_name: str) -> tuple[str, ...]:
    """The ways a person's name shows in words: their full name, and their
    first name when the full name has more. Empty for no usable name."""
    full = _clean(full_name)
    if len(full) < 2:
        return ()
    first = full.split(" ")[0]
    # A first name that is also a month, a day or an everyday word ("May",
    # "Bill") is read as that word: only the full name counts.
    if first.casefold() in _WORD_NAMES:
        return (full,) if first != full else ()
    return (full, first) if first != full and len(first) >= 2 else (full,)


def names_for(person_id: int | None) -> tuple[str, ...]:
    """:func:`names_of` for someone on People, or () when there is no one.
    Never raises."""
    if person_id is None:
        return ()
    try:
        from openexecutive.people.store import get_person, list_people

        person = get_person(person_id)
        if person is None:
            return ()
        names = names_of(person.full_name)
        if not names:
            return ()
        # A first name someone else on People (contacts too) shares could be
        # either of them ("Calling Dana" for the contact Dana Kim, read by
        # Dana Lee): then only a full name counts, and a reader known by
        # that one name alone isn't matched at all.
        # Someone else with the same full name could be either of them too:
        # then no name counts.
        full = names[0].casefold()
        first = names[-1].casefold()
        others = [_clean(p.full_name) for p in list_people(include_archived=True, include_contacts=True) if p.id != person_id]
        if any(o.casefold() == full for o in others):
            return ()
        shared = any(o.split(" ")[0].casefold() == first for o in others)
    except Exception:  # noqa: BLE001 - words only: the name stays
        return ()
    if not shared:
        return names
    return names[:1] if len(names) > 1 else ()


def is_reader(name: str, reader: Iterable[str]) -> bool:
    """Whether ``name`` (as a feature stored it: "Dana", "Dana Lee") is the
    reader, by any of their names."""
    said = _clean(name).casefold()
    return bool(said) and any(said == n.casefold() for n in reader if n)


@lru_cache(maxsize=256)
def _patterns(names: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    # A name never the start of someone else's longer one ("Dana" for Dana
    # Lee, not in "Dana Kim"; "Rufus" not in "Rufus Smith").
    # A capital in any script, or a lowercase particle ("van der Berg", "de
    # la Cruz"), carries a surname on.
    alts = [rf"{re.escape(n)}(?!\s+(?:\d|[A-Z]|[^\W\d_a-zA-Z]|(?:{_PARTICLES})\s+[^\W\d_]))" for n in names]
    # A name after a title ("Dr. Dana Lee") is someone's formal name: kept.
    titled = "".join(rf"(?<!\b{t}\.\s)(?<!\b{t}\s)" for t in _TITLES)
    name = rf"(?<![\w@.'’-]){titled}(?:{'|'.join(alts)})(?![\w@-]|\.\w)"
    objects = "|".join(_BEFORE_OBJECT)
    owned = "|".join(_OWNED)
    past = "|".join(_IRREGULAR_PAST)
    start = r"(?:^|(?<=[.!?]\s)|(?<=\n))"
    return (
        # 0: possessive
        # (not "Sam and Dana's meeting": a meeting both of them share)
        re.compile(rf"(?<!\band\s)(?<!\bor\s)(?P<n>{name})(?:'s|’s)(?=\s+(?:{owned})\b)"),
        # 1: subject + is/was/has
        re.compile(rf"{start}{name}\s+(?P<v>is|was|has)\b"),
        # 2: subject + past tense
        re.compile(rf"{start}{name}(?=\s+(?:[a-z]+ed|{past})\b)"),
        # 3: object
        re.compile(rf"\b(?P<w>(?i:{objects}))\s+{name}(?!['’]s\b)"),
    )


def _at_start(text: str, i: int) -> bool:
    before = text[:i].rstrip()
    return not before or before[-1] in ".!?\n"


# Words a statement opens with ("The call to Dana ended", "My call with
# Dana"). Any other opener may be a command no list could hold ("Hand the
# deck to Dana"), so that sentence keeps every name.
_STATEMENT_OPENERS = frozenset({
    "the", "a", "an", "my", "our", "i", "we", "it", "its", "this", "that", "these", "those", "there",
    "no", "new", "today", "yesterday", "tonight", "earlier", "lunch", "dinner", "coffee", "flight",
    "trip", "invoice", "update", "reply", "question", "request", "notes", "re", "fw", "fwd",
})
_NAME_THEN_VERB = re.compile(
    rf"^\s*(?:[A-Z][\w'’.-]*\s+){{1,3}}(?:is|was|has|had|will|[a-z]+ed|{'|'.join(_IRREGULAR_PAST)})\b"
)


def _statement(sentence: str, names: tuple[str, ...]) -> bool:
    """Whether ``sentence`` opens like a statement, so a name in it can
    become "you": a past-tense or -ing word ("Called Dana", "Calling
    Dana"), a title ("Call to Dana"), a known opener ("The call to Dana"), or
    someone doing something ("Sam emailed Dana", "Dana asked")."""
    text = sentence.strip()
    if not text or text.endswith("?"):
        return False
    words = re.findall(r"[A-Za-z']+", text)
    if not words:
        return False
    head = words[0].casefold()
    nxt = words[1].casefold() if len(words) > 1 else ""
    if head in _TITLE_NOUNS and nxt in ("to", "from", "with", "about", "on", "for"):
        return True
    if head in _STATEMENT_OPENERS or head.endswith(("ed", "ing")) or head in _IRREGULAR_PAST:
        return True
    if any(text.startswith(n) for n in names):
        return True
    return bool(_NAME_THEN_VERB.match(text))


def _commands(sentence: str) -> bool:
    words = re.findall(r"[a-z']+", sentence.casefold())
    if not words:
        return False
    head = words[0]
    if head in _TITLE_NOUNS and len(words) > 1 and words[1] in ("to", "from", "with"):
        return False
    if head in _COMMANDS or head in _COMMAND_OPENERS:
        return True
    if head in _SOFT_OPENERS and len(words) > 1 and (words[1] in _COMMANDS or words[1] in _COMMAND_OPENERS):
        return True
    return any(a == "to" and b in _COMMANDS for a, b in zip(words, words[1:], strict=False))


def to_reader(text: str, reader: Iterable[str]) -> str:
    """``text`` as its reader should read it: their own name made "you"
    where that is safe. ``reader`` is :func:`names_of` the reader (empty:
    unchanged)."""
    names = tuple(n for n in reader if n)
    if not text or not names:
        return text
    if any(_clean(text) == n for n in names):
        return "You"
    # What follows a ": " is quoted ("Re: Dana is out", "Sam forwarded:
    # ...") and stays word for word.
    head, sep, quoted = text.partition(": ")
    if sep:
        return to_reader(head, names) + sep + quoted
    # "he", "her" or "their" anywhere may point back at the name, even
    # from the next sentence ("Dana called. She wants..."): every name stays.
    if _THIRD.search(text):
        return text
    # Sentence by sentence, keeping what parts them.
    out = "".join(
        part
        if i % 2 or not _statement(part, names) or _commands(part) or _YOU.search(part) or _AND_VERB.search(part)
        else _sentence(part, names)
        for i, part in enumerate(_SENTENCES.split(text))
    )
    # Half changed ("Sam emailed you and Dana replied") reads as two people:
    # when any of the name is kept, all of it is.
    if out != text and any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", out) for n in names):
        return text
    return out


def _sentence(text: str, names: tuple[str, ...]) -> str:
    possessive, subject_be, subject_past, obj = _patterns(names)

    def own(m: re.Match[str]) -> str:
        return "Your" if _at_start(m.string, m.start("n")) else "your"

    out = possessive.sub(own, text)
    out = subject_be.sub(lambda m: f"You {_SUBJECT_VERBS[m.group('v')]}", out)
    out = subject_past.sub("You", out)
    def obj_you(m: re.Match[str]) -> str:
        # After "and"/"or" a name before a verb is the subject of its own
        # clause ("Sam and Dana has signed"), whose verb would stay wrong.
        if m.group("w").casefold() in ("and", "or") and _VERB_NEXT.match(m.string, m.end()):
            return m.group(0)
        return f"{m.group('w')} you"

    return obj.sub(obj_you, out)


def title_to_reader(title: str, reader: Iterable[str]) -> str:
    """:func:`to_reader` for a row's title. What follows its first ": " is
    quoted as it was sent (an email's subject: "Emailed Sam: Rufus is out
    Friday") and stays word for word, as in any text."""
    return to_reader(title, reader)
