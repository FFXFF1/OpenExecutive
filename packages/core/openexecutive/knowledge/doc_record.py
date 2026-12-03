"""Who added each company document, and the earlier copies of replaced or
removed ones.

Company documents (``company/docs``) are open to every teammate: anyone may
add one, upload a new version under the same name, or remove one. The
Executive reads them as the company's curated documents, so the list says
who put each one there, and a replaced or removed document is kept as an
earlier copy anyone can look at and put back.

Both live beside the documents, in names the listing skips
(``loader._company_doc_names`` leaves out dotfiles and folders):

- ``.record.json``: ``{"added": {filename: entry}, "earlier": [entry, ...]}``
- ``.earlier/<id><suffix>``: the earlier copies' files. The record holds
  each one's filename, so the name on disk stays short whatever the
  document's name is.

After each change, ``prune`` keeps the newest ``KEEP_PER_DOCUMENT`` earlier
copies of each name and removes any older than ``KEEP_DAYS``. Anyone may also
delete an earlier copy for good (``forget_earlier``).

A change to one document name runs under ``lock_for(filename)``, so two
changes to the same name can't both set the same version aside.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import shutil
import threading
import weakref
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

logger = logging.getLogger(__name__)

RECORD_NAME = ".record.json"
EARLIER_DIR = ".earlier"
KEEP_PER_DOCUMENT = 10
KEEP_DAYS = 90

How = Literal["replaced", "removed"]

_LOCK = threading.Lock()
# One per document name, for the whole of a change to it (the API is one
# process, one event loop).
# Keyed by loop as well, as ``mail_file_save._lock`` is: an asyncio lock
# belongs to one event loop. Held weakly: a lock goes once no change holds or
# waits on it, so the map doesn't grow with every name ever changed, and a
# later loop that reuses a dead loop's id never inherits its lock.
_NAME_LOCKS: weakref.WeakValueDictionary[tuple[int, str], asyncio.Lock] = weakref.WeakValueDictionary()
# Guards _NAME_LOCKS itself: the loop adds to it while a prune in a worker
# thread reads it.
_NAME_LOCKS_GUARD = threading.Lock()


def lock_for(filename: str) -> asyncio.Lock:
    """The lock a change to ``filename`` holds from setting the current
    version aside to writing the record."""
    # Ignoring case, as names are picked: on a case-insensitive volume
    # "Plan.pdf" and "plan.pdf" are one file.
    key = (id(asyncio.get_running_loop()), filename.lower())
    with _NAME_LOCKS_GUARD:
        lock = _NAME_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _NAME_LOCKS[key] = lock
    return lock


def _changing(filename: str) -> bool:
    """Whether a change to ``filename`` is under way on any loop."""
    with _NAME_LOCKS_GUARD:
        held = list(_NAME_LOCKS.items())
    return any(name == filename.lower() and lock.locked() for (_, name), lock in held)


@dataclass(frozen=True, slots=True)
class Who:
    """The person behind a change: their People id and name, when known."""

    person_id: int | None = None
    name: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"person_id": self.person_id, "name": self.name}


def who_for_person(person_id: int | None) -> Who:
    """``Who`` for a People id, with their name. Never raises: a roster that
    can't be read leaves the name unset."""
    if person_id is None:
        return Who()
    try:
        from openexecutive.people.store import get_person

        person = get_person(person_id)
    except Exception:
        logger.warning("doc_record: couldn't read person %s", person_id, exc_info=True)
        person = None
    return Who(person_id=person_id, name=person.full_name if person else None)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _read(docs_dir: Path) -> dict[str, Any]:
    path = docs_dir / RECORD_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    # Any other OSError (permissions, too many open files, a network volume)
    # may pass: it is raised and the file left where it is, never taken for
    # a damaged record.
    except ValueError:
        # Really damaged. Moved aside, not written over: the next write would
        # otherwise drop every earlier copy's entry for good.
        aside = path.with_name(f"{RECORD_NAME}.unreadable-{datetime.now(UTC):%Y%m%dT%H%M%S%f}")
        logger.warning("doc_record: %s is unreadable; moved it to %s", path, aside.name, exc_info=True)
        try:
            path.replace(aside)
        except OSError:
            logger.warning("doc_record: couldn't move %s aside", path, exc_info=True)
        data = {}
    if not isinstance(data, dict):
        data = {}
    added = data.get("added")
    earlier = data.get("earlier")
    return {
        "added": added if isinstance(added, dict) else {},
        "earlier": earlier if isinstance(earlier, list) else [],
    }


def _write(docs_dir: Path, data: dict[str, Any]) -> None:
    docs_dir.mkdir(parents=True, exist_ok=True)
    path = docs_dir / RECORD_NAME
    tmp = path.with_name(f"{RECORD_NAME}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def record_added(docs_dir: Path, filename: str, who: Who, *, domain: str | None = None) -> None:
    """Note that ``who`` just put ``filename`` in the documents."""
    with _LOCK:
        data = _read(docs_dir)
        data["added"][filename] = {**who.as_dict(), "at": _now(), "domain": domain}
        _write(docs_dir, data)


def record_put_back(docs_dir: Path, entry: dict[str, Any], who: Who) -> None:
    """Note that ``who`` put an earlier copy back: it is still the document
    its first person added, now with who put it back."""
    _first = entry.get("added_by")
    first: dict[str, Any] = _first if isinstance(_first, dict) else {}
    with _LOCK:
        data = _read(docs_dir)
        data["added"][str(entry["filename"])] = {
            "person_id": first.get("person_id"),
            "name": first.get("name"),
            "at": entry.get("added_at"),
            "domain": entry.get("domain"),
            "put_back_by": who.as_dict(),
            "put_back_at": _now(),
        }
        _write(docs_dir, data)


def forget_added(docs_dir: Path, filename: str) -> None:
    """Drop who added ``filename``: it was removed without an earlier copy."""
    with _LOCK:
        data = _read(docs_dir)
        if data["added"].pop(filename, None) is not None:
            _write(docs_dir, data)


def added_by(docs_dir: Path) -> dict[str, dict[str, Any]]:
    """filename → who added it (``person_id``, ``name``, ``at``, ``domain``)."""
    with _LOCK:
        return dict(_read(docs_dir)["added"])


def keep_earlier(
    docs_dir: Path,
    filename: str,
    how: How,
    who: Who,
    *,
    domain: str | None = None,
) -> dict[str, Any] | None:
    """Copy ``filename`` aside before it is replaced or removed, and note who
    did it. Returns the earlier copy's entry, or None when there was no such
    document. Raises ``OSError`` when the copy can't be written, so the
    caller doesn't go on to lose the only copy. ``domain`` is the domain the
    document is indexed under now, for one added before this record was
    kept (its record has none)."""
    current = docs_dir / filename
    if not current.is_file():
        return None
    entry_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    earlier_dir = docs_dir / EARLIER_DIR
    earlier_dir.mkdir(parents=True, exist_ok=True)
    copy = earlier_dir / _copy_name(entry_id, filename)
    try:
        shutil.copyfile(current, copy)
        with _LOCK:
            data = _read(docs_dir)
            added = data["added"].pop(filename, None) or {}
            entry = {
                "id": entry_id,
                "filename": filename,
                "how": how,
                "by": who.as_dict(),
                "at": _now(),
                "added_by": {"person_id": added.get("person_id"), "name": added.get("name")},
                "added_at": added.get("at"),
                "domain": added.get("domain") or domain,
            }
            data["earlier"].append(entry)
            _write(docs_dir, data)
    except BaseException:
        # No record entry points at it, so nothing would ever list or
        # remove it: take the copy back too.
        copy.unlink(missing_ok=True)
        raise
    return entry


# Files a change writes beside a document and renames into place: one left
# behind means the process stopped part way (a restart mid-copy). The listing
# skips dotfiles, so nothing else would ever remove it.
LEFTOVER_PATTERNS = (".placing-*", f"{RECORD_NAME}.*.tmp")
LEFTOVER_AGE = timedelta(hours=1)


def prune_quietly(docs_dir: Path) -> None:
    """``prune`` after a change that has already gone through: a failure is
    logged, never turned into an error for that change."""
    try:
        prune(docs_dir)
    except Exception:
        logger.exception("doc_record: couldn't prune earlier copies in %s", docs_dir)
    try:
        remove_leftovers(docs_dir)
    except Exception:
        logger.exception("doc_record: couldn't remove leftover files in %s", docs_dir)


def remove_leftovers(docs_dir: Path, now: datetime | None = None) -> None:
    """Remove half-placed files older than ``LEFTOVER_AGE`` (a change still
    under way is far younger than that, so its file is left alone), and
    earlier copies no record entry points at, past ``KEEP_DAYS``."""
    cutoff = ((now or datetime.now(UTC)) - LEFTOVER_AGE).timestamp()
    if not docs_dir.is_dir():
        return
    for pattern in LEFTOVER_PATTERNS:
        for path in docs_dir.glob(pattern):
            try:
                if path.is_file() and not path.is_symlink() and path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                continue
    # Earlier copies no entry points at (their record was unreadable and
    # moved aside) can't be listed, put back or pruned: removed once they
    # are as old as a listed copy would be kept.
    earlier = docs_dir / EARLIER_DIR
    if not earlier.is_dir():
        return
    copy_cutoff = ((now or datetime.now(UTC)) - timedelta(days=KEEP_DAYS)).timestamp()
    with _LOCK:
        listed = {
            _copy_name(str(e.get("id") or ""), str(e.get("filename") or ""))
            for e in _read(docs_dir)["earlier"]
            if isinstance(e, dict)
        }
        for path in earlier.iterdir():
            try:
                if (
                    path.name not in listed
                    and path.is_file()
                    and not path.is_symlink()
                    and path.stat().st_mtime < copy_cutoff
                ):
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                continue


def prune(docs_dir: Path, now: datetime | None = None) -> None:
    """Remove earlier copies past the newest ``KEEP_PER_DOCUMENT`` of their
    name, or older than ``KEEP_DAYS``. Run after a change has gone through,
    never in the middle of one, so it can't take the copy being put back."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=KEEP_DAYS)
    with _LOCK:
        data = _read(docs_dir)
        seen: dict[str, int] = {}
        keep: list[Any] = []
        drop: list[dict[str, Any]] = []
        for e in reversed(data["earlier"]):
            if not isinstance(e, dict):
                continue
            name = str(e.get("filename") or "")
            if _changing(name):
                # Mid-change: its copies are counted when that change ends.
                keep.append(e)
                continue
            seen[name] = seen.get(name, 0) + 1
            try:
                at = datetime.fromisoformat(str(e.get("at")))
            except ValueError:
                at = None
            if seen[name] > KEEP_PER_DOCUMENT or (at is not None and at < cutoff):
                drop.append(e)
            else:
                keep.append(e)
        if not drop:
            return
        for e in drop:
            path = earlier_path(docs_dir, e)
            if path is not None:
                path.unlink(missing_ok=True)
        data["earlier"] = list(reversed(keep))
        _write(docs_dir, data)


def earlier_copies(docs_dir: Path) -> list[dict[str, Any]]:
    """Every earlier copy still on disk, newest first, with its size."""
    with _LOCK:
        entries = _read(docs_dir)["earlier"]
    out: list[dict[str, Any]] = []
    for e in reversed(entries):
        if not isinstance(e, dict) or not isinstance(e.get("id"), str):
            continue
        path = earlier_path(docs_dir, e)
        if path is None:
            continue
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            continue  # removed since the record was read
        out.append({**e, "size_bytes": size})
    return out


def find_earlier(docs_dir: Path, entry_id: str) -> dict[str, Any] | None:
    with _LOCK:
        entries = _read(docs_dir)["earlier"]
    for e in entries:
        if isinstance(e, dict) and e.get("id") == entry_id:
            return e
    return None


def _copy_name(entry_id: str, filename: str) -> str:
    """An earlier copy's name on disk: its id and the document's suffix."""
    return f"{entry_id}{Path(filename).suffix.lower()}"


def earlier_path(docs_dir: Path, entry: dict[str, Any]) -> Path | None:
    """The earlier copy's file, or None when it is gone or its name isn't a
    bare filename (a hand-edited record can't point outside the folder)."""
    entry_id, filename = str(entry.get("id") or ""), str(entry.get("filename") or "")
    name = _copy_name(entry_id, filename)
    if (
        not entry_id
        or not filename
        or filename.startswith(".")
        or Path(filename).name != filename
        or Path(name).name != name
        or name.startswith(".")
    ):
        return None
    path = docs_dir / EARLIER_DIR / name
    return path if path.is_file() else None


def undo_keep(docs_dir: Path, entry: dict[str, Any]) -> None:
    """Take back a ``keep_earlier`` whose change then failed: the document
    is still there as it was, so its record returns and the copy goes."""
    _first = entry.get("added_by")
    first: dict[str, Any] = _first if isinstance(_first, dict) else {}
    forget_earlier(docs_dir, str(entry["id"]))
    if first.get("person_id") is None and first.get("name") is None and not entry.get("added_at"):
        return
    with _LOCK:
        data = _read(docs_dir)
        data["added"][str(entry["filename"])] = {
            "person_id": first.get("person_id"),
            "name": first.get("name"),
            "at": entry.get("added_at"),
            "domain": entry.get("domain"),
        }
        _write(docs_dir, data)


def forget_earlier(docs_dir: Path, entry_id: str) -> None:
    """Drop an earlier copy for good (its file and its entry): one that was
    put back, or one someone deleted from the list."""
    with _LOCK:
        data = _read(docs_dir)
        keep: list[Any] = []
        for e in data["earlier"]:
            if isinstance(e, dict) and e.get("id") == entry_id:
                path = earlier_path(docs_dir, e)
                if path is not None:
                    path.unlink(missing_ok=True)
                continue
            keep.append(e)
        data["earlier"] = keep
        _write(docs_dir, data)
