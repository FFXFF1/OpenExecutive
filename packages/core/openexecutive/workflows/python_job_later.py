"""Long Python jobs keep running while the chat goes on.

A job on the job runner may take up to ``python_job_background_timeout_s``
(a video from a dozen photos takes a few minutes). A web chat turn that ran
it used to wait the whole time, and the person could do nothing else in
that chat. Now the turn waits ``WAIT_IN_TURN_S`` (``wait_or_carry_on``): a
job done by then answers as before; one still running keeps going on its
own, and the tool tells the model so, which tells the person it will post
the result in the chat.

When the job ends, the Executive takes one more turn in that chat
(``_carry_on``), as the person who asked, the way their own turn would: it
reads the chat and the job's result, posts the result (the file links), and
does any next step the chat laid out for it. It is an unattended turn, so
Approvals, Your rules and In training decide every step it takes, and a step
that waits goes on the asker's own list. It holds the chat's turn lock, as a
web turn does, so it never runs beside one. Open pages read the chat again
(``chat_live``), and each listener (``on_posted``) hears of it: an install
can tell the person's phone.

A job that waited on an Approve card (one that reaches sites, on Careful)
runs the same way once someone taps it (``start_approved``): on its own,
with its result posted in the chat it was asked in, as the person who asked.

A restart cuts a running job off. Each one is kept in ``python_jobs_running``
while it runs, and ``recover`` posts a line in its chat at the next start
saying so, so nobody waits for a result that will never come.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import re
import sqlite3
import time
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# How long a chat turn waits on a job before it carries on without it.
WAIT_IN_TURN_S = 60.0
# What open pages hear when the result is posted: they read the chat again.
POSTED_EVENT = {"type": "turn_ended", "turn_key": "python_job"}
CUT_OFF_REPLY = (
    "The job making the {label} here was cut off when I restarted, so its result never came. "
    "Ask me again and I'll run it again."
)
_LABEL_CHARS = 60
_LABEL_OUT = re.compile(r"[^\w '&,.-]+")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS python_jobs_running (
    job_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    person_id INTEGER,
    label TEXT NOT NULL,
    started_at TEXT NOT NULL,
    -- The job's reply once it ended, while the turn that posts it runs: a
    -- restart then posts it in plain words (``recover``). The chat lists the
    -- job until its result is posted, so an open page reads the chat again
    -- only once the reply is there.
    result TEXT,
    -- 1 when nothing could be posted: the row waits for the next start, and
    -- the chat no longer lists the job.
    stuck INTEGER NOT NULL DEFAULT 0
)
"""


@dataclass(frozen=True)
class Posted:
    """A long job's result, posted in its chat."""

    session_id: str
    person_id: int | None
    label: str
    text: str
    ok: bool


_listeners: list[Callable[[Posted], Awaitable[None]]] = []
# Jobs still running and their carry-on turns, kept so a task isn't dropped.
_tasks: set[asyncio.Task[Any]] = set()
# Chats with a job running on its own now. A chat carries on with one at a
# time: another job there runs inside its turn, as every job did before, so
# a chat never has more than one job running past its turn.
_carrying: set[str] = set()


def on_posted(listener: Callable[[Posted], Awaitable[None]]) -> None:
    """Call ``listener`` each time a long job's result is posted in its chat."""
    _listeners.append(listener)


def can_carry_on() -> bool:
    """Whether this turn may leave a long job running and carry on: a web
    chat turn someone on People is in (a turn without one, a signed-in
    stranger, has every step on a card, which a turn run later as nobody
    would not keep), with a job runner to run it on, in a chat with no other
    job running on its own. Otherwise the job runs in its turn, as before."""
    from openexecutive.config import get_settings
    from openexecutive.orchestrator.schedule_tools import current_session

    session = current_session.get(None)
    return bool(
        get_settings().python_job_runner_url
        and session is not None
        and getattr(session, "from_web_chat", False)
        and not getattr(session, "unattended", False)
        and getattr(session, "session_id", "")
        and isinstance(getattr(session, "caller_person_id", None), int)
        and str(session.session_id) not in _carrying
    )


def claim() -> bool:
    """Claim this turn's chat for a job that may carry on, when it can
    (``can_carry_on``): a second job in the chat, even one started in the
    same round, then runs in its turn. ``wait_or_carry_on`` lets the claim
    go when the job ends in the turn, and ``_after`` when it ends on its own."""
    from openexecutive.orchestrator.schedule_tools import current_session

    if not can_carry_on():
        return False
    _carrying.add(str(current_session.get().session_id))
    return True


def label_of(value: Any) -> str:
    """The few words naming what a job makes ("promo video"): letters,
    digits, spaces and a little punctuation, since the model wrote it on a
    turn that may have read someone else's words."""
    kept = _LABEL_OUT.sub(" ", str(value or ""))
    text = " ".join(kept.split())[:_LABEL_CHARS].strip()
    # Reads well in each line it goes in: "Your file is ready", "Making the file".
    return text or "file"


async def wait_or_carry_on(work: Coroutine[Any, Any, str], *, label: str) -> str:
    """``work``'s reply when it ends within ``WAIT_IN_TURN_S``; else it keeps
    running and the reply says so, and its result is posted in the chat
    when it ends. Stopping the turn while it waits stops the job."""
    from openexecutive.orchestrator.schedule_tools import current_session

    # When the job began, not when it was handed off a minute later.
    began, began_at = time.monotonic(), datetime.now(UTC).isoformat()
    session = current_session.get()
    chat = str(session.session_id)
    task: asyncio.Task[str] = asyncio.create_task(work)
    try:
        done, _ = await asyncio.wait({task}, timeout=WAIT_IN_TURN_S)
    except asyncio.CancelledError:
        task.cancel()
        _carrying.discard(chat)
        raise
    if task in done:
        _carrying.discard(chat)
        return task.result()
    job = _Job(
        job_id=uuid.uuid4().hex, session_id=str(session.session_id),
        person_id=getattr(session, "caller_person_id", None), label=label, started=began,
        started_at=began_at,
    )
    asker = _asker(session)
    recorded: asyncio.Task[None] = asyncio.create_task(asyncio.to_thread(_record, job))
    _tasks.add(recorded)
    recorded.add_done_callback(_tasks.discard)
    try:
        await asyncio.shield(recorded)
    except asyncio.CancelledError:
        # Stopped just as the minute ran out: the job stops too, and its row
        # goes once it is written.
        task.cancel()
        _carrying.discard(chat)
        recorded.add_done_callback(lambda _: _start(asyncio.to_thread(_forget, job.job_id)))
        raise
    _tasks.add(task)
    task.add_done_callback(lambda t: _start(_after(t, job, asker)))
    return json.dumps({
        "running": True,
        "label": label,
        "note": (
            "The job is still running and will keep going on its own (it can take several minutes). "
            "Tell the person in a sentence that it's under way and you'll post the result in this chat when "
            "it's done, and that they can keep chatting meanwhile. Don't run it again or wait for it."
        ),
    })


async def start_approved(
    work: Coroutine[Any, Any, str], *, session_id: str, person_id: int, label: str,
    private: dict[str, Any] | None = None,
) -> str:
    """Run ``work``, a job someone approved on a card, on its own, and post
    its result in ``session_id`` as ``person_id``, the person who asked
    (``_after``), once it ends, with what privacy hid from the turn that
    held it (``private``: ``private_to``, ``private_to_principal``,
    ``documents_viewer``). It claims no chat (``_carrying``): a job the chat
    runs on its own keeps its claim. What the tap is told."""
    began, began_at = time.monotonic(), datetime.now(UTC).isoformat()
    job = _Job(
        job_id=uuid.uuid4().hex, session_id=session_id, person_id=person_id, label=label,
        started=began, started_at=began_at, claimed=False,
    )
    asker: dict[str, Any] = {name: None for name in _KEPT}
    asker.update({k: v for k, v in (private or {}).items() if k in _KEPT})
    asker["caller_person_id"] = person_id
    asker["company_profile"] = await asyncio.to_thread(_profile)
    try:
        await asyncio.to_thread(_record, job)
    except BaseException:
        work.close()
        raise
    task: asyncio.Task[str] = asyncio.get_running_loop().create_task(work)
    _tasks.add(task)
    task.add_done_callback(lambda t: _start(_after(t, job, asker)))
    return json.dumps({
        "running": True,
        "label": label,
        "note": "The job is running; its result will be posted in the chat it was asked in.",
    })


def _profile() -> Any:
    """The company profile for the turn that posts the result, or None."""
    try:
        from openexecutive.onboarding.profile_builder import load_or_create_profile

        profile = load_or_create_profile()
        return None if profile.is_empty() else profile
    except Exception:
        logger.warning("python job: couldn't read the company profile", exc_info=True)
        return None


@dataclass(frozen=True)
class _Job:
    job_id: str
    session_id: str
    person_id: int | None
    label: str
    started: float
    started_at: str = ""
    # Whether it holds its chat's claim (``claim``), let go when it ends.
    claimed: bool = True


# What the follow-up turn keeps of the asking turn, read while that turn is
# still the chat's: who asked (their cards, their level) and what privacy hid
# from it. Nothing else carries over: the chat's live session belongs to
# whoever speaks next, and its trust sets to their turn.
_KEPT = (
    "company_profile", "caller_person_id", "shared_chat", "others_spoke_last", "private_to",
    "private_to_principal", "documents_viewer",
)


def _asker(session: Any) -> dict[str, Any]:
    return {name: getattr(session, name, None) for name in _KEPT}


def _start(coro: Coroutine[Any, Any, None]) -> None:
    # A clean context: a done callback carries the asking turn's, with its
    # audit row scope, delegation pin and approvals, which the unattended
    # turn after the job must not inherit (``audit.context``).
    task = asyncio.get_running_loop().create_task(coro, context=contextvars.Context())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _after(task: asyncio.Task[str], job: _Job, asker: dict[str, Any]) -> None:
    """Post the job's result in its chat and tell the listeners. Never raises."""
    _tasks.discard(task)
    if job.claimed:
        _carrying.discard(job.session_id)
    if task.cancelled():
        # Only shutdown cancels a job that carried on: its row stays as it
        # is, and the next start says the restart cut it off (``recover``).
        return
    if task.exception() is not None:
        logger.error("python job: a long job failed", exc_info=task.exception())
        reply = json.dumps({"error": "the job failed on the server before it could finish"})
    else:
        reply = task.result()
    await asyncio.to_thread(_ended, job.job_id, reply)
    text: str | None
    try:
        text = await _carry_on(job, asker, reply)
    except Exception:
        logger.exception("python job: couldn't post a long job's result in %s", job.session_id)
        # The plain words at least: the files are kept, so their links work.
        text = await _post_plain(job, reply)
    if text is None:
        # Nothing reached the chat: the row stays with the result, so the
        # next start posts it (``recover``), and the chat stops listing it.
        await asyncio.to_thread(_stuck, job.job_id)
        return
    await asyncio.to_thread(_forget, job.job_id)
    if not text:
        return
    posted = Posted(
        session_id=job.session_id, person_id=job.person_id, label=job.label, text=text,
        ok=_ok(reply),
    )
    for listener in list(_listeners):
        try:
            await listener(posted)
        except Exception:
            logger.exception("python job: a listener failed on a posted result")


async def _post_plain(job: _Job, reply: str) -> str | None:
    """Post the result in plain words without a turn: what was posted, ""
    when the chat is gone, None when it couldn't be posted."""
    from openexecutive.memory import episodic
    from openexecutive.memory.session_store import get_session_metadata

    path = episodic.DB_PATH
    try:
        if await asyncio.to_thread(get_session_metadata, job.session_id, path) is None:
            return ""
        text = _plain(job, reply)
        await asyncio.to_thread(_save_reply, job, text, path)
    except Exception:
        logger.exception("python job: couldn't post a long job's result in %s at all", job.session_id)
        return None
    await _saved(job.session_id, path)
    return text


async def _saved(session_id: str, path: Path) -> None:
    """After the reply is saved: the chat's time and the open pages. Best
    effort, so a hiccup here never posts the result twice."""
    from openexecutive.api import chat_live
    from openexecutive.memory.session_store import update_session_timestamp

    try:
        await asyncio.to_thread(update_session_timestamp, session_id, path)
    except Exception:
        logger.warning("python job: couldn't touch the chat after posting", exc_info=True)
    with contextlib.suppress(Exception):
        chat_live.publish(session_id, POSTED_EVENT)


def _ok(reply: str) -> bool:
    try:
        body = json.loads(reply)
    except ValueError:
        return False
    return isinstance(body, dict) and "error" not in body and "files_error" not in body


def _prompt(job: _Job, reply: str, minutes: int) -> str:
    from openexecutive.orchestrator.content_trust import wrap_untrusted

    # What a job printed can quote the files it read, so it is read like any
    # outside text (``outside_content`` checks a python_job block), and the
    # level decides what follows from it.
    return (
        "[PYTHON JOB FINISHED]\n"
        f"The Python job you started in this chat has finished after about {minutes} minute(s), while "
        "the person went on with other things. Its label and its result, as run_python_job returns it:\n"
        f"{wrap_untrusted(f'label: {job.label}{chr(10)}{reply}', source='python_job')}\n\n"
        "Write the reply that posts it in this chat now: what came out, in a sentence or two, with each "
        "file's `show` line exactly as it is. If it failed, say so plainly and what you'd try instead. "
        "Then, if this chat set out a next step that was waiting on this job, do it now as you would on "
        "the person's own turn, and say what you did. Don't ask them anything you can do yourself."
    )


async def _carry_on(job: _Job, asker: dict[str, Any], reply: str) -> str:
    """One unattended turn in the job's chat, as the person who asked: what
    it posted, or "" when the chat is gone or nothing was posted."""
    from openexecutive.api.routes.chat import _acquire_session_turn, _release_session_turn
    from openexecutive.config import get_settings

    settings = get_settings()
    lock = await _acquire_session_turn(
        job.session_id, settings.chat_stream_timeout_s + settings.committee_extra_timeout_s
    )
    try:
        return await _post(job, asker, reply)
    finally:
        _release_session_turn(job.session_id, lock)


async def _post(job: _Job, asker: dict[str, Any], reply: str) -> str:
    from openexecutive.config import get_settings
    from openexecutive.memory import episodic
    from openexecutive.memory.session_store import get_session_metadata, load_messages
    from openexecutive.orchestrator.executive import REFUSED_REPLY, Executive
    from openexecutive.orchestrator.mcp_gateway import ensure_active_gateway
    from openexecutive.orchestrator.schedule_tools import current_session
    from openexecutive.orchestrator.session import Session

    path = episodic.DB_PATH
    if await asyncio.to_thread(get_session_metadata, job.session_id, path) is None:
        return ""  # the chat was deleted while the job ran
    history = await asyncio.to_thread(load_messages, job.session_id, path)
    # A fresh unattended session in that chat, for the person who asked:
    # nobody is there to answer inline, so what waits goes on their list, as
    # for a follow-up they queued. Not the web chat's own: that turn proved
    # who was speaking, and this one has no speaker.
    who = asker.get("caller_person_id")
    person = await asyncio.to_thread(_person, who)
    if (
        person is None or getattr(person, "archived", False) or getattr(person, "kind", "team") != "team"
        # The chat may have changed hands while the job ran (unshared, or
        # it read its owner's mail): the same rule as a web turn's.
        or not await asyncio.to_thread(_may_write, job.session_id, person.id)
    ):
        # Whoever asked isn't on the team now, may no longer write in this
        # chat, or couldn't be looked up: no turn runs for them, as a
        # follow-up they queued wouldn't (``scheduler.runner``). The result
        # goes up in plain words.
        answer = _plain(job, reply)
        await asyncio.to_thread(_save_reply, job, answer, path)
        await _saved(job.session_id, path)
        return answer
    host, shared, others, named = await asyncio.to_thread(_chat_now, job.session_id)
    if named is not None:
        history = named
    carried = Session(
        session_id=job.session_id,
        company_profile=asker.get("company_profile"),
        conversation_history=history,
        unattended=True,
        caller_person_id=who,
        # A teammate's turn runs for them, as their queued follow-ups do
        # (``scheduler.runner``): their rules, their cards.
        run_for_person_id=None if person.is_principal else person.id,
        set_by_person_id=person.id,
        # The chat as it is now, since others may have written in it while
        # the job ran, and as it was when asked, whichever is stricter: a
        # host page's line means it only reads and advises (``from_host``),
        # and a shared chat someone not on it wrote in last runs at its
        # level (``outside_mode``).
        from_host=host,
        shared_chat=shared or asker.get("shared_chat") is True,
        others_spoke_last=others or asker.get("others_spoke_last") is True,
        private_to=asker.get("private_to"),
        private_to_principal=asker.get("private_to_principal") is True,
        documents_viewer=asker.get("documents_viewer"),
    )
    minutes = max(1, round((time.monotonic() - job.started) / 60))
    settings = get_settings()
    answer = ""
    token = current_session.set(carried)
    try:
        # As long as a web turn may take: a turn that hangs would hold the
        # chat's lock, and the result, for good.
        answer = (await asyncio.wait_for(
            Executive(mcp_gateway=await ensure_active_gateway()).chat(
                user_message=_prompt(job, reply, minutes),
                session=carried,
                person_id=job.person_id,
                # Nothing of this turn is the person's own words.
                memory_text="",
            ),
            settings.chat_stream_timeout_s + settings.committee_extra_timeout_s,
        )).strip()
    except Exception:
        logger.exception("python job: the turn after a long job failed in %s", job.session_id)
    finally:
        current_session.reset(token)
    if not answer or answer == REFUSED_REPLY:
        answer = _plain(job, reply)
    await asyncio.to_thread(_save_reply, job, answer, path)
    await _saved(job.session_id, path)
    return answer


def _chat_now(session_id: str) -> tuple[bool, bool, bool, list[dict[str, Any]] | None]:
    """What the web route reads on each turn, read again when the job ends:
    whether a host page wrote in the chat, whether it is shared, whether
    someone no longer in it wrote last, and a shared chat's history with
    each person's line named (None otherwise). Each fails closed."""
    from openexecutive.api.routes.chat import (
        _former_member_spoke_last,
        _host_wrote_quietly,
        _named_history,
        chat_people,
    )
    from openexecutive.memory import episodic
    from openexecutive.memory.session_store import load_messages

    host = _host_wrote_quietly(session_id)
    try:
        people = chat_people(session_id, strict=True)
    except Exception:
        logger.warning("python job: couldn't read who is in %s", session_id, exc_info=True)
        return host, True, True, None
    if not people:
        return host, False, False, None
    names = {pid: name for pid, name, _ in people}
    owner_id = next((pid for pid, _, is_owner in people if is_owner), None)
    try:
        rows = load_messages(session_id, episodic.DB_PATH, with_senders=True)
    except Exception:
        logger.warning("python job: couldn't read who wrote last in %s", session_id, exc_info=True)
        return host, True, True, None
    # Named as the web turn names them, so a line someone else wrote while
    # the job ran isn't read as the asker's own.
    return host, True, _former_member_spoke_last(rows, names, owner_id), _named_history(rows, names, owner_id)


def _may_write(session_id: str, person_id: int) -> bool:
    from openexecutive.api.routes.chat import person_may_write

    return person_may_write(session_id, person_id)


def _person(person_id: Any) -> Any:
    """The asker on People, or None (nobody, or a lookup that failed)."""
    if not isinstance(person_id, int) or isinstance(person_id, bool):
        return None
    from openexecutive.people.store import get_person

    try:
        return get_person(person_id)
    except Exception:
        logger.warning("python job: couldn't look up who asked", exc_info=True)
        return None


def _plain(job: _Job, reply: str) -> str:
    """The result in plain words when the turn couldn't write it."""
    try:
        body = json.loads(reply)
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    if body.get("error") or body.get("files_error"):
        from openexecutive.workflows.python_job import _why

        # The kind of failure only: the message can quote the data the job
        # read, and this line is saved as the Executive's own words.
        return f"Making the {job.label} didn't work ({_why(body)}). Ask me and I'll look into it."
    lines = [f"Your {job.label} is ready."]
    lines += [str(f.get("show")) for f in body.get("files") or [] if isinstance(f, dict) and f.get("show")]
    return "\n\n".join(lines)


# -- Jobs cut off by a restart ------------------------------------------------ #


@contextlib.contextmanager
def _conn(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    from openexecutive.memory import episodic

    with episodic._get_conn(db_path or episodic.DB_PATH) as conn:
        conn.execute(_SCHEMA)
        yield conn


def _record(job: _Job) -> None:
    try:
        with _conn() as conn:
            conn.execute(
                "INSERT INTO python_jobs_running (job_id, session_id, person_id, label, started_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (job.job_id, job.session_id, job.person_id, job.label, job.started_at or datetime.now(UTC).isoformat()),
            )
    except Exception:
        logger.warning("python job: couldn't note a long job", exc_info=True)


def _ended(job_id: str, reply: str) -> None:
    """Note that a long job ended, with its reply."""
    try:
        with _conn() as conn:
            conn.execute("UPDATE python_jobs_running SET result = ? WHERE job_id = ?", (reply, job_id))
    except Exception:
        logger.warning("python job: couldn't note a long job ended", exc_info=True)


def _stuck(job_id: str) -> None:
    try:
        with _conn() as conn:
            conn.execute("UPDATE python_jobs_running SET stuck = 1 WHERE job_id = ?", (job_id,))
    except Exception:
        logger.warning("python job: couldn't note a long job's result is waiting", exc_info=True)


def _save_reply(job: _Job, text: str, path: Path) -> None:
    """Save the reply in the chat, then clear the job's row, on one thread:
    a shutdown while it is awaited can't stop between the two and leave a
    posted result on its row for ``recover`` to post again. (A delete that
    fails right after the save leaves the row; the next start then posts
    the result once more in plain words.)"""
    from openexecutive.memory.session_store import save_message

    save_message(job.session_id, "assistant", text, path)
    _forget(job.job_id)


def _forget(job_id: str) -> None:
    try:
        with _conn() as conn:
            conn.execute("DELETE FROM python_jobs_running WHERE job_id = ?", (job_id,))
    except Exception:
        logger.warning("python job: couldn't clear a long job", exc_info=True)


def running(session_id: str, db_path: Path | None = None) -> list[dict[str, Any]]:
    """The long jobs in a chat whose result isn't posted yet: label and
    when each started. A job that has ended stays listed while its result
    is being posted, so a page that reloads when the list empties finds it."""
    try:
        with _conn(db_path) as conn:
            rows = conn.execute(
                "SELECT label, started_at FROM python_jobs_running WHERE session_id = ? AND stuck = 0 "
                "ORDER BY started_at",
                (session_id,),
            ).fetchall()
    except Exception:
        logger.warning("python job: couldn't read running jobs", exc_info=True)
        return []
    return [{"label": label, "started_at": started} for label, started in rows]


def recover(db_path: Path | None = None) -> int:
    """At start: every long job still listed was cut off by the restart. Say
    so in its chat (if the chat is still there) and clear it. A row whose
    line couldn't be saved stays for the next start. Returns how many were
    told. Never raises."""
    from openexecutive.memory import episodic
    from openexecutive.memory.session_store import get_session_metadata, save_message

    path = db_path or episodic.DB_PATH
    try:
        with _conn(path) as conn:
            rows = conn.execute(
                "SELECT job_id, session_id, person_id, label, result FROM python_jobs_running"
            ).fetchall()
    except Exception:
        logger.warning("python job: couldn't read cut-off jobs", exc_info=True)
        return 0
    told = 0
    for job_id, session_id, person_id, label, result in rows:
        # A job that ended before the restart has its result: posted plainly.
        text = (
            _plain(_Job(job_id, session_id, person_id, label, 0.0), result) if result is not None
            else CUT_OFF_REPLY.format(label=label)
        )
        try:
            if get_session_metadata(session_id, db_path=path) is not None:
                save_message(session_id, "assistant", text, db_path=path)
                told += 1
            with _conn(path) as conn:
                conn.execute("DELETE FROM python_jobs_running WHERE job_id = ?", (job_id,))
        except Exception:
            logger.warning("python job: couldn't tell a chat its job was cut off", exc_info=True)
    return told
