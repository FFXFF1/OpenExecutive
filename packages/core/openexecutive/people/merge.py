"""Delete a wrong People entry, or fold it into the right one.

The Executive sometimes keeps the same person twice: "q117" from an address
when "Quinton" is who wrote from it. ``merge_into`` moves what the wrong
entry knows onto the right one, then deletes the wrong entry the way
``store.archive_person`` does (it leaves People and is never added again):

- **Addresses:** its address and other addresses become the right person's
  (the address, when they have none yet; otherwise other addresses), so
  mail from it reaches them from now on.
- **Contact details:** each phone, website or profile they don't have yet.
- **Role, company, relationship, chat app ids (Slack, Telegram, Discord):**
  only where the right person's is empty, so someone who wrote from a chat
  app still reaches the Executive there.
- **Open loops:** what they owe, onto a team member (a contact is never
  chased, so a contact's close with the wrong entry).

Nothing else moves (approvals, availability, the Executive's notes): a
wrong entry has none worth keeping. Who may do this is who may archive (the People write rules
in ``api.routes.people``); nothing here decides it.

``likely_same`` finds the contact an entry is probably a duplicate of, for
the card to offer Merge: one whose name holds all of its name words (or the
reverse), or, for an entry named like an address ("q117"), the one contact
whose name starts with the same letter. Never the owner or a team member on
a guess.
"""
from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path

from openexecutive.people import store
from openexecutive.people.models import Person

logger = logging.getLogger(__name__)

# At most this many people offered as "probably the same".
MAX_LIKELY = 3

_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


class MergeError(ValueError):
    """A merge that cannot be done as asked (the message says why)."""


def handle_name(name: str, address: str | None) -> bool:
    """Whether ``name`` is only the start of ``address`` ("q117" for
    q117@), not a name: it spells the address's local part and has no word
    made of letters alone. "John" for john@ and "John Smith" for
    johnsmith@ are names."""
    if not name or not address or "@" not in address:
        return False
    local = address.strip().partition("@")[0].split("+", 1)[0]
    squash = re.sub(r"[\s._\-]", "", name).casefold()
    if not squash or squash != re.sub(r"[._\-]", "", local).casefold():
        return False
    return not any(word.isalpha() and len(word) > 1 for word in re.split(r"[\s._\-]+", name))


def _looks_like_handle(person: Person) -> bool:
    name = person.full_name.strip()
    # One word with a digit ("q117"); "Studio 54" is a name.
    if " " not in name and any(ch.isdigit() for ch in name):
        return True
    return any(
        handle_name(name, a) for a in [person.email or "", *person.email_aliases]
    )


def _words(name: str) -> set[str]:
    return {w.casefold() for w in _WORD.findall(name) if len(w) > 1}


def likely_same(person_id: int, db_path: Path | None = None, *, include_contacts: bool = True) -> list[Person]:
    """Up to ``MAX_LIKELY`` people ``person_id`` is probably a duplicate of,
    best first. Empty for an unknown or deleted entry."""
    person = store.get_person(person_id, db_path)
    if person is None or person.archived:
        return []
    others = [
        p for p in store.list_people(include_contacts=include_contacts, db_path=db_path)
        # Contacts only, never the owner or a team member on a guess: their
        # addresses and chat accounts are how they sign in, approve and
        # speak, and a name can come from outside (Merge into… reaches them).
        if p.id is not None and p.id != person_id and not p.is_principal and p.kind == "contact"
    ]
    words = _words(person.full_name)
    # One name inside the other ("Quinton" and "Quinton Reyes"); two people
    # who only share a first name ("John Smith", "John Doe") are not offered.
    shared = [
        p for p in others
        if words and _words(p.full_name) and (words <= _words(p.full_name) or _words(p.full_name) <= words)
    ]
    picked = sorted(shared, key=lambda p: (-len(words & _words(p.full_name)), p.full_name.casefold()))
    # Only a single best fit is a guess worth offering: "Sam" with Sam Lee
    # and Sam Adams on People could be either (Merge into… picks one).
    overlap = [len(words & _words(p.full_name)) for p in picked]
    if len(overlap) > 1 and overlap[0] == overlap[1]:
        picked = []
    if _looks_like_handle(person):
        first = next((ch.casefold() for ch in person.full_name if ch.isalpha()), "")
        if first:
            initial = [
                p for p in others
                if p not in picked and not _looks_like_handle(p)
                and p.full_name.strip()[:1].casefold() == first
            ]
            # A letter alone is a guess: offered only when one person fits,
            # so two Q names never put the wrong one first (the Merge into…
            # picker is there for the rest).
            if len(initial) == 1:
                picked += initial
    return picked[:MAX_LIKELY]


def merge_into(source_id: int, target_id: int, db_path: Path | None = None) -> Person:
    """Move ``source_id``'s addresses, details and empty fields onto
    ``target_id``, then delete ``source_id``. Returns the target as it is
    now. Raises ``MergeError`` when it cannot (same person, unknown or
    deleted, the owner on either side, an address someone else holds)."""
    if source_id == target_id:
        raise MergeError("Pick someone else to merge into")
    source = store.get_person(source_id, db_path)
    target = store.get_person(target_id, db_path)
    if source is None or source.archived:
        raise MergeError("That person is no longer on People")
    if target is None or target.archived:
        raise MergeError("The person to merge into is no longer on People")
    if source.is_principal or target.is_principal:
        # The owner's row is how they sign in and approve: an address or chat
        # account folded into it would count as them. Edit their card instead.
        raise MergeError("The owner's own entry can't be merged; edit their card or delete the other entry")

    have = {store.normalize_email(a) for a in [target.email or "", *target.email_aliases] if a}
    moving: list[str] = []
    for address in [source.email or "", *source.email_aliases]:
        norm = store.normalize_email(address)
        if not norm or norm in have or norm in {store.normalize_email(m) for m in moving}:
            continue
        holder = store.address_holder(address, db_path, exclude_person_id=source_id)
        if holder is not None and holder != target_id:
            raise MergeError("One of their addresses is already on someone else")
        moving.append(address.strip())
    primary = None if target.email else (moving[0] if moving else None)
    aliases = [a for a in moving if a != primary]
    try:
        store.clean_aliases([*target.email_aliases, *aliases], primary=primary or target.email)
    except ValueError as exc:
        raise MergeError(str(exc).capitalize()) from exc

    now = store._now()
    try:
        _write(source, target, primary, aliases, now, db_path)
    except sqlite3.IntegrityError as exc:
        # Someone else took one of the other addresses since the check above.
        raise MergeError("One of their addresses is already on someone else") from exc
    if db_path is None:
        # What they owe stays owed, by the right person: only a team member
        # is chased, so a contact's loops close with the wrong entry.
        if target.kind == "team":
            try:
                from openexecutive.attunement.open_loops import move_loops

                move_loops(source_id, target_id)
            except Exception:
                logger.warning("merge: moving open loops failed", exc_info=True)
        store.after_archive(source_id)
    merged = store.get_person(target_id, db_path)
    assert merged is not None  # it was there a moment ago and nothing deletes rows
    return merged


def _not_taken(conn: sqlite3.Connection, address: str, source_id: int, target_id: int) -> None:
    """Raise when someone other than the two is given ``address`` (inside
    ``_write``'s transaction: people.email has no unique index)."""
    norm = store.normalize_email(address)
    taken = conn.execute(
        "SELECT 1 FROM people WHERE archived = 0 AND id NOT IN (?, ?) AND LOWER(TRIM(email)) = ?"
        " UNION SELECT 1 FROM person_emails WHERE email_norm = ? AND person_id != ?",
        (source_id, target_id, norm, norm, target_id),
    ).fetchone()
    if taken is not None:
        raise MergeError("One of their addresses is already on someone else")


def _write(
    source: Person, target: Person, primary: str | None, aliases: list[str], now: str, db_path: Path | None,
) -> None:
    """The merge's writes, in one transaction (``merge_into``)."""
    source_id, target_id = int(source.id or 0), int(target.id or 0)
    with store._get_conn(db_path) as conn:
        # The wrong entry first: deleted, and its other addresses freed, so
        # the right person can take them (an address is one person's). Its
        # own address stays on the deleted row, as archive leaves it, so the
        # contact keeper never adds it back on its own.
        cursor = conn.execute(
            "UPDATE people SET archived = 1, updated_at = ? WHERE id = ? AND archived = 0",
            (now, source_id),
        )
        if cursor.rowcount == 0:
            raise MergeError("That person is no longer on People")
        conn.execute("DELETE FROM person_emails WHERE person_id = ?", (source_id,))
        if primary:
            # people.email has no unique index, so look again inside the
            # transaction: someone may have been given it since the check.
            norm = store.normalize_email(primary)
            _not_taken(conn, primary, source_id, target_id)
            # Only into an empty address: a card edit saved since the read
            # above keeps its address, and this one joins as another.
            conn.execute(
                "UPDATE people SET email = CASE WHEN COALESCE(TRIM(email), '') = '' THEN ? ELSE email END"
                " WHERE id = ?",
                (primary, target_id),
            )
            now_email = conn.execute("SELECT email FROM people WHERE id = ?", (target_id,)).fetchone()[0]
            if store.normalize_email(now_email or "") != norm:
                aliases = [primary, *aliases]
        for address in aliases:
            # The index on person_emails covers other addresses, not a
            # primary someone was given since the check in merge_into.
            _not_taken(conn, address, source_id, target_id)
            conn.execute(
                "INSERT INTO person_emails (person_id, email, email_norm, source, created_at)"
                " VALUES (?, ?, ?, 'merged', ?)",
                (target_id, address, store.normalize_email(address), now),
            )
        count = conn.execute(
            "SELECT COUNT(*) FROM person_details WHERE person_id = ?", (target_id,)
        ).fetchone()[0]
        for row in conn.execute(
            "SELECT kind, value, source FROM person_details WHERE person_id = ? ORDER BY id", (source_id,)
        ).fetchall():
            if count >= store.MAX_DETAILS:
                break
            added = conn.execute(
                "INSERT OR IGNORE INTO person_details (person_id, kind, value, source, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (target_id, row["kind"], row["value"], row["source"], now),
            )
            count += added.rowcount
        # Each only where the right person's is still empty as this writes,
        # so an edit saved since the read above is never overwritten.
        fill = [
            (column, value) for column, value in (
                ("role", source.role),
                ("company", source.company),
                ("relationship", source.relationship),
                ("slack_user_id", source.slack_user_id or ""),
                ("telegram_chat_id", source.telegram_chat_id or ""),
                ("discord_user_id", source.discord_user_id or ""),
            ) if value.strip()
        ]
        sets = ", ".join(
            f"{column} = CASE WHEN COALESCE(TRIM({column}), '') = '' THEN ? ELSE {column} END" for column, _ in fill
        )
        conn.execute(
            f"UPDATE people SET {sets + ', ' if sets else ''}updated_at = ? WHERE id = ?",  # noqa: S608 — fixed column names
            [*(value for _, value in fill), now, target_id],
        )
