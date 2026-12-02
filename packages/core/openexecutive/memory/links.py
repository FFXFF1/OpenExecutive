"""Links: which rows of memory are about the same person or company.

Memory is kept in separate stores (standing facts, History notes, worked-out
figures, chats, People), each found by its own word match. Nothing joined
them: a note with "Sam" was not tied to Samuel Ortiz on People, and "who do
we know at Northwind?" depended on every contact's company being spelled the
same way. This is the index that joins them.

**Two tables**, in the company's own database:

- ``memory_things``: one row per company, named from the ``company`` field of
  the people on People. People, facts, notes, figures and chats are not
  copied here: they already have ids, and links point straight at them.
- ``memory_links``: one row says "this row is about that person or thing":
  the row (``src_kind``, ``src_id``), what it is about (``dst_kind``,
  ``dst_id``) and how (``relation``). **A link holds no text**, and no
  setting of who may read it.

**What makes links.** Plain code, no model (``rebuild``):

- a person works at their company (the ``company`` field, or the mail domain
  they share with a colleague whose company is filled in);
- a note is with the person its ``counterpart`` names: by address first,
  then by name, and only when exactly one person fits;
- a note, fact, figure or chat names a person (their full name) or a
  company in its own words;
- a decision is in its department;
- a chat sits in a focus area with the people its owner added, and cited the
  documents its replies list as sources.

Every code-made link is derived from the rows as they are now, so the whole
set is made again whenever a row changed (``ensure_fresh``, a cheap
signature of the source tables): a note that expired or a fact that was
retired takes its links with it, and nothing needs a hook in any writer.

**Who may read what.** The index never answers that. ``linked_rows`` only
returns ids; the reader (``orchestrator.links_tools``) loads each row through
its own store, as the person asking, so each store's rule decides: a note is
its person's alone, a private fact its person's, a chat its owner's. A link
to a row someone may not read finds nothing for them.

Never raises on a read; logs codes, never text.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

THINGS_TABLE = "memory_things"
LINKS_TABLE = "memory_links"
META_TABLE = "memory_links_meta"

# Bumped when ``rebuild`` makes links differently, so every index is made again.
FORMAT = 1

KIND_PERSON = "person"
KIND_THING = "thing"
KIND_NOTE = "note"
KIND_FACT = "fact"
KIND_FIGURE = "figure"
KIND_CHAT = "chat"
KIND_DOCUMENT = "document"
KIND_DEPARTMENT = "department"

THING_COMPANY = "company"

MADE_BY_CODE = "code"

REL_WORKS_AT = "works_at"
REL_WITH = "with"
REL_NAMES = "names"
REL_IN = "in"
REL_FOCUS = "focus"
REL_CITED = "cited"

_WORD = re.compile(r"[^\W_]+(?:['’&.-][^\W_]+)*")
_BRACKETED = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# A one-word company name is matched as written ("Apple", never "apple"),
# and only when it is this long.
_MIN_ONE_WORD = 3

_DDL = (
    f"CREATE TABLE IF NOT EXISTS {THINGS_TABLE} ("
    "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
    "  kind TEXT NOT NULL,"
    "  name TEXT NOT NULL,"
    "  name_key TEXT NOT NULL,"
    "  made_by TEXT NOT NULL,"
    "  created_at TEXT NOT NULL,"
    "  UNIQUE (kind, name_key)"
    ")",
    f"CREATE TABLE IF NOT EXISTS {LINKS_TABLE} ("
    "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
    "  src_kind TEXT NOT NULL,"
    "  src_id TEXT NOT NULL,"
    "  dst_kind TEXT NOT NULL,"
    "  dst_id TEXT NOT NULL,"
    "  relation TEXT NOT NULL,"
    "  made_by TEXT NOT NULL,"
    "  created_at TEXT NOT NULL,"
    "  UNIQUE (src_kind, src_id, dst_kind, dst_id, relation)"
    ")",
    f"CREATE INDEX IF NOT EXISTS idx_{LINKS_TABLE}_dst ON {LINKS_TABLE}(dst_kind, dst_id)",
    f"CREATE TABLE IF NOT EXISTS {META_TABLE} (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
)


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the tables if missing. Idempotent."""
    for statement in _DDL:
        conn.execute(statement)


def _db_path(db_path: Path | None) -> Path:
    if db_path is not None:
        return db_path
    from openexecutive.memory import episodic

    return Path(episodic.DB_PATH)


def _connect(db_path: Path | None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(_db_path(db_path)), timeout=10.0)
    conn.row_factory = sqlite3.Row
    ensure_schema(conn)
    return conn


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}  # noqa: S608 - table names are this module's constants


# --------------------------------------------------------------------------- #
# Names
# --------------------------------------------------------------------------- #


def name_key(name: str) -> str:
    """Match key for "the same name": case, punctuation and spacing folded,
    so "Northwind, Inc." and "northwind inc" are one company."""
    return " ".join(w.casefold().strip(".") for w in _WORD.findall(name or ""))


def _words(text: str) -> list[str]:
    return _WORD.findall(text or "")


def _own(text: str) -> str:
    """``text`` without a possessive ending: "Lee's" -> "Lee"."""
    return text[:-2] if text.endswith(("'s", "’s", "'S", "’S")) else text


@dataclass(frozen=True)
class _Person:
    id: int
    key: str
    addresses: frozenset[str]
    company_key: str
    company: str
    domain: str


class Names:
    """The people and companies a text can name, read once per rebuild or
    lookup. A name that two people share names nobody."""

    def __init__(self, people: list[_Person], things: dict[str, tuple[int, str]]) -> None:
        self.people = people
        self.things = things  # name_key -> (thing id, name as written)
        by_key: dict[str, list[int]] = {}
        self.by_address: dict[str, int] = {}
        for p in people:
            if not p.key:
                continue
            by_key.setdefault(p.key, []).append(p.id)
            for address in p.addresses:
                self.by_address.setdefault(address, p.id)
        self._full = {k: ids[0] for k, ids in by_key.items() if len(ids) == 1}
        self._keys = [(p.key, p.id) for p in people if p.key]
        # For ``named_in``: names of two words or more by their key, with the
        # word counts in use, and one-word companies as written. One pass
        # over a text's words then finds them, however many people there are.
        self._person_phrases = {k: pid for k, pid in self._full.items() if " " in k}
        self._thing_phrases = {k: tid for k, (tid, _n) in things.items() if " " in k}
        self._phrase_sizes = sorted({k.count(" ") + 1 for k in (*self._person_phrases, *self._thing_phrases)})
        self._thing_words = {
            name.strip("."): tid for k, (tid, name) in things.items() if " " not in k and len(k) >= _MIN_ONE_WORD
        }

    def person_called(self, name: str) -> int | None:
        """The one person ``name`` can mean, or None: their full name, or
        the start of it ("Dana" or "Dana Lee" for Dana Lee Park), when
        exactly one person fits."""
        found = self.people_called(name)
        return found[0] if len(found) == 1 else None

    def people_called(self, name: str, *, loose: bool = False) -> list[int]:
        """Everyone ``name`` can mean: the one person whose full name it is,
        else everyone whose name starts with it. ``loose`` (a name someone
        typed to look up, never a link that is kept) also takes one word of
        three letters or more as the start of a first name, when nobody has
        it whole: "Sam" for Samuel Ortiz."""
        key = name_key(name)
        if not key:
            return []
        if key in self._full:
            return [self._full[key]]
        found = sorted({pid for full, pid in self._keys if full == key or full.startswith(key + " ")})
        if found or not loose or " " in key or len(key) < _MIN_ONE_WORD:
            return found
        return sorted({pid for full, pid in self._keys if full.startswith(key)})

    def is_person(self, name: str) -> bool:
        """``name`` is one person's whole name."""
        return name_key(name) in self._full

    def is_company(self, name: str) -> bool:
        """``name`` is a company's whole name."""
        return name_key(name) in self.things

    def things_called(self, name: str) -> list[int]:
        """Every company ``name`` can mean: the one whose name it is, else
        every one whose name starts with it."""
        key = name_key(name)
        if not key:
            return []
        if key in self.things:
            return [self.things[key][0]]
        return sorted(tid for full, (tid, _n) in self.things.items() if full.startswith(key + " "))

    def only(self, people: set[int], things: set[int]) -> Names:
        """These names cut down to the people and companies a reader may
        see, so a name they may not see resolves to nothing."""
        return Names(
            [p for p in self.people if p.id in people],
            {k: v for k, v in self.things.items() if v[0] in things},
        )

    def thing_name(self, thing_id: int) -> str:
        return next((name for tid, name in self.things.values() if tid == thing_id), "")

    def people_with(self, counterpart: str) -> set[int]:
        """The people a note's ``counterpart`` names ("Dana <dana@x>, Sam"):
        each part by its address first, then by its name."""
        found: set[int] = set()
        # Without what is in brackets: "JR (Sam's son)" is JR. An address in
        # brackets stays, since it still says who.
        # A part that is all brackets ("(Dana Lee)") keeps its words.
        # A comma inside a pair of brackets does not start a new part.
        masked = _BRACKETED.sub(lambda m: re.sub(r"[,;]", "\x00", m.group(0)), counterpart or "")
        for whole in (piece.replace("\x00", ",") for piece in re.split(r"[,;]", masked)):
            # As written first: a name on People can hold brackets itself
            # ("Robert (Bob) Smith").
            as_written = self._full.get(name_key(whole))
            if as_written is not None:
                found.add(as_written)
                continue
            part = _BRACKETED.sub(lambda m: " ".join(["", *_ADDRESS.findall(m.group(0)), ""]), whole)
            if not part.strip():
                part = re.sub(r"[()\[\]]", " ", whole)
            address = _ADDRESS.search(part)
            if address and address.group(0).casefold() in self.by_address:
                found.add(self.by_address[address.group(0).casefold()])
                continue
            written = _ADDRESS.sub(" ", part).replace("<", " ").replace(">", " ")
            if address:
                # An address nobody on People has: only their full name, of
                # two words or more, still says who ("Dana <dana.k@other>"
                # is some other Dana).
                key = name_key(written)
                who = self._full.get(key) if " " in key else None
            else:
                who = self.person_called(written)
            if who is not None:
                found.add(who)
        return found

    def named_in(self, text: str) -> tuple[set[int], set[int]]:
        """(people, things) ``text`` names in its own words: a person by
        their full name of two words or more, a company by its name (a
        one-word name only as written, capitals and all)."""
        words = _words(text)
        if not words:
            return set(), set()
        people: set[int] = set()
        things: set[int] = set()
        # A name is found as written and as a possessive ("Dana Lee's").
        for w in words:
            for form in (w.strip("."), _own(w).strip(".")):
                if form in self._thing_words:
                    things.add(self._thing_words[form])
        folded = [w.casefold().strip(".") for w in words]
        for size in self._phrase_sizes:
            for start in range(len(folded) - size + 1):
                phrase = " ".join(folded[start:start + size])
                for form in (phrase, _own(phrase)):
                    if form in self._person_phrases:
                        people.add(self._person_phrases[form])
                    if form in self._thing_phrases:
                        things.add(self._thing_phrases[form])
        return people, things


def _free_mail(domain: str) -> bool:
    try:
        from openexecutive.people import identity

        return domain in identity.FREEMAIL_DOMAINS
    except Exception:  # noqa: BLE001 - without the list, no domain proves a company
        return True


def _read_people(conn: sqlite3.Connection, tables: set[str]) -> list[_Person]:
    if "people" not in tables:
        return []
    cols = _columns(conn, "people")
    company = "company" if "company" in cols else "''"
    rows = conn.execute(
        f"SELECT id, full_name, email, {company} AS company FROM people WHERE archived = 0"  # noqa: S608 - fixed column choice
    ).fetchall()
    aliases: dict[int, set[str]] = {}
    if "person_emails" in tables:
        for r in conn.execute("SELECT person_id, email_norm FROM person_emails"):
            aliases.setdefault(int(r["person_id"]), set()).add(str(r["email_norm"]).casefold())
    out: list[_Person] = []
    for r in rows:
        addresses = set(aliases.get(int(r["id"]), set()))
        primary = str(r["email"] or "").strip().casefold()
        if primary:
            addresses.add(primary)
        domain = primary.rpartition("@")[2] if "@" in primary else ""
        written = " ".join(str(r["company"] or "").split())
        out.append(_Person(
            id=int(r["id"]), key=name_key(str(r["full_name"] or "")), addresses=frozenset(addresses),
            company_key=name_key(written), company=written, domain=domain,
        ))
    return out


def _company_of(people: list[_Person]) -> dict[int, tuple[str, str]]:
    """person id -> (company key, name as written): their own ``company``,
    or the one company everyone else on their mail domain names (never a
    free-mail domain, where an address says nothing about an employer)."""
    by_domain: dict[str, dict[str, str]] = {}
    for p in people:
        if p.company_key and p.domain and not _free_mail(p.domain):
            by_domain.setdefault(p.domain, {}).setdefault(p.company_key, p.company)
    out: dict[int, tuple[str, str]] = {}
    for p in people:
        if p.company_key:
            out[p.id] = (p.company_key, p.company)
        elif p.domain and len(by_domain.get(p.domain, {})) == 1:
            out[p.id] = next(iter(by_domain[p.domain].items()))
    return out


# --------------------------------------------------------------------------- #
# Making the links
# --------------------------------------------------------------------------- #


def _signature(conn: sqlite3.Connection, tables: set[str]) -> str:
    """A fingerprint of every row a link is made from: it changes when one
    is added, removed or edited. One read of the rows, no matching."""
    probes = (
        ("people", "count(*), coalesce(max(updated_at), '')"),
        ("person_emails", "count(*), coalesce(max(id), 0)"),
        ("history_notes", "count(*), coalesce(max(id), 0), coalesce(max(corrected_at), ''), coalesce(min(expires_at), '')"),
        ("chat_messages WHERE role = 'assistant' AND sources IS NOT NULL", "count(*), coalesce(max(id), 0)"),
    )
    # Tables whose rows can be edited in place: the very words a link is made
    # from, row by row, so an edit of the same length is seen too. Not a
    # chat's last-used time and not every message: an ordinary turn changes
    # both and no link, and would make every lookup build again.
    worded = (
        ("facts", "id, status, kind, subject, statement, decision, department"),
        ("worked_out", "id, subject, figure, source"),
        ("sessions", "session_id, title, topic_id"),
        ("chat_topics", "id, name, area"),
        ("chat_topic_people", "topic_id, person_id"),
    )
    parts: list[Any] = [FORMAT, datetime.now(UTC).date().isoformat()]
    for table, select in worded:
        if table not in tables:
            parts.append(None)
            continue
        cols = _columns(conn, table)
        have = ", ".join(c for c in select.split(", ") if c in cols)
        words = hashlib.sha256()
        for r in conn.execute(f"SELECT {have} FROM {table} ORDER BY 1, 2"):  # noqa: S608 - fixed columns
            words.update(repr(tuple(r)).encode())
        parts.append(words.hexdigest())
    for table, select in probes:
        name = table.split()[0]
        if name not in tables:
            parts.append(None)
            continue
        try:
            parts.append(list(conn.execute(f"SELECT {select} FROM {table}").fetchone()))  # noqa: S608 - fixed probes
        except sqlite3.Error:
            # A database from before one of these columns: count the rows
            # (or, where the probe filters on the column, nothing links).
            parts.append(None if name != table else list(conn.execute(f"SELECT count(*) FROM {name}").fetchone()))  # noqa: S608
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()


def _sync_things(conn: sqlite3.Connection, companies: dict[int, tuple[str, str]], now: str) -> dict[str, tuple[int, str]]:
    """Keep one company row per name on People, and drop a code-made one
    nobody names any more. Returns name_key -> (id, name)."""
    # The spelling most people use, so one "acme" does not hide "Acme".
    spellings: dict[str, Counter[str]] = {}
    for key, name in companies.values():
        spellings.setdefault(key, Counter())[name] += 1
    wanted = {key: count.most_common(1)[0][0] for key, count in spellings.items()}
    have = {
        str(r["name_key"]): (int(r["id"]), str(r["name"]), str(r["made_by"]))
        for r in conn.execute(
            f"SELECT id, name, name_key, made_by FROM {THINGS_TABLE} WHERE kind = ?", (THING_COMPANY,)  # noqa: S608
        )
    }
    for key, name in wanted.items():
        if key not in have:
            conn.execute(
                f"INSERT INTO {THINGS_TABLE} (kind, name, name_key, made_by, created_at) VALUES (?, ?, ?, ?, ?)",  # noqa: S608
                (THING_COMPANY, name, key, MADE_BY_CODE, now),
            )
        elif have[key][1] != name and have[key][2] == MADE_BY_CODE:
            conn.execute(f"UPDATE {THINGS_TABLE} SET name = ? WHERE id = ?", (name, have[key][0]))  # noqa: S608
    for key, (thing_id, _name, made_by) in have.items():
        if key not in wanted and made_by == MADE_BY_CODE:
            conn.execute(f"DELETE FROM {THINGS_TABLE} WHERE id = ?", (thing_id,))  # noqa: S608
    return {
        str(r["name_key"]): (int(r["id"]), str(r["name"]))
        for r in conn.execute(
            f"SELECT id, name, name_key FROM {THINGS_TABLE} WHERE kind = ?", (THING_COMPANY,)  # noqa: S608
        )
    }


def _cited_documents(sources: Any) -> list[str]:
    """The documents a reply's stored sources name (``TurnSources.payload``):
    everything but a web page."""
    try:
        payload = json.loads(sources) if isinstance(sources, str) else None
    except ValueError:
        return []
    if not isinstance(payload, dict):
        return []
    out: list[str] = []
    for item in payload.get("sources") or []:
        if isinstance(item, dict) and item.get("kind") != "web":
            title = " ".join(str(item.get("title") or "").split())[:200]
            if title:
                out.append(title)
    return out


def _make_links(conn: sqlite3.Connection, tables: set[str], names: Names,
                companies: dict[int, tuple[str, str]], today: str) -> set[tuple[str, str, str, str, str]]:
    links: set[tuple[str, str, str, str, str]] = set()

    def about(kind: str, row_id: Any, text: str) -> None:
        people, things = names.named_in(text)
        for pid in people:
            links.add((kind, str(row_id), KIND_PERSON, str(pid), REL_NAMES))
        for tid in things:
            links.add((kind, str(row_id), KIND_THING, str(tid), REL_NAMES))

    for pid, (key, _name) in companies.items():
        if key in names.things:
            links.add((KIND_PERSON, str(pid), KIND_THING, str(names.things[key][0]), REL_WORKS_AT))

    if "history_notes" in tables:
        for r in conn.execute(
            "SELECT id, counterpart, subject, summary, quote, correction FROM history_notes "
            "WHERE expires_at IS NULL OR expires_at > ?", (today,),
        ):
            for pid in names.people_with(str(r["counterpart"] or "")):
                links.add((KIND_NOTE, str(r["id"]), KIND_PERSON, str(pid), REL_WITH))
            about(KIND_NOTE, r["id"], " . ".join(str(r[c] or "") for c in ("subject", "summary", "quote", "correction")))

    if "facts" in tables:
        cols = _columns(conn, "facts")
        extra = ", decision, department" if {"decision", "department"} <= cols else ", 0 AS decision, '' AS department"
        for r in conn.execute(
            f"SELECT id, subject, statement{extra} FROM facts WHERE status = 'active' AND kind != 'profile'"  # noqa: S608 - fixed column choice
        ):
            about(KIND_FACT, r["id"], f"{r['subject']} . {r['statement']}")
            department = str(r["department"] or "").strip()
            if r["decision"] and department:
                links.add((KIND_FACT, str(r["id"]), KIND_DEPARTMENT, department, REL_IN))

    if "worked_out" in tables:
        for r in conn.execute("SELECT id, subject, figure, source FROM worked_out"):
            about(KIND_FIGURE, r["id"], f"{r['subject']} . {r['figure']} . {r['source']}")

    if "sessions" in tables:
        session_cols = _columns(conn, "sessions")
        topics: dict[int, tuple[str, str]] = {}
        if "chat_topics" in tables and "topic_id" in session_cols:
            topic_cols = _columns(conn, "chat_topics")
            area = "coalesce(area, '')" if "area" in topic_cols else "''"
            for r in conn.execute(f"SELECT id, name, {area} AS area FROM chat_topics"):  # noqa: S608 - fixed column choice
                topics[int(r["id"])] = (str(r["name"] or ""), str(r["area"] or ""))
        topic_people: dict[int, set[int]] = {}
        if "chat_topic_people" in tables:
            known = {p.id for p in names.people}
            for r in conn.execute("SELECT topic_id, person_id FROM chat_topic_people"):
                if int(r["person_id"]) in known:
                    topic_people.setdefault(int(r["topic_id"]), set()).add(int(r["person_id"]))
        topic_col = "topic_id" if "topic_id" in session_cols else "NULL"
        for r in conn.execute(f"SELECT session_id, title, {topic_col} AS topic_id FROM sessions"):  # noqa: S608 - fixed column choice
            topic_id = int(r["topic_id"]) if r["topic_id"] is not None else None
            topic, area = topics.get(topic_id, ("", "")) if topic_id is not None else ("", "")
            about(KIND_CHAT, r["session_id"], f"{r['title']} . {topic} . {area}")
            for pid in topic_people.get(topic_id, set()) if topic_id is not None else ():
                links.add((KIND_CHAT, str(r["session_id"]), KIND_PERSON, str(pid), REL_FOCUS))
        if "chat_messages" in tables and "sources" in _columns(conn, "chat_messages"):
            for r in conn.execute(
                "SELECT session_id, sources FROM chat_messages WHERE role = 'assistant' AND sources IS NOT NULL"
            ):
                for title in _cited_documents(r["sources"]):
                    links.add((KIND_CHAT, str(r["session_id"]), KIND_DOCUMENT, title, REL_CITED))
    return links


def rebuild(*, db_path: Path | None = None, now: datetime | None = None) -> int:
    """Make every code-made link again from the rows as they are. Links
    someone made by hand are left alone. Returns how many links it wrote."""
    moment = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
    conn = _connect(db_path)
    try:
        # The write lock is held only for the two short writes, never for
        # the scan between them: chat, audit and note writes share this file.
        tables = _tables(conn)
        # Taken before the scan, so a row that changes during it makes the
        # next lookup build again.
        signature = _signature(conn, tables)
        people = _read_people(conn, tables)
        companies = _company_of(people)
        conn.execute("BEGIN IMMEDIATE")
        things = _sync_things(conn, companies, moment)
        conn.commit()
        links = _make_links(conn, tables, Names(people, things), companies, moment)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(f"DELETE FROM {LINKS_TABLE} WHERE made_by = ?", (MADE_BY_CODE,))  # noqa: S608
        conn.executemany(
            f"INSERT OR IGNORE INTO {LINKS_TABLE} "  # noqa: S608
            "(src_kind, src_id, dst_kind, dst_id, relation, made_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(*link, MADE_BY_CODE, moment) for link in sorted(links)],
        )
        conn.execute(
            f"INSERT INTO {META_TABLE} (key, value) VALUES ('signature', ?) "  # noqa: S608
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (signature,),
        )
        conn.commit()
        return len(links)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_fresh(*, db_path: Path | None = None) -> bool:
    """Make the links again when a row they are made from changed since the
    last time (``_signature``; once a day at least, so an expired note's
    links go). True when the index is current. Never raises."""
    try:
        if not _db_path(db_path).exists():
            return False
        conn = _connect(db_path)
        try:
            row = conn.execute(f"SELECT value FROM {META_TABLE} WHERE key = 'signature'").fetchone()  # noqa: S608
            current = _signature(conn, _tables(conn))
        finally:
            conn.close()
        if row is None or str(row["value"]) != current:
            rebuild(db_path=db_path)
        return True
    except Exception:
        logger.warning("links: couldn't bring the index up to date", exc_info=True)
        return False


# --------------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------------- #


def names(*, db_path: Path | None = None) -> Names:
    """The people and companies a lookup can resolve a name against. Empty
    on any read error."""
    try:
        conn = _connect(db_path)
        try:
            tables = _tables(conn)
            people = _read_people(conn, tables)
            things = {
                str(r["name_key"]): (int(r["id"]), str(r["name"]))
                for r in conn.execute(
                    f"SELECT id, name, name_key FROM {THINGS_TABLE} WHERE kind = ?", (THING_COMPANY,)  # noqa: S608
                )
            }
        finally:
            conn.close()
        return Names(people, things)
    except Exception:
        logger.warning("links: couldn't read the names", exc_info=True)
        return Names([], {})


def people_at(thing_id: int, *, db_path: Path | None = None) -> list[int]:
    """The people linked to a company as working there."""
    return [int(i) for i in _sources(KIND_THING, str(thing_id), db_path, src_kind=KIND_PERSON, relation=REL_WORKS_AT)]


def companies_of(*, db_path: Path | None = None) -> dict[int, int]:
    """person id -> the company they are linked to as working at."""
    try:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                f"SELECT src_id, dst_id FROM {LINKS_TABLE} WHERE src_kind = ? AND dst_kind = ? AND relation = ?",  # noqa: S608
                (KIND_PERSON, KIND_THING, REL_WORKS_AT),
            ).fetchall()
        finally:
            conn.close()
        return {int(r["src_id"]): int(r["dst_id"]) for r in rows}
    except Exception:
        logger.warning("links: couldn't read who works where", exc_info=True)
        return {}


def _sources(dst_kind: str, dst_id: str, db_path: Path | None, *, src_kind: str | None = None,
             relation: str | None = None) -> list[str]:
    sql = f"SELECT src_id FROM {LINKS_TABLE} WHERE dst_kind = ? AND dst_id = ?"  # noqa: S608
    params: list[Any] = [dst_kind, dst_id]
    if src_kind is not None:
        sql += " AND src_kind = ?"
        params.append(src_kind)
    if relation is not None:
        sql += " AND relation = ?"
        params.append(relation)
    try:
        conn = _connect(db_path)
        try:
            return [str(r["src_id"]) for r in conn.execute(sql + " ORDER BY id DESC", params)]
        finally:
            conn.close()
    except Exception:
        logger.warning("links: couldn't read links", exc_info=True)
        return []


def linked_rows(targets: list[tuple[str, int]], *, db_path: Path | None = None) -> dict[str, list[str]]:
    """The ids of the rows linked to any of ``targets`` (each a person or a
    thing), by the kind of row: ``{"note": [...], "fact": [...], ...}``.
    Ids only: the caller loads each through its own store, as the reader."""
    out: dict[str, list[str]] = {}
    if not targets:
        return out
    try:
        conn = _connect(db_path)
        try:
            for dst_kind, dst_id in targets:
                for r in conn.execute(
                    f"SELECT src_kind, src_id FROM {LINKS_TABLE} WHERE dst_kind = ? AND dst_id = ? "  # noqa: S608
                    "AND relation != ? ORDER BY id DESC",
                    (dst_kind, str(dst_id), REL_WORKS_AT),
                ):
                    ids = out.setdefault(str(r["src_kind"]), [])
                    if str(r["src_id"]) not in ids:
                        ids.append(str(r["src_id"]))
        finally:
            conn.close()
    except Exception:
        logger.warning("links: couldn't read linked rows", exc_info=True)
        return {}
    return out


def documents_cited(session_ids: list[str], *, db_path: Path | None = None) -> list[str]:
    """The documents the given chats cited, newest link first, each once."""
    out: list[str] = []
    if not session_ids:
        return out
    try:
        conn = _connect(db_path)
        try:
            for sid in session_ids:
                for r in conn.execute(
                    f"SELECT dst_id FROM {LINKS_TABLE} WHERE src_kind = ? AND src_id = ? AND dst_kind = ? "  # noqa: S608
                    "ORDER BY id DESC",
                    (KIND_CHAT, sid, KIND_DOCUMENT),
                ):
                    if str(r["dst_id"]) not in out:
                        out.append(str(r["dst_id"]))
        finally:
            conn.close()
    except Exception:
        logger.warning("links: couldn't read cited documents", exc_info=True)
        return []
    return out


def own_chats(person_id: int, session_ids: list[str], *, exclude: str | None = None,
              db_path: Path | None = None) -> list[dict[str, Any]]:
    """Of ``session_ids``, the chats ``person_id`` owns (the same rows
    ``session_store.search_sessions`` reads: their own, never one shared with
    them), newest first: ``session_id``, ``title``, ``updated_at`` and
    ``mail_private``."""
    wanted = [s for s in session_ids if s and s != (exclude or "")]
    if not wanted:
        return []
    try:
        conn = _connect(db_path)
        try:
            if "sessions" not in _tables(conn):
                return []
            private = "coalesce(mail_private, 0)" if "mail_private" in _columns(conn, "sessions") else "0"
            marks = ", ".join("?" for _ in wanted)
            rows = conn.execute(
                f"SELECT session_id, title, updated_at, {private} AS mail_private FROM sessions "  # noqa: S608 - fixed column choice, bound ids
                f"WHERE caller_person_id = ? AND session_id IN ({marks}) ORDER BY updated_at DESC",
                (person_id, *wanted),
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        logger.warning("links: couldn't read chats", exc_info=True)
        return []
    return [
        {"session_id": str(r["session_id"]), "title": str(r["title"] or ""),
         "updated_at": str(r["updated_at"] or ""), "mail_private": bool(r["mail_private"])}
        for r in rows
    ]


def counts(*, db_path: Path | None = None) -> dict[str, int]:
    """How many things and links there are, by kind of row and relation, for
    a health check. No names, no text."""
    out: dict[str, int] = {}
    try:
        conn = _connect(db_path)
        try:
            out["things"] = int(conn.execute(f"SELECT count(*) FROM {THINGS_TABLE}").fetchone()[0])  # noqa: S608
            for r in conn.execute(
                f"SELECT src_kind, relation, count(*) AS n FROM {LINKS_TABLE} GROUP BY src_kind, relation"  # noqa: S608
            ):
                out[f"{r['src_kind']}_{r['relation']}"] = int(r["n"])
        finally:
            conn.close()
    except Exception:
        logger.warning("links: couldn't count", exc_info=True)
    return out
