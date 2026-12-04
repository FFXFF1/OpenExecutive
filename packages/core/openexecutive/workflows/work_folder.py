"""The work folder: files a Python job keeps so a later job can pick them up.

A job (``workflows/python_job.py``) starts fresh every time and its result
files expire after a week. A job can also keep some of its result files in a
work folder (``keep_in_work_folder``), and a later job takes them back in by
name (``work_files``). That later job can be in another chat, in a workflow
run or in background work.

**Whose folder.** Every person on the team has one, and the company has one:

* a chat turn uses the folder of the person it is with
  (``levels.turn_for``);
* a workflow step uses the folder of the person the run is for
  (``artifact_records.turn_owner``): its maker on their own or scheduled
  runs, whoever started it otherwise, so no run reads someone else's
  private files; a run nobody's reads the company folder only, and one an
  Executive pass started has none;
* background work uses the folder of the person it is for (or who set it
  up); the Executive's own passes, which are nobody's, use the owner's.

A person's folder is theirs alone: privacy hides it from everyone else, and
the file list and downloads (``api/routes/work_folder.py``) show it only to
them. The company folder shows to everyone on the team, and any job can read
it by naming a file ``company/<name>``. A turn that is with no one on the team
(mail from someone not on People) has no folder, so a job on it keeps nothing
and finds nothing there.

Files live on the company volume under ``work_folder/<owner>/``, next to an
``.index.json`` that records where each file came from and what used it last.
Nothing is cleared on a timer: people remove files themselves (anyone on the team, in the company folder). A save that
would leave the company volume nearly full keeps nothing and says so.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

logger = logging.getLogger(__name__)

COMPANY = "company"
COMPANY_PREFIX = "company/"
# Hidden: no plain file name (``_SAFE_NAME``) can be it.
_INDEX = ".index.json"
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()-]{0,120}\Z")
_OWNER = re.compile(r"^(company|p[0-9]{1,12})\Z")
# Free space a save must leave on the company volume, which also holds the
# database and the knowledge base.
DISK_RESERVE_BYTES = 256 * 2**20
_lock = threading.Lock()


@dataclass
class Entry:
    name: str
    bytes: int
    made_at: str
    made_by: str
    made_in: str
    used_at: str | None = None
    used_by: str | None = None
    used_in: str | None = None
    # Where the content came from: made on a turn that read mail, or that
    # read anything from outside the team. A job that takes the file later
    # carries the same marks into its own turn (``python_job._gather_files``).
    from_mail: bool = False
    from_outside: bool = False
    # Whose work made / last used it (an owner key), so the company folder
    # shows where that happened only to them (``as_json``).
    made_for: str = ""
    used_for: str = ""


@dataclass
class Taken:
    """Work files read for a job, and whether any of them came from mail or
    from outside the team."""
    files: dict[str, bytes]
    from_mail: bool = False
    from_outside: bool = False
    # Taken from a person's own folder: what is made from it stays private.
    from_private: bool = False


def root() -> Path:
    from openexecutive.config import get_settings

    return get_settings().company_profile_path.parent / "work_folder"


def owner_key(person_id: int | None) -> str:
    return COMPANY if person_id is None else f"p{int(person_id)}"


def _folder(owner: str) -> Path:
    if not _OWNER.match(owner):
        raise ValueError(f"bad work folder owner {owner!r}")
    return root() / owner


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _read_index(owner: str) -> dict[str, Entry]:
    path = _folder(owner) / _INDEX
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.warning("work folder: index for %s unreadable; listing what is on disk", owner, exc_info=True)
        raw = {}
    entries: dict[str, Entry] = {}
    for name, row in (raw or {}).items():
        if isinstance(row, dict) and _SAFE_NAME.match(str(name)):
            try:
                entries[str(name)] = Entry(
                    name=str(name), bytes=int(row.get("bytes") or 0),
                    made_at=str(row.get("made_at") or ""), made_by=str(row.get("made_by") or ""),
                    made_in=str(row.get("made_in") or ""),
                    used_at=row.get("used_at"), used_by=row.get("used_by"), used_in=row.get("used_in"),
                    from_mail=bool(row.get("from_mail")), from_outside=bool(row.get("from_outside")),
                    made_for=str(row.get("made_for") or ""), used_for=str(row.get("used_for") or ""),
                )
            except (TypeError, ValueError):
                continue
    # Files on disk the index lost track of still show, plainly.
    folder = _folder(owner)
    if folder.is_dir():
        for child in folder.iterdir():
            if child.is_file() and child.name != _INDEX and _SAFE_NAME.match(child.name) and child.name not in entries:
                stat = child.stat()
                made = datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds")
                # Where it came from is unknown: counted as mail and outside.
                entries[child.name] = Entry(
                    child.name, stat.st_size, made, "", "", from_mail=True, from_outside=True,
                )
    return {n: e for n, e in entries.items() if (folder / n).is_file()}


def _write_index(owner: str, entries: dict[str, Entry]) -> None:
    folder = _folder(owner)
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".index-")
    with os.fdopen(fd, "w") as f:
        json.dump({n: asdict(e) for n, e in entries.items()}, f)
    os.replace(tmp, folder / _INDEX)


def list_files(owner: str) -> list[Entry]:
    """The folder's files, most recently made or used first."""
    with _lock:
        entries = _read_index(owner)
    return sorted(entries.values(), key=lambda e: e.used_at or e.made_at, reverse=True)


def path_of(owner: str, name: str) -> Path | None:
    """A file in ``owner``'s folder, or None (bad name, or not there)."""
    if not _SAFE_NAME.match(name) or name == _INDEX:
        return None
    try:
        folder = _folder(owner).resolve()
    except ValueError:
        return None
    path = (folder / name).resolve()
    return path if path.is_file() and path.is_relative_to(folder) else None


def keep(
    owner: str, files: Mapping[str, Path | bytes], *, made_by: str, made_in: str,
    from_mail: bool = False, from_outside: bool = False, made_for: str = "",
) -> list[str] | str:
    """Keep ``files`` (name → bytes, or a file on disk to copy) in ``owner``'s
    folder, replacing any of the same name. ``from_mail`` / ``from_outside``:
    the turn that made them read mail / anything from outside the team.
    Returns the names kept, or an error for the model when they would not
    fit."""
    import shutil

    bad = [n for n in files if not _SAFE_NAME.match(n) or n == _INDEX]
    if bad:
        return f"can't keep {bad[0][:80]!r}: use a plain file name"
    with _lock:
        entries = _read_index(owner)
        if owner == COMPANY:
            # Chosen while the folder is held, so two keeps at once can't
            # both take the free name.
            files = _beside_others(entries, files, made_for)
        sizes = {n: (len(v) if isinstance(v, bytes) else v.stat().st_size) for n, v in files.items()}
        folder = _folder(owner)
        folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(folder).free - sum(sizes.values()) < DISK_RESERVE_BYTES:
            return (
                "the company's disk is too full to keep these files; nothing was kept. Tell the person "
                "they can remove files they no longer need under Documents, Work folder"
            )
        now = _now()
        for name, value in files.items():
            # Written beside it, then moved into place: a job reading the old
            # file meanwhile never sees half of the new one.
            fd, tmp = tempfile.mkstemp(dir=folder, prefix=".keep-")
            os.close(fd)
            try:
                if isinstance(value, bytes):
                    Path(tmp).write_bytes(value)
                else:
                    shutil.copyfile(value, tmp)
                os.replace(tmp, folder / name)
            except OSError:
                # No stray copy left behind, hidden from the list for good.
                Path(tmp).unlink(missing_ok=True)
                raise
            entries[name] = Entry(
                name, sizes[name], now, made_by, made_in, from_mail=from_mail, from_outside=from_outside,
                made_for=made_for,
            )
        _write_index(owner, entries)
    return sorted(files)


def take(
    owners: list[str], names: list[str], *, used_by: str, used_in: str, max_bytes: int | None = None,
    used_for: str = "",
) -> Taken | str:
    """Read ``names`` for a job: a plain name from the first of ``owners`` (the
    person's own folder), ``company/<name>`` from the company folder. Marks
    each as used. ``max_bytes``: the room left for the job's inputs, checked
    before anything is read. Returns the files with where they came from, or
    an error for the model."""
    found: dict[str, tuple[str, Path]] = {}
    from_mail = from_outside = False
    for raw in names:
        name = str(raw)
        if name.startswith(COMPANY_PREFIX):
            owner, plain = COMPANY, name[len(COMPANY_PREFIX):]
        elif owners:
            owner, plain = owners[0], name
        else:
            return "there is no work folder on this turn, so leave out work_files"
        if owner not in owners:
            owner_label = "the company's" if owner == COMPANY else "this"
            return f"{owner_label} work folder isn't open to this job"
        path = path_of(owner, plain)
        if path is None:
            here = [e.name for e in list_files(owner)][:30]
            where = "the company work folder" if owner == COMPANY else "the work folder"
            return (
                f"no file named {plain[:80]!r} in {where}"
                + (f"; it has: {', '.join(here)}" if here else "; it is empty")
            )
        if plain in found:  # input-safety
            return f"two work files are both named {plain[:80]!r}; take one of them per job"
        found[plain] = (owner, path)
    try:
        total = sum(p.stat().st_size for _, p in found.values())
    except OSError:
        return "a work file was removed just now; check the work folder and try again"
    if max_bytes is not None and total > max_bytes:  # input-safety
        return (
            f"those work files come to more than a job can take in ({max_bytes // 2**20} MB left); "
            "take fewer or smaller ones"
        )
    out: dict[str, bytes] = {}
    used: dict[str, list[str]] = {}
    for plain, (owner, path) in found.items():
        try:
            out[plain] = path.read_bytes()
        except OSError:
            # Removed since it was found.
            return f"no file named {plain[:80]!r} in the work folder any more"
        used.setdefault(owner, []).append(plain)
    now = _now()
    with _lock:
        for owner, plain_names in used.items():
            entries = _read_index(owner)
            for plain in plain_names:
                entry = entries.get(plain)
                # Not in the index: where it came from is unknown.
                from_mail = from_mail or entry is None or entry.from_mail
                from_outside = from_outside or entry is None or entry.from_outside
                if plain in entries:
                    entries[plain].used_at, entries[plain].used_by, entries[plain].used_in = now, used_by, used_in
                    entries[plain].used_for = used_for
            try:
                _write_index(owner, entries)
            except OSError:
                logger.warning("work folder: couldn't mark %s files used", owner, exc_info=True)
    return Taken(
        out, from_mail=from_mail, from_outside=from_outside, from_private=any(o != COMPANY for o in used),
    )


def remove(owner: str, name: str) -> bool:
    """Remove one file. False when it wasn't there."""
    with _lock:
        path = path_of(owner, name)
        if path is None:
            return False
        path.unlink()
        entries = _read_index(owner)
        entries.pop(name, None)
        _write_index(owner, entries)
    return True


@dataclass(frozen=True)
class Here:
    """The work folders open to a job right now: ``own`` is where it keeps
    files (None: nowhere), ``readable`` what it may take from, and who and
    what to record as making or using a file."""

    own: str | None
    readable: tuple[str, ...]
    by: str
    where: str


def here() -> Here:
    """The work folders for a job started now (module docstring)."""
    from openexecutive.orchestrator import levels
    from openexecutive.orchestrator.schedule_tools import current_session
    from openexecutive.workflows import chat_tools

    chain, _creator = chat_tools.running()
    if chain:
        # The folder of the person the run is for (``turn_owner``): its maker
        # on their own or scheduled runs, whoever started it otherwise, so
        # nobody's run reads someone else's private files. A run one of the
        # Executive's passes started has no folder.
        from openexecutive.orchestrator.artifact_records import turn_owner

        if chat_tools.started_by_a_pass():
            return Here(None, (), "workflow", chain[-1])
        runner = turn_owner()
        if runner is None:
            # Nobody started it by hand: its schedule, which runs it as its
            # maker (a workflow saved before makers were recorded: the
            # owner's, as all were then).
            runner = _creator
            if runner is None:
                from openexecutive.people.store import find_principal_person

                principal = find_principal_person()
                if principal is None:
                    return Here(None, (), "workflow", chain[-1])
                runner = principal.id
        who = levels.turn_for(SimpleNamespace(caller_person_id=runner))
        if who.who not in (levels.OWNER, levels.TEAMMATE) or who.person is None:
            return Here(None, (), "workflow", chain[-1])
        own = owner_key(who.person.id)
        return Here(own, (own, COMPANY), "workflow", chain[-1])
    session = current_session.get()
    title = str(getattr(session, "title", "") or "")
    if session is None or getattr(session, "unattended", False) is True:
        # Who the run is for: the person a scheduled run is for, else who set
        # it up, else whose turn it carries on. A run with none of these (the
        # Executive's own passes) is the owner's, as its files were before:
        # never the company's, which the whole team sees.
        # A run for a contact is its team member's who set it up; one with
        # nobody on the team behind it keeps nothing.
        named = False
        for field in ("run_for_person_id", "set_by_person_id", "caller_person_id"):
            pid = getattr(session, field, None) if session is not None else None
            if isinstance(pid, int) and not isinstance(pid, bool):
                named = True
                who = levels.turn_for(SimpleNamespace(caller_person_id=pid))
                if who.who in (levels.OWNER, levels.TEAMMATE) and who.person is not None:
                    own = owner_key(who.person.id)
                    return Here(own, (own, COMPANY), "background work", title)
        if named:
            return Here(None, (), "background work", title)
        from openexecutive.people.store import find_principal_person

        principal = find_principal_person()
        if principal is None:
            return Here(None, (), "background work", title)
        own = owner_key(principal.id)
        return Here(own, (own, COMPANY), "background work", title or "the Executive's own work")
    who = levels.asking(session)
    if who.who == levels.NOBODY:
        # A turn private to the owner is still theirs.
        who = levels.turn_for(session)
    if who.who in (levels.OWNER, levels.TEAMMATE) and who.person is not None:
        own = owner_key(who.person.id)
        return Here(own, (own, COMPANY), "chat", str(getattr(session, "session_id", "") or title))
    return Here(None, (), "chat", "")


def names_for_prompt(owners: list[str], limit: int = 30) -> dict[str, list[str]]:
    """The file names a job on this turn may name, for the tool's reply when
    a name is wrong and for ``list``: the person's own and the company's."""
    out: dict[str, list[str]] = {}
    for owner in owners:
        names = [e.name for e in list_files(owner)][:limit]
        out["company" if owner == COMPANY else "yours"] = names
    return out


def caller_owner(request: Any) -> str | None:
    """The folder of the person calling an API route: theirs when they are on
    the team, else None (no folder)."""
    from openexecutive.api.routes.chat import _resolve_caller_person_id
    from openexecutive.orchestrator import levels

    try:
        found = levels.turn_for(SimpleNamespace(caller_person_id=_resolve_caller_person_id(request)))
    except Exception:
        logger.warning("work folder: couldn't tell who is calling", exc_info=True)
        return None
    if found.who in (levels.OWNER, levels.TEAMMATE) and found.person is not None:
        return owner_key(found.person.id)
    return None


def caller_sees(request: Any, owner: str) -> bool:
    """Whether the caller sees ``owner``'s folder: their own, and the
    company's for anyone on the team."""
    mine = caller_owner(request)
    return mine is not None and owner in (mine, COMPANY)


def _beside_others(
    entries: dict[str, Entry], files: Mapping[str, Path | bytes], made_for: str,
) -> dict[str, Path | bytes]:
    """``files`` for a folder others share (the company's), each one that
    someone else's file already names kept as "name (2)" instead, so
    nobody's file is replaced by another person."""
    taken = {n for n, e in entries.items() if e.made_for != made_for}
    out: dict[str, Path | bytes] = {}
    for name, value in files.items():
        stem, dot, ext = name.rpartition(".")
        if not dot:
            stem, ext = name, ""
        chosen, n = name, 2
        while chosen in taken or chosen in out:
            # Kept within a plain name's length (``_SAFE_NAME``), or it could
            # never be seen, taken or removed again.
            suffix = f" ({n})"
            short_ext = ext[: max(0, 120 - len(suffix) - len(dot))]
            chosen = f"{stem[: 121 - len(suffix) - len(dot) - len(short_ext)]}{suffix}{dot}{short_ext}"
            n += 1
        out[chosen] = value
    return out


def as_json(entry: Entry, viewer: str | None = None) -> dict[str, Any]:
    """``entry`` for the Work folder page. Shown to ``viewer`` in a folder
    others see too (the company's), where someone else's work happened (a
    chat, a background job's title) is left out, and "you" is said only to
    the person who added it."""
    row = asdict(entry)
    made_for, used_for = row.pop("made_for"), row.pop("used_for")
    row.pop("from_mail"), row.pop("from_outside")
    if viewer is not None:
        if made_for != viewer:
            row["made_in"] = ""
            if row["made_by"] == "you":
                row["made_by"] = "teammate"
        if used_for != viewer:
            row["used_in"] = None
    return row
