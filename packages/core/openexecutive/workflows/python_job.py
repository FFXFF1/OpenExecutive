"""Python jobs: library-heavy work on files (split a PDF, build a spreadsheet,
draw a chart) in a WebAssembly sandbox.

``run_script`` (Monty) decides what to do and calls the Executive's tools;
it can't run libraries. ``run_python_job`` is the workshop for that: Python
in Pyodide (WebAssembly) with a fixed, bundled set of libraries (pypdf,
openpyxl, pandas, numpy, matplotlib, Pillow, lxml, python-docx, python-pptx,
fpdf2, XlsxWriter), run by Deno in a process of its own per job.

**The sandbox is Deno, not Pyodide.** Pyodide's Python can call into its
JavaScript runtime, so under plain Node a job could read the server's
environment (API keys), its files and the network. Deno is started with read
access to the sandbox folder and the worker script only: no network, no
environment, no writes, no processes. Files go in on stdin and come back on
stdout, so the job never needs a file or network permission.

A job sees only what it is handed: files from the Knowledge library, named
by the caller; the files attached to the chat message being answered, as
sent (workflows/turn_files.py); text the caller passes; and ``inputs``.
Result files are kept for ``_KEEP_DAYS`` under the company folder and served
to the principal at ``GET /python-jobs/{job}/{file}``.

A job that worked can be kept as a Custom tool (``save_as``, a saved tool of
kind ``python``, workflows/saved_tools.py) and run again by name with new
``inputs`` and files, so a job done before costs no code-writing tokens.
Every job is metered: one ``python_job`` audit row with its time, CPU,
memory and bytes, which ``GET /audit/usage`` sums (``python_jobs``).

The sandbox is installed by the API image (``docker/Dockerfile``) under
``PYTHON_SANDBOX_DIR``; ``available()`` is false without it, and the tool
is then not offered.

A deployment can run jobs elsewhere instead: with ``PYTHON_JOB_RUNNER_URL``
set, ``run_job`` POSTs each job there (``_run_remote``) and reads back the
same result object the local worker prints, so files, caps, kept results and
metering work the same. The runner is trusted to isolate jobs as the local
sandbox does. A runner may turn a job away with ``{"run_locally": true}`` in a
non-200 reply (for example, the deployment's quota for it is used up): the
job then runs in the local sandbox when this machine has one
(``_local_sandbox_ready``), and fails with the runner's reason otherwise.

A runner that can open sites (``PYTHON_JOB_RUNNER_SITES``) lets a job name
the ones it needs (``sites``: an API, pages to read); only those open, for
that job only. Reaching a site is reaching outside: the dispatch guard
notices it (``levels.JOB_SITES``) and the level decides, so on Careful such a
job waits on an Approve card, and the tap runs it with its result posted in
the chat it was asked in (``_run_approved``). Such a job never falls back to
the local sandbox, which has no network.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import functools
import json
import logging
import os
import re
import resource
import shutil
import tempfile
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)

TOOL_NAME = "run_python_job"
_WORKER = Path(__file__).with_name("python_job_worker.mjs")
MAX_CODE_CHARS = 20_000
_MAX_INPUT_FILES = 10
_MAX_INPUT_BYTES = 25 * 2**20
# What a job given too many or too big files says: both limits, worded for
# either one, since a job can be over one or both.
_LIMITS = f"at most {_MAX_INPUT_FILES} files and {_MAX_INPUT_BYTES // 2**20} MB in all"
_TOO_MUCH = (
    f"too many or too large files for one job ({_LIMITS}). To the person: that is more than "
    f"can be opened here at once ({_LIMITS}): a single file over {_MAX_INPUT_BYTES // 2**20} MB "
    "is too big to open here; otherwise they can go a few at a time"
)
_MAX_OUTPUT_FILES = 20
# Free space a streamed reply must leave on the company volume.
_DISK_RESERVE_BYTES = 256 * 2**20
# Bytes streamed replies in progress have been allowed but not yet written.
_promised_bytes = 0
_MAX_OUTPUT_BYTES = 25 * 2**20
# What the API reads back from a job: the output files base64'd (4/3) plus
# result and printed text. Anything bigger is refused unread, so a job can't
# make the API itself run out of memory.
_MAX_STDOUT_BYTES = _MAX_OUTPUT_BYTES * 4 // 3 + 2**20
# V8's own heap, and the WebAssembly memory Python lives in (pages of 64 KiB:
# 768 MB). Buffers outside both are held by the process data limit
# (PYTHON_JOB_MEMORY_MB, set in _limit_memory).
_V8_FLAGS = "--max-old-space-size=256,--wasm-max-mem-pages=12288"
_KEEP_DAYS = 7
# All kept result files together; the oldest jobs go first past it. The
# company volume also holds the database and the knowledge base.
_KEEP_TOTAL_BYTES = 500 * 2**20
# A job on the remote runner may make bigger files (a video): they come
# back after its result, each written to disk as it arrives, never held
# whole in memory.
_MAX_STREAMED_BYTES = 200 * 2**20
_STREAM_CHUNK = 2**20
# Jobs prune after they finish, outside the job slot.
_prune_lock = threading.Lock()
# One job at a time per process: each takes 200-450 MB while it runs.
_slot = asyncio.Semaphore(1)
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()-]{0,120}\Z")
_JOB_ID = re.compile(r"^[0-9a-f]{32}\Z")
# Beside a job's result files: whose they are (``job_owner``).
OWNER_FILE = ".owner"
# And who the reply showing them is for (``job_viewer``), when that is
# someone else: the person who started another's workflow.
VIEWER_FILE = ".viewer"

_MAX_INPUTS_CHARS = 20_000
# Sites one job may name: each one host ("api.shopify.com"), never every
# host under a name (``*.``: on a platform strangers share, that is all of
# them), an address, a single word or everything.
MAX_SITES = 10
_SITE = re.compile(r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$")
_LOCAL_NAMES = (
    "localhost", "local", "internal", "localdomain", "home.arpa", "flycast", "lan", "home", "corp", "intranet", "svc",
)
# Names that resolve to whatever address they spell (1.2.3.4.nip.io,
# 7f000001.08080808.rbndr.us).
_ADDRESS_NAMES = (
    "nip.io", "sslip.io", "xip.io", "traefik.me", "localtest.me", "lvh.me", "nip.direct", "rbndr.us", "1u.ms",
    "localhost.direct", "local.gd", "vcap.me", "localho.st",
)
_ALL_DIGITS = re.compile(r"^[0-9]+$")
# The chat a job held on a card was asked in, set by the dispatch guard when
# it holds it (never the model's) and read only while the tap carries it out.
HELD_CHAT_KEY = "_chat"

TOOL_DEFINITION: dict[str, Any] = {
    "name": TOOL_NAME,
    "description": (
        "Run Python with real libraries, on attached files or on data you have or "
        "make up, when a job needs more than your tools: split or merge PDFs and read their pages (pypdf), read or build "
        "spreadsheets (openpyxl, pandas), analyse data (pandas, numpy), draw charts "
        "(matplotlib; whenever the person asks for a chart, graph or plot, draw it "
        "here as a PNG, never as text bars or characters), work with images (Pillow), and make documents, from scratch "
        "or from files: Word (python-docx, imported as docx), PowerPoint "
        "(python-pptx, as pptx), laid-out PDFs (fpdf2, as fpdf), Excel with charts "
        "(openpyxl, xlsxwriter). These make files to download; for a Google Doc, "
        "Sheet or Slides use the connected Google Workspace tools instead. Input "
        "files are under /in, named "
        "as given; write result files to /out and the person gets a download link "
        "for each. The value of the last expression and anything printed come back "
        "to you. A job has no internet and no other files; only the libraries "
        "listed are installed. "
        f"It takes at most {_MAX_INPUT_FILES} files and {_MAX_INPUT_BYTES // 2**20} MB of them in all. "
        "Pass any file by its handle in files (the file "
        "itself, never retype its text): mail:<message_id>#<n> for an attachment of "
        "an email in their mailbox, drive:<file_id> for a Google Drive file, "
        "file:<name> for a file sent in this chat (now or earlier) or made by an "
        "earlier job. Each result file comes back with its handle, which "
        "ghostwrite_email (files) and save_file take, so split, attach and save "
        "in one go without asking them to send or download anything. Files "
        "attached to the person's message also go by name in attachment_files, "
        "Knowledge-library files by name in knowledge_files, and other text you "
        "already have (data from a tool) in text_files. Each run starts fresh and "
        "takes a few seconds, so do the whole job in one call. To keep a job that "
        "worked for next time, also pass save_as (a snake_case name) and "
        "description (one sentence on what it does and which files and inputs it "
        "takes); write such code to read its per-run values from the dict "
        "`inputs`. list_saved_tools shows kept jobs (run_with run_python_job); run "
        "one with tool (its name), inputs and its files instead of code. Files a later "
        "job will want (cleaned data, a draft to build on) go in the work folder: name "
        "them in keep_in_work_folder, and a later job, in this chat or any other, a "
        "workflow or background work, takes them with work_files. Say in the answer "
        "which files you kept there."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "code": {"type": "string", "description": "Python source. Instead of tool."},
            "tool": {
                "type": "string",
                "description": "Instead of code: the name of a kept Python job to run again.",
            },
            "inputs": {
                "type": "object",
                "description": "Values for this run, read by the code as the dict `inputs`.",
            },
            "files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "File handles (mail:<message_id>#<n>, drive:<file_id>, file:<name>), copied to /in by name; a second file of a name already there comes in as \"<name> (2).<ext>\", in the order given.",
            },
            "attachment_files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Names of files attached to the person's message, copied to /in as sent.",
            },
            "knowledge_files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "File names from the Knowledge library, copied to /in.",
            },
            "text_files": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Name -> text content, written to /in as text files.",
            },
            "work_files": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Files kept in the work folder by an earlier job, copied to /in: a plain name from "
                    "the person's own folder, company/<name> from the company's."
                ),
            },
            "keep_in_work_folder": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Names of result files (written to /out) to keep in the work folder too, so a later "
                    "job in any chat, workflow or background work can take them back with work_files. "
                    "company/<name> keeps one in the company's folder, which everyone on the team sees."
                ),
            },
            "save_as": {
                "type": "string",
                "description": "Optional, with code: keep the job as a Custom tool under this snake_case name if it works.",
            },
            "label": {
                "type": "string",
                "description": "A few words naming what the job makes (\"promo video\"), shown while it runs.",
            },
            "description": {
                "type": "string",
                "description": "With save_as: one sentence on what it does and which files and inputs it takes.",
            },
        },
    },
}


def _sandbox_dir() -> Path:
    from openexecutive.config import get_settings

    return Path(get_settings().python_sandbox_dir)


def available() -> bool:
    """Whether jobs are on and something can run them: a remote runner
    (``PYTHON_JOB_RUNNER_URL``) or the local sandbox."""
    from openexecutive.config import get_settings

    settings = get_settings()
    if not settings.python_jobs_enabled:
        return False
    if settings.python_job_runner_url:
        return True
    return _local_sandbox_ready()


def _local_sandbox_ready() -> bool:
    """Whether this machine has the local sandbox installed."""
    base = _sandbox_dir()
    return (base / "deno").is_file() and (base / "pyodide" / "pyodide.mjs").is_file()


def jobs_dir() -> Path:
    from openexecutive.config import get_settings

    return get_settings().company_profile_path.parent / "python_jobs"


def _err(message: str) -> str:
    return json.dumps({"error": message})


def _limit_memory(limit_mb: int) -> Any:
    """For the sandbox process, before it runs: a data limit (RLIMIT_DATA),
    which also bounds memory the V8 flags don't (JavaScript buffers); first in
    line if the machine runs out of memory, so the job dies and not the API;
    and a lower CPU priority, so chat and the scheduler stay responsive."""

    def apply() -> None:
        size = limit_mb * 2**20
        resource.setrlimit(resource.RLIMIT_DATA, (size, size))
        try:
            with open("/proc/self/oom_score_adj", "w") as f:
                f.write("1000")
        except OSError:
            pass
        os.nice(10)

    return apply


async def _read_line(stream: asyncio.StreamReader, limit: int) -> bytes | None:
    """Read up to the first newline (or the end), or None once past ``limit``.
    The worker prints its result as one line of JSON."""
    chunks: list[bytes] = []
    size = 0
    while chunk := await stream.read(2**16):
        end = chunk.find(b"\n")
        if end >= 0:
            chunk = chunk[:end]
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
        if end >= 0:
            break
    return b"".join(chunks)


async def _read_head(stream: asyncio.StreamReader, limit: int) -> bytes:
    """Read a stream to its end, keeping its first ``limit`` bytes: draining
    the rest keeps the process from blocking on a full pipe."""
    kept = b""
    while chunk := await stream.read(2**16):
        if len(kept) < limit:
            kept += chunk[: limit - len(kept)]
    return kept


# Past the job's own limit, how long sending its files to the runner and
# getting the results back may take before the job is given up on: a fixed
# margin plus the most it may stream back (_MAX_STREAMED_BYTES) at a slow
# but working rate, so only a runner that stops sending is cut off.
RUNNER_MARGIN_S = 180.0
SLOWEST_TRANSFER_BYTES_PER_S = 256 * 1024


def _runner_deadline_s(timeout_s: float) -> float:
    return timeout_s + RUNNER_MARGIN_S + _MAX_STREAMED_BYTES / SLOWEST_TRANSFER_BYTES_PER_S


async def run_job(
    code: str,
    files: dict[str, bytes],
    *,
    timeout_s: float,
    memory_mb: int = 1536,
    inputs: dict[str, Any] | None = None,
    local_timeout_s: float | None = None,
    sites: list[str] | None = None,
) -> dict[str, Any]:
    """Run one job in a fresh sandbox process, which exits when the job ends.
    Never raises (cancellation aside, which kills the process). The reply
    carries ``_usage`` ({peak_mb, cpu_ms}, either None when unknown), read
    from the process itself rather than from anything the job printed.
    With ``PYTHON_JOB_RUNNER_URL`` set the job runs there instead.
    ``local_timeout_s`` (default ``timeout_s``) bounds a job run here: a long
    timeout meant for the runner never holds the one local slot that long.
    ``sites`` go to the runner, which opens them for the job; such a job
    never runs here, where there is no network."""
    from openexecutive.config import get_settings

    settings = get_settings()
    if settings.python_job_runner_url:
        try:
            # A whole deadline, not just httpx's per-read one: a runner that
            # never finishes its reply would otherwise keep the job, and the
            # result a chat was promised, waiting for good (Test lab 12-03).
            result = await asyncio.wait_for(_run_remote(
                settings.python_job_runner_url, settings.python_job_runner_key or "",
                code, files, timeout_s=timeout_s, memory_mb=memory_mb, inputs=inputs, sites=sites,
            ), _runner_deadline_s(timeout_s))
        except TimeoutError:
            logger.warning("python job: the runner didn't answer within %d s", int(_runner_deadline_s(timeout_s)))
            return {"error": "the job didn't finish in time, so nothing came back from it",
                    "_usage": {"peak_mb": None, "cpu_ms": None}}
        if not result.pop("_run_locally", False):
            return result
        if sites or not _local_sandbox_ready():
            return result
        logger.info("python job: the runner turned the job away; running it in the local sandbox")
    base = _sandbox_dir()
    wheels = sorted(str(p) for p in (base / "wheels").glob("*.whl"))
    job = json.dumps({
        "code": code,
        "inputs": inputs or {},
        "pyodide": str(base / "pyodide"),
        "wheels": wheels,
        "files": {n: base64.b64encode(b).decode() for n, b in files.items()},
        "max_file_bytes": _MAX_OUTPUT_BYTES,
        "max_total_bytes": _MAX_OUTPUT_BYTES,
        "max_files": _MAX_OUTPUT_FILES,
    }).encode() + b"\n"
    async with _slot:
        # Deno writes its own caches there whatever the job's permissions,
        # and a job can feed them: a folder of the job's own, off the company
        # volume, gone when the job ends (--no-code-cache keeps it small).
        deno_dir = await asyncio.to_thread(tempfile.mkdtemp, prefix="pyjob-")
        try:
            return await _run_in(
                base, job, deno_dir, timeout_s=min(timeout_s, local_timeout_s or timeout_s), memory_mb=memory_mb,
            )
        finally:
            await asyncio.to_thread(shutil.rmtree, deno_dir, True)


def _runner_client(timeout_s: float) -> httpx.AsyncClient:
    # Proxies from the environment are fine; redirects are not followed, so
    # the job and the key go to the configured URL only.
    return httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=10.0), follow_redirects=False)


def _text(value: Any, limit: int) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


async def _turned_away(resp: httpx.Response) -> str | None:
    """For a non-200 reply: the runner's reason ("" when it gave none) if it
    asked for the job to run locally (``{"run_locally": true}``), else None.
    Reads at most a few KiB of the reply."""
    raw = b""
    async for chunk in resp.aiter_bytes():
        raw += chunk
        if len(raw) > 4096:
            return None
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(body, dict) or body.get("run_locally") is not True:
        return None
    return _text(body.get("reason"), 300) or ""


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**40 else None


async def _run_remote(
    url: str, key: str, code: str, files: dict[str, bytes], *,
    timeout_s: float, memory_mb: int, inputs: dict[str, Any] | None, sites: list[str] | None = None,
) -> dict[str, Any]:
    """Run one job on the remote runner. The request is the job the local
    worker reads (less its sandbox paths) plus the time and memory limits;
    the reply is the worker's result object, with ``usage`` ({peak_mb,
    cpu_ms}) measured by the runner. Never raises (cancellation aside); the
    result object is read only up to the cap a local job's stdout has, and
    only its known fields are kept.

    The job asks for its result files after the result (``stream_files``):
    the runner then sends the result object, a newline, and each file in
    ``file_sizes``, exactly that many bytes, in order. Each is written to a
    folder of its own under ``jobs_dir()`` as it arrives and comes back in
    ``_paths`` (name -> path) with that folder in ``_staged``; a runner that
    sends the files inside the result as before still works."""
    job = {
        "code": code,
        "inputs": inputs or {},
        "files": {n: base64.b64encode(b).decode() for n, b in files.items()},
        "max_file_bytes": _MAX_OUTPUT_BYTES,
        "max_total_bytes": _MAX_OUTPUT_BYTES,
        "max_files": _MAX_OUTPUT_FILES,
        # Read only by a runner that sends files after the result: its caps
        # then. One that doesn't keeps to the caps above, as before.
        "stream_files": True,
        "stream_max_bytes": _MAX_STREAMED_BYTES,
        "timeout_s": timeout_s,
        "memory_mb": memory_mb,
    }
    if sites:
        # The runner's side of it: open only these names, for this job only,
        # and never a loopback, link-local, private or metadata address one
        # resolves to. The names here are what a person approves, not that
        # boundary.
        job["sites"] = list(sites)
    usage: dict[str, int | None] = {"peak_mb": None, "cpu_ms": None}
    staged: Path | None = None
    try:
        # The runner applies timeout_s to the job itself; the margin covers
        # sending the files and getting the results back.
        async with _runner_client(timeout_s + 60) as client, client.stream(
            "POST", url, json=job, headers={"Authorization": f"Bearer {key}"},
        ) as resp:
            if resp.status_code != 200:
                logger.warning("python job: runner answered HTTP %s", resp.status_code)
                failed: dict[str, Any] = {
                    "error": f"the job runner could not run the job (HTTP {resp.status_code})", "_usage": usage,
                }
                turned_away = await _turned_away(resp)
                if turned_away is not None:
                    failed["_run_locally"] = True
                    if turned_away:
                        failed["error"] = turned_away
                return failed
            chunks = resp.aiter_bytes(_STREAM_CHUNK)
            raw = bytearray()
            rest: bytes | None = None
            async for chunk in chunks:
                cut = chunk.find(b"\n")
                if cut >= 0:
                    raw += chunk[:cut]
                    rest = chunk[cut + 1:]
                    break
                raw += chunk
                if len(raw) > _MAX_STDOUT_BYTES:
                    return {"error": "the job's output was too large; nothing was kept", "_usage": usage}
            if len(raw) > _MAX_STDOUT_BYTES:
                return {"error": "the job's output was too large; nothing was kept", "_usage": usage}
            try:
                body = json.loads(raw)
            except ValueError:
                body = None
            if body is None and rest is not None:
                # Not one line of JSON: an old-format reply written over
                # several lines (no file bytes follow those). Read it whole.
                raw += b"\n" + rest
                async for chunk in chunks:
                    raw += chunk
                    if len(raw) > _MAX_STDOUT_BYTES:
                        return {"error": "the job's output was too large; nothing was kept", "_usage": usage}
                rest = None
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = None
                if isinstance(body, dict) and "file_sizes" in body:
                    body = None
            if not isinstance(body, dict):
                return {"error": "the job runner sent back something unreadable", "_usage": usage}
            paths: dict[str, Path] = {}
            passed: list[str] = []
            if rest is not None and "file_sizes" not in body:
                # The old format: the result alone, maybe with a trailing
                # newline; anything after it is not ours to read.
                trailing = bytearray(rest)
                async for chunk in chunks:
                    trailing += chunk
                    if len(trailing) > 4096:
                        break
                if trailing.strip():
                    return {"error": "the job runner sent back something unreadable", "_usage": usage}
                rest = None
            if rest is None and body.get("file_sizes"):
                # Files were listed but none of their bytes came.
                raise _CutOff("")
            if rest is not None:
                sizes = _listed_sizes(body.get("file_sizes"))
                sent_inside = body.get("files")
                inline: dict[str, Any] = sent_inside if isinstance(sent_inside, dict) else {}
                if sizes is None or len(inline) + len(sizes) > _MAX_OUTPUT_FILES:
                    return {"error": "the job runner listed result files it couldn't send", "_usage": usage}
                staged = jobs_dir() / ".incoming" / uuid.uuid4().hex
                await asyncio.to_thread(staged.mkdir, parents=True, exist_ok=True)
                # Leave room for the database and knowledge base on the same
                # volume, counting the bytes other replies are still owed.
                global _promised_bytes
                free = (await asyncio.to_thread(shutil.disk_usage, staged)).free
                owed = sum(size for _, size in sizes)
                if free - _promised_bytes < owed + _DISK_RESERVE_BYTES:
                    await _drop(staged)
                    return {"error": "there isn't room on disk for the job's result files", "_usage": usage}
                _promised_bytes += owed
                try:
                    paths, passed = await _receive(sizes, rest, chunks, staged, taken=set(inline))
                finally:
                    # Written or dropped: the disk itself shows it from here.
                    _promised_bytes -= owed
    except httpx.TimeoutException:
        await _drop(staged)
        return {"error": f"the job ran past its {int(timeout_s)} s limit", "_usage": usage}
    except httpx.HTTPError as exc:
        await _drop(staged)
        logger.warning("python job: runner unreachable: %s", type(exc).__name__)
        return {"error": "the job runner could not be reached", "_usage": usage}
    except _CutOff:
        await _drop(staged)
        return {"error": "the job's result files were cut off on the way back", "_usage": usage}
    except _Overrun:
        await _drop(staged)
        return {"error": "the job's result files didn't match their listed sizes", "_usage": usage}
    except OSError:
        await _drop(staged)
        logger.warning("python job: couldn't write the result files", exc_info=True)
        return {"error": "the job's result files couldn't be saved; nothing was kept", "_usage": usage}
    except BaseException:
        await _drop(staged)
        raise
    reported = body.get("usage")
    if not isinstance(reported, dict):
        reported = {}
    usage = {"peak_mb": _count(reported.get("peak_mb")), "cpu_ms": _count(reported.get("cpu_ms"))}
    out: dict[str, Any] = {"_usage": usage}
    for field, limit in (("result", _MAX_INPUTS_CHARS), ("error", 2000), ("printed", 8000)):
        if (text := _text(body.get(field), limit)) is not None:
            out[field] = text
    sent = body.get("files")
    if isinstance(sent, dict) and sent:
        # The runner is another server: check every file is text that decodes
        # as base64 before the handler decodes it for real.
        try:
            ok = all(isinstance(n, str) and isinstance(b, str) and base64.b64decode(b, validate=True) is not None
                     for n, b in sent.items())
        except (binascii.Error, ValueError):
            ok = False
        if not ok:
            await _drop(staged)
            return {"error": "the job runner sent back a file it couldn't read", "_usage": usage}
        out["files"] = sent
    if staged is not None:
        out["_paths"], out["_staged"] = paths, staged
    skipped = [n for n in body["skipped"] if isinstance(n, str)] if isinstance(body.get("skipped"), list) else []
    # Streamed files read past (an unsafe or repeated name) are reported the
    # same way as the ones the runner left out.
    if skipped or passed:
        out["skipped"] = (skipped + passed)[:2 * _MAX_OUTPUT_FILES]
    return out


class _CutOff(Exception):
    """A streamed result file ended before its listed size."""


class _Overrun(Exception):
    """Bytes came after the last listed result file: a size was wrong."""


def _listed_sizes(listed: Any) -> list[tuple[str, int]] | None:
    """The runner's ``file_sizes`` as (name, size), or None when any entry
    is unusable or they pass the limits: every byte after the result belongs
    to some listed file, so one bad entry spoils the whole reply."""
    if not isinstance(listed, list) or len(listed) > _MAX_OUTPUT_FILES:
        return None
    sizes: list[tuple[str, int]] = []
    for item in listed:
        if not (isinstance(item, list) and len(item) == 2):
            return None
        name, size = item
        if not isinstance(size, int) or isinstance(size, bool) or size < 0 or not isinstance(name, str):
            return None
        sizes.append((name, size))
    if sum(size for _, size in sizes) > _MAX_STREAMED_BYTES:
        return None
    return sizes


async def _receive(
    sizes: list[tuple[str, int]], first: bytes, chunks: Any, folder: Path,
    *, taken: frozenset[str] | set[str] = frozenset(),
) -> tuple[dict[str, Path], list[str]]:
    """Write each listed file to ``folder`` from the reply's bytes, exactly
    its size; a file not safely named, or named like one already sent inside
    the result (``taken``), is read past and not kept, and its name is
    returned with the kept paths. Raises ``_CutOff``
    when the reply ends early and ``_Overrun`` when bytes follow the last
    file."""
    buffer = bytearray(first)
    paths: dict[str, Path] = {}
    passed: list[str] = []
    for name, size in sizes:
        keep = bool(_SAFE_NAME.match(name)) and name not in paths and name not in taken
        path = folder / name
        handle = await asyncio.to_thread(path.open, "wb") if keep else None
        left = size
        try:
            while left:
                if not buffer:
                    try:
                        buffer += await chunks.__anext__()
                    except StopAsyncIteration:
                        raise _CutOff(name) from None
                    continue
                piece = bytes(buffer[:left])
                del buffer[:len(piece)]
                left -= len(piece)
                if handle is not None:
                    await asyncio.to_thread(handle.write, piece)
        finally:
            if handle is not None:
                await asyncio.to_thread(handle.close)
        if keep:
            paths[name] = path
        else:
            passed.append(name[:200])
    if buffer:
        raise _Overrun()
    async for chunk in chunks:
        if chunk:
            raise _Overrun()
    return paths, passed


async def _drop(folder: Path | None) -> None:
    if folder is not None:
        await asyncio.to_thread(shutil.rmtree, folder, True)


def _proc_usage(pid: int) -> dict[str, int | None]:
    """The process's peak memory (VmHWM) and CPU time so far, from /proc;
    None for what can't be read (it already exited, or no /proc)."""
    peak_mb: int | None = None
    cpu_ms: int | None = None
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                peak_mb = int(line.split()[1]) // 1024
                break
        # Fields after the parenthesised name; utime and stime are 14 and 15.
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        ticks = os.sysconf("SC_CLK_TCK")
        cpu_ms = (int(fields[11]) + int(fields[12])) * 1000 // ticks
    except (OSError, ValueError, IndexError):
        pass
    return {"peak_mb": peak_mb, "cpu_ms": cpu_ms}


async def _run_in(
    base: Path, job: bytes, deno_dir: str, *, timeout_s: float, memory_mb: int
) -> dict[str, Any]:
    proc = await asyncio.create_subprocess_exec(
        str(base / "deno"), "run", "--no-prompt", "--quiet", "--no-remote", "--no-code-cache",
        f"--v8-flags={_V8_FLAGS}", f"--allow-read={base},{_WORKER}", str(_WORKER),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        # Nothing of the server's environment: no keys, no proxies.
        env={"PATH": "/usr/bin:/bin", "HOME": str(base), "DENO_NO_UPDATE_CHECK": "1",
             "DENO_DIR": deno_dir},
        preexec_fn=_limit_memory(memory_mb),
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    usage: dict[str, int | None] = {"peak_mb": None, "cpu_ms": None}

    def stop() -> None:
        # Measured just before the kill, while /proc still has it.
        usage.update(_proc_usage(proc.pid))
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        if proc.stdin is not None:
            proc.stdin.close()

    async def exchange() -> tuple[bytes | None, bytes]:
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        # One line of JSON; stdin stays open so the worker waits, after its
        # result, for stop() to measure it.
        proc.stdin.write(job)
        await proc.stdin.drain()
        err_task = asyncio.create_task(_read_head(proc.stderr, 2**16))
        out = await _read_line(proc.stdout, _MAX_STDOUT_BYTES)
        # The result line is in hand, stdout ended, or it passed its cap:
        # stop the process now. Waiting for it to exit would let job code that
        # keeps running (a Worker, a disabled Deno.exit, a closed stdout) hold
        # the slot to the timeout.
        stop()
        err = await err_task
        await proc.wait()
        return out, err

    try:
        out, err = await asyncio.wait_for(exchange(), timeout=timeout_s)
    except TimeoutError:
        stop()
        await proc.wait()
        return {"error": f"the job ran past its {int(timeout_s)} s limit", "_usage": usage}
    except BaseException:
        proc.kill()
        await proc.wait()
        raise
    if out is None:
        return {"error": "the job's output was too large; nothing was kept", "_usage": usage}
    # The exit code doesn't count once the worker printed its result: the
    # process is killed as soon as stdout ends.
    try:
        body = json.loads(out)
    except ValueError:
        body = None
    if isinstance(body, dict):
        body["_usage"] = usage
        return body
    detail = (err or b"").decode(errors="replace")[-400:]
    logger.warning("python job: sandbox exited %s: %s", proc.returncode, detail)
    return {"error": "the job stopped: it may have run out of memory or crashed", "_usage": usage}


def _knowledge_file(name: str) -> Path | None:
    from openexecutive.orchestrator.document_tools import _company_docs_dir

    if not _SAFE_NAME.match(name):
        return None
    docs = _company_docs_dir()
    path = (docs / name).resolve()
    return path if path.is_file() and path.is_relative_to(docs) else None


def _prune(root: Path) -> None:
    """Drop jobs past their days, then the oldest while all kept files pass
    _KEEP_TOTAL_BYTES."""
    with _prune_lock:
        try:
            _prune_unlocked(root)
        except FileNotFoundError:
            # A folder went while it was being measured; the next job's
            # prune picks up the rest.
            logger.info("python job: a result folder went while pruning", exc_info=True)


def _prune_unlocked(root: Path) -> None:
    if not root.is_dir():
        return
    # Deno's cache from before jobs had a folder of their own.
    shutil.rmtree(root / ".deno", ignore_errors=True)
    # Files still arriving from the runner stay; ones left by a restart go.
    incoming = root / ".incoming"
    if incoming.is_dir():
        for child in incoming.iterdir():
            try:
                arrived = child.stat().st_mtime
            except FileNotFoundError:
                continue  # kept or dropped by its job since iterdir()
            if arrived < time.time() - 86400:
                shutil.rmtree(child, ignore_errors=True)
    cutoff = time.time() - _KEEP_DAYS * 86400
    jobs: list[tuple[float, int, Path]] = []
    for child in root.iterdir():
        if not _JOB_ID.match(child.name):
            continue
        mtime = child.stat().st_mtime
        if mtime < cutoff:
            shutil.rmtree(child, ignore_errors=True)
            continue
        size = sum(f.stat().st_size for f in child.iterdir() if f.is_file())
        jobs.append((mtime, size, child))
    total = sum(size for _, size, _ in jobs)
    for _, size, child in sorted(jobs, key=lambda j: j[0]):
        if total <= _KEEP_TOTAL_BYTES:
            break
        shutil.rmtree(child, ignore_errors=True)
        total -= size


async def _gather_files(
    tool_input: dict[str, Any], *, chat_gone: bool = False,
) -> tuple[dict[str, bytes], list[str], tuple[bool, bool, bool]] | str:
    """The job's input files, the attachments among them, and whether any
    work file among them came from mail / from outside (a workflow step or a
    scheduled run has no turn to mark, so the job carries it itself), or an
    error.
    ``chat_gone``: approved on a card that kept no chat, so the asking
    message's files can't be found."""
    from openexecutive.orchestrator import file_refs, take_the_lead
    from openexecutive.workflows import turn_files

    # A job approved on a card runs after the asking turn, which held the
    # message's files: it finds them in the copy its chat kept. Any other
    # job takes this message's files only.
    tapped = take_the_lead.carrying_out()
    files: dict[str, bytes] = {}
    attached: list[str] = []
    for name in tool_input.get("attachment_files") or []:
        if tapped:
            found = file_refs.conversation_file(str(name))
        else:
            data = turn_files.get(str(name))
            found = None if data is None else (turn_files.safe_name(str(name)), data)
        if found is None and chat_gone:
            return _err(
                f"{str(name)[:80]!r} came with the message that asked, and those files don't last until "
                "the card is approved here; nothing ran. Ask for the job again from the web chat, or with "
                "the file in Knowledge"
            )
        if found is None:
            names = file_refs.available_names() if tapped else turn_files.names()
            return _err(
                f"no file named {str(name)[:80]!r} is attached to this message"
                + (f"; attached: {', '.join(names)}" if names else "; nothing is attached")
            )
        name, data = found
        files[name] = data
        attached.append(name)
    if tool_input.get("files"):
        try:
            handled = await file_refs.resolve(tool_input.get("files"), max_bytes=_MAX_INPUT_BYTES)
        except file_refs.RefError as exc:
            return _err(str(exc))
        if handled.skipped:
            return _err(_TOO_MUCH)
        from openexecutive.orchestrator.mail_file_save import _free_name

        for item in handled.items:
            # Two emails' "invoice.pdf" are two inputs: the later one in the
            # order given comes in as "invoice (2).pdf", as the tool says.
            name = _free_name(turn_files.safe_name(item.name), {n.lower() for n in files})
            files[name] = item.data
    for name in tool_input.get("knowledge_files") or []:
        path = _knowledge_file(str(name))
        if path is None:
            return _err(f"no Knowledge file named {str(name)[:80]!r}")
        files[path.name] = await asyncio.to_thread(path.read_bytes)
    work_marks = (False, False, False)
    work_names = tool_input.get("work_files") or []
    if work_names:
        from openexecutive.workflows import work_folder

        if not isinstance(work_names, list):  # input-safety
            return _err("work_files must be a list of file names")
        where = work_folder.here()
        taken = await asyncio.to_thread(
            work_folder.take, list(where.readable), [str(n) for n in work_names], used_by=where.by, used_in=where.where,
            used_for=where.own or "", max_bytes=max(0, _MAX_INPUT_BYTES - sum(map(len, files.values()))),
        )
        if isinstance(taken, str):
            return _err(taken)
        clash = sorted(set(taken.files) & set(files))
        if clash:  # input-safety
            return _err(f"a work file and another input are both named {clash[0][:80]!r}; take one of them")
        _carry_where_from(taken)
        work_marks = (taken.from_mail, taken.from_outside, taken.from_private)
        files.update(taken.files)
    text_files = tool_input.get("text_files") or {}
    if not isinstance(text_files, dict):
        return _err("text_files must map names to text")
    for name, text in text_files.items():
        if not _SAFE_NAME.match(str(name)) or not isinstance(text, str):
            return _err(f"bad text file {str(name)[:80]!r}")
        files[str(name)] = text.encode()
    if len(files) > _MAX_INPUT_FILES or sum(map(len, files.values())) > _MAX_INPUT_BYTES:
        return _err(_TOO_MUCH)
    return files, attached, work_marks


def _carry_where_from(taken: Any) -> None:
    """Work files made on a turn that read mail or outside text bring that
    into this turn, as a ``file:`` or ``mail:`` input would: the turn counts
    as having read mail, and outside text goes to the check like any read,
    so ``levels`` decides what follows."""
    from openexecutive.orchestrator import file_refs, outside_content

    if taken.from_mail:
        file_refs.note_mail_file_used()
    if not taken.from_outside:
        return
    for data in taken.files.values():
        try:
            outside_content.mark_pending(outside_content.QUOTED, data.decode("utf-8"))
        except UnicodeDecodeError:
            # Not text, so nothing can check it.
            outside_content.mark(outside_content.ATTACHMENT)


def site_name(value: Any) -> str | None:
    """``value`` as a site a job may name (lower case, no trailing dot), or
    None when it isn't one: an address or a name that spells one, a single
    word, a wildcard, a link rather than a host, or a local name."""
    if not isinstance(value, str):
        return None
    site = value.strip().lower()
    if not site.isascii() or any(c.isspace() or not c.isprintable() for c in site):
        return None
    site = site.rstrip(".")
    if not _SITE.fullmatch(site):
        return None
    if any(site == n or site.endswith("." + n) for n in (*_LOCAL_NAMES, *_ADDRESS_NAMES)):
        return None
    if sum(1 for label in site.split(".") if _ALL_DIGITS.match(label)) >= 4:
        return None  # an address spelled out under a name
    return site


def sites_offered() -> bool:
    """Whether jobs here may name sites: a runner that opens them."""
    from openexecutive.config import get_settings

    settings = get_settings()
    return bool(settings.python_job_runner_url and settings.python_job_runner_sites)


def names_sites(tool_input: Any) -> bool:
    """Whether a run_python_job call names sites to reach: what the dispatch
    guard notices (``levels.JOB_SITES``). Only a list the handler would
    take counts; anything else (sites not offered here, not a list, a name
    that isn't a host) the handler turns away in its own turn, where the
    model can fix it, rather than on a card that could never run."""
    if not isinstance(tool_input, dict) or not tool_input.get("sites"):
        return False
    sites = _sites(tool_input)
    return isinstance(sites, list) and bool(sites)


def _sites(tool_input: dict[str, Any]) -> list[str] | str:
    """The sites the call names, cleaned and sorted ([] for none), or the
    tool's error for a list that isn't one."""
    given = tool_input.get("sites")
    if not given:
        return []
    if not sites_offered():
        return _err(
            "jobs here run without the internet, so leave out sites; get what the job needs "
            "with your other tools first and pass it in text_files or files"
        )
    if not isinstance(given, list) or len(given) > MAX_SITES:  # input-safety
        return _err(f"sites must be a list of at most {MAX_SITES} host names")
    named = [site_name(s) for s in given]
    bad = [str(g)[:80] for g, n in zip(given, named, strict=True) if n is None]
    if bad:  # input-safety
        return _err(
            "each site is one host name like api.example.com, not a wildcard, a link or an "
            f"address: {', '.join(bad[:3])}"
        )
    return sorted({n for n in named if n})


async def handle_run_python_job(tool_input: dict[str, Any]) -> str:
    from openexecutive.config import get_settings
    from openexecutive.orchestrator import take_the_lead
    from openexecutive.workflows import saved_tools

    if not available():
        return _err("Python jobs aren't available on this server.")
    settings = get_settings()
    sites = _sites(tool_input)
    if isinstance(sites, str):
        return sites
    held_chat = tool_input.get(HELD_CHAT_KEY)
    asker = take_the_lead.carried_for()
    if sites and take_the_lead.carrying_out() and isinstance(held_chat, str) and held_chat and asker is not None:
        # Held on a card, now approved: run it in the chat it was asked in,
        # as the person who asked, and post its result there.
        return await _run_approved(tool_input, sites, held_chat, asker)
    # Approved on a card with no chat or asker to post to (a turn with no
    # session, a sender who isn't on People): it runs here, read the way the
    # tap path reads it, as from outside and never kept.
    carried = bool(sites) and take_the_lead.carrying_out()
    if carried:
        tool_input = {k: v for k, v in tool_input.items() if k not in ("save_as", "description", HELD_CHAT_KEY)}
    code = tool_input.get("code")
    tool_name = tool_input.get("tool")
    save_as = tool_input.get("save_as")
    inputs = tool_input.get("inputs")
    if inputs is None:
        inputs = {}
    if not isinstance(inputs, dict) or len(json.dumps(inputs, default=str)) > _MAX_INPUTS_CHARS:
        return _err("inputs must be an object of at most 20,000 characters as JSON")
    if (code is None) == (tool_name is None):
        return _err("pass either code or tool (a kept job's name), not both")

    saved: Any = None
    if tool_name is not None:
        if not settings.saved_tools_enabled:
            return _err("Kept tools are turned off")
        if save_as is not None:
            return _err("save_as goes with new code, not a kept job")
        try:
            saved = saved_tools.get(str(tool_name))
        except Exception:
            logger.warning("python job: couldn't read saved tool %r", str(tool_name)[:60], exc_info=True)
            return _err("the kept job couldn't be read just now; nothing ran")
        if saved is None or not saved.enabled:
            # list_saved_tools comes with run_script, which an install may not
            # offer, so the kept jobs are named here too.
            kept = [t.name for t in saved_tools.list_tools(enabled_only=True) if t.kind == "python"]
            return _err(
                f"no Custom tool named {str(tool_name)[:60]!r} is turned on"
                + (f"; kept Python jobs: {', '.join(kept[:30])}" if kept else "")
            )
        if saved.kind != "python":
            return _err(f"{saved.name!r} is a script tool: run it with run_script(tool=...)")
        code = saved.script
    if not isinstance(code, str) or not code.strip() or len(code) > MAX_CODE_CHARS:
        return _err(f"code must be Python source of at most {MAX_CODE_CHARS} characters")

    gathered = await _gather_files(tool_input, chat_gone=carried)
    if isinstance(gathered, str):
        return gathered
    files, attached, (work_mail, work_outside, work_private) = gathered

    # Read now, while this turn is still the one asking (a long job's reply
    # is written after the turn has ended), and again when the job ends, for
    # a read that ran beside it in the same round (``_run_and_reply``).
    from openexecutive.orchestrator import outside_content
    from openexecutive.workflows import python_job_later

    # The asking turn's record, kept: once that turn ends, ``current()`` no
    # longer finds it, and a long job ends after it.
    turn_outside = outside_content.current()
    read_outside = carried or work_outside or (save_as is not None and _read_outside_this_turn(turn_outside))
    from_mail = carried or work_mail or _used_mail()
    if not python_job_later.claim():
        return await _run_and_reply(
            code, files, attached, inputs, saved, save_as, tool_input,
            timeout_s=_in_turn_timeout_s(settings), read_outside=read_outside, from_mail=from_mail,
            turn_outside=turn_outside, sites=sites, from_private=work_private,
        )
    # A web chat with a job runner: a long job keeps going on its own after
    # a minute, and its result is posted in the chat when it ends.
    timeout_s = max(settings.python_job_timeout_s, settings.python_job_background_timeout_s)
    return await python_job_later.wait_or_carry_on(
        _run_and_reply(
            code, files, attached, inputs, saved, save_as, tool_input,
            timeout_s=timeout_s, read_outside=read_outside, from_mail=from_mail,
            turn_outside=turn_outside, sites=sites, from_private=work_private,
        ),
        label=python_job_later.label_of(tool_input.get("label")),
    )


def _in_turn_timeout_s(settings: Any) -> float:
    """How long a job may run when its turn waits for it. Someone waiting on
    a chat answer gets ``python_job_timeout_s``; background work and workflow
    steps, which nobody watches, get the long limit
    (``python_job_background_timeout_s``) when a job runner takes it."""
    from openexecutive.orchestrator.schedule_tools import current_session
    from openexecutive.workflows import chat_tools

    short = float(settings.python_job_timeout_s)
    if not settings.python_job_runner_url:
        return short
    session = current_session.get(None)
    unwatched = bool(chat_tools.running()[0]) or session is None or getattr(session, "unattended", False) is True
    return max(short, float(settings.python_job_background_timeout_s)) if unwatched else short


async def _run_approved(tool_input: dict[str, Any], sites: list[str], chat: str, person_id: int) -> str:
    """A job that reached outside and waited on a card, carried out after
    the tap: its files found in ``chat`` as ``person_id``, the person who
    asked, then run on its own, its result posted in that chat
    (``python_job_later.start_approved``). Never kept as a Custom tool: the
    turn that asked may have read someone else's words."""
    from openexecutive.config import get_settings
    from openexecutive.orchestrator import take_the_lead
    from openexecutive.orchestrator.schedule_tools import current_session
    from openexecutive.orchestrator.session import Session
    from openexecutive.workflows import python_job_later, saved_tools

    if not await asyncio.to_thread(python_job_later._may_write, chat, person_id):  # input-safety
        return _err("the chat this job was asked in is gone or no longer theirs; nothing ran")
    settings = get_settings()
    asked = {k: v for k, v in tool_input.items() if k not in ("save_as", "description", HELD_CHAT_KEY)}
    code = asked.get("code")
    if (code is None) == (asked.get("tool") is None):
        return _err("pass either code or tool (a kept job's name), not both; nothing ran")
    saved: Any = None
    if asked.get("tool") is not None:
        try:
            saved = saved_tools.get(str(asked["tool"])) if settings.saved_tools_enabled else None
        except Exception:
            logger.warning("python job: couldn't read saved tool %r", str(asked["tool"])[:60], exc_info=True)
            return _err("the kept job couldn't be read just now; nothing ran")
        if saved is None or not saved.enabled or saved.kind != "python":
            return _err(f"no kept Python job named {str(asked['tool'])[:60]!r} is turned on; nothing ran")
        code = saved.script
    if not isinstance(code, str) or not code.strip() or len(code) > MAX_CODE_CHARS:
        return _err(f"code must be Python source of at most {MAX_CODE_CHARS} characters")
    inputs = asked.get("inputs") or {}
    if not isinstance(inputs, dict) or len(json.dumps(inputs, default=str)) > _MAX_INPUTS_CHARS:
        return _err("inputs must be an object of at most 20,000 characters as JSON")
    outer = current_session.get()
    # What privacy hid from the turn that held it, kept by the job and by the
    # turn that posts its result.
    private: dict[str, Any] = {
        "documents_viewer": getattr(outer, "documents_viewer", None),
        "private_to": getattr(outer, "private_to", None),
        "private_to_principal": take_the_lead.carried_private(),
    }
    # The chat it was asked in, as the person who asked: its files are found
    # there, and what it makes is kept there.
    in_chat = Session(
        session_id=chat, caller_person_id=person_id, unattended=True,
        documents_viewer=private["documents_viewer"], private_to=private["private_to"],
        private_to_principal=private["private_to_principal"],
    )
    token = current_session.set(in_chat)
    try:
        gathered = await _gather_files(asked)
    finally:
        current_session.reset(token)
    if isinstance(gathered, str):
        return gathered
    files, attached, (_mail, _outside, work_private) = gathered
    timeout_s = max(settings.python_job_timeout_s, settings.python_job_background_timeout_s)

    async def work() -> str:
        token = current_session.set(in_chat)
        try:
            # Whether the asking turn read mail isn't known here: its files
            # count as made from mail, the stricter reading.
            return await _run_and_reply(
                code, files, attached, inputs, saved, None, asked,
                timeout_s=timeout_s, read_outside=True, from_mail=True, sites=sites,
                from_private=work_private,
            )
        finally:
            current_session.reset(token)

    return await python_job_later.start_approved(
        work(), session_id=chat, person_id=person_id, label=python_job_later.label_of(asked.get("label")),
        private=private,
    )


async def _run_and_reply(
    code: str, files: dict[str, bytes], attached: list[str], inputs: dict[str, Any], saved: Any,
    save_as: Any, tool_input: dict[str, Any], *, timeout_s: float, read_outside: bool,
    from_mail: bool, turn_outside: Any = None, sites: list[str] | None = None, from_private: bool = False,
) -> str:
    """Run the job and write the tool's reply: its result, kept files and
    links, and the saved tool. Never raises (cancellation aside)."""
    from openexecutive.config import get_settings
    from openexecutive.workflows import saved_tools, work_folder

    settings = get_settings()
    # Whose folder the job keeps files in: read now, while this is still the
    # turn (or the workflow step) that asked.
    try:
        here = work_folder.here()
    except Exception:
        # People unreadable: no folder, and the job's files are the owner's.
        logger.warning("python job: couldn't tell whose work folder this is", exc_info=True)
        here = work_folder.Here(None, (), "", "")
    where = here if tool_input.get("keep_in_work_folder") else None
    viewer = _viewer_key()
    started = time.monotonic()
    body = await run_job(
        code, files, timeout_s=timeout_s,
        memory_mb=settings.python_job_memory_mb, inputs=inputs,
        # A long job's time is the runner's: here, the usual limit.
        local_timeout_s=settings.python_job_timeout_s,
        sites=sites,
    )
    # The round's other tools ran beside the job: one may have read mail or
    # outside text meanwhile. Whichever reading is stricter counts.
    read_outside = read_outside or (save_as is not None and _read_outside_this_turn(turn_outside))
    from_mail = from_mail or _used_mail()
    usage = body.pop("_usage", None) or {}
    reported_rss = body.pop("rss_mb", None)
    out_files = body.pop("files", None) or {}
    out_paths: dict[str, Path] = body.pop("_paths", None) or {}
    staged: Path | None = body.pop("_staged", None)
    reply: dict[str, Any] = {
        k: v for k, v in body.items() if k in ("result", "error", "printed", "skipped") and v
    }
    kept_bytes = 0
    decoded: dict[str, bytes] = {}
    if out_files:
        encoded = {
            n: b for n, b in out_files.items()
            if isinstance(n, str) and isinstance(b, str) and _SAFE_NAME.match(n)
        }
        # Sizes checked on the encoded text, before anything is decoded.
        too_big = sum(len(b) for b in encoded.values()) * 3 // 4 > _MAX_OUTPUT_BYTES
        if len(encoded) > _MAX_OUTPUT_FILES or too_big:
            reply["files_error"] = "the result files are too many or too large; none kept"
        else:
            decoded = {n: base64.b64decode(b) for n, b in encoded.items()}
            kept_bytes = sum(map(len, decoded.values()))
    try:
        if "files_error" in reply:
            pass
        elif out_paths:
            # Files sent after the result, with any that came inside it, are
            # kept together under one job.
            kept_bytes += sum([(await asyncio.to_thread(path.stat)).st_size for path in out_paths.values()])
            reply.update(await _keep(decoded, out_paths, from_mail=from_mail, owner=here.own, viewer=viewer))
        elif decoded:
            reply.update(await _keep(decoded, from_mail=from_mail, owner=here.own, viewer=viewer))
    finally:
        await _drop(staged)
    job_folder = reply.pop("_folder", None)
    if where is not None:
        reply.update(await asyncio.to_thread(
            _keep_in_work_folder, where, tool_input, job_folder,
            from_mail=from_mail, from_outside=read_outside or _read_anything_outside(turn_outside),
            from_private=from_private,
        ))
    # After keeping, so the new files count toward the total.
    await asyncio.to_thread(_prune, jobs_dir())
    ok = "error" not in reply and "files_error" not in reply
    duration_ms = int((time.monotonic() - started) * 1000)
    reply["seconds"] = round(duration_ms / 1000, 1)

    if saved is not None:
        try:
            saved_tools.record_run(
                saved.name, saved.version, ok=ok, calls=0, duration_ms=duration_ms, origin="chat"
            )
        except Exception:
            logger.warning("python job: run of %r not recorded", saved.name, exc_info=True)
        reply["saved_tool"] = {"name": saved.name, "version": saved.version}
    elif save_as is not None:
        if read_outside:
            # A kept tool lasts and its description reaches later turns: not
            # on a turn whose words may be someone else's.
            reply["save_error"] = (
                "not saved: this turn read their mail or something from outside the "
                "team. The job itself ran; offer to keep it when they ask in a new message."
            )
        else:
            reply.update(_save(str(save_as), str(tool_input.get("description") or ""), code, ok))

    peak_mb = usage.get("peak_mb")
    if peak_mb is None and isinstance(reported_rss, int) and 0 <= reported_rss < 2**20:
        peak_mb = reported_rss
    _meter({
        "ok": ok,
        "duration_ms": duration_ms,
        "cpu_ms": usage.get("cpu_ms"),
        "peak_mb": peak_mb,
        "files_in": len(files),
        "bytes_in": sum(map(len, files.values())),
        "attachments": len(attached),
        "files_out": len(reply.get("files") or []),
        "bytes_out": kept_bytes,
        "code_chars": len(code),
        "saved_tool": saved.name if saved is not None else None,
        "saved_as": (reply.get("saved") or {}).get("name"),
        # Why it failed, so a failure can be traced (Test lab 11-25: two
        # spreadsheet jobs failed with no reason kept): the error's last
        # line, short.
        "error": None if ok else _why(reply),
        # The sites it reached, so every job's reach is on the record.
        "sites": sites or None,
    })
    return json.dumps(reply, ensure_ascii=False)


def _used_mail() -> bool:
    """Whether this turn read mail or used a mail file, so what the job makes
    counts as made from mail. Fails closed."""
    from openexecutive.orchestrator.file_refs import turn_used_mail_files

    try:
        return turn_used_mail_files()
    except Exception:
        logger.warning("python job: couldn't tell whether the turn used mail", exc_info=True)
        return True


def _read_outside_this_turn(turn_outside: Any = None) -> bool:
    """Whether this turn read the owner's mail or anything from outside the
    team. ``turn_outside``, the asking turn's record kept when the job
    started, is read even after that turn has ended. Fails closed."""
    from openexecutive.delegation.settings import turn_delegation
    from openexecutive.orchestrator import outside_content
    from openexecutive.orchestrator.schedule_tools import current_session

    try:
        pinned = turn_delegation(current_session.get())
        if bool(getattr(pinned, "read_mail", False)) or outside_content.read_outside():
            return True
        return turn_outside is not None and (turn_outside.read or bool(turn_outside.pending))
    except Exception:
        return True


def _read_anything_outside(turn_outside: Any = None) -> bool:
    """Whether this turn read anything from outside the team at all, even
    what the check passed as clean (``TurnOutside.outside_read``): a file
    made from it keeps that. Fails closed."""
    from openexecutive.orchestrator import outside_content

    try:
        if _read_outside_this_turn(turn_outside):
            return True
        state = outside_content.current()
        return any(
            s is not None and (bool(s.outside_read) or bool(s.pending)) for s in (state, turn_outside)
        )
    except Exception:
        return True


def _save(name: str, description: str, code: str, ok: bool) -> dict[str, Any]:
    """Keep a job that worked as a Custom tool of kind python, for a later
    job (in chat, background work or a workflow step) to run by name."""
    from openexecutive.config import get_settings
    from openexecutive.workflows import saved_tools
    from openexecutive.workflows.step_script import _audit_save

    if not get_settings().saved_tools_enabled:
        return {"save_error": "Kept tools are turned off"}
    if not ok:
        return {"save_error": "not saved: the job failed"}
    try:
        kept = saved_tools.save(name, description, code, [], origin="chat", kind="python")
    except saved_tools.SavedToolError as exc:
        return {"save_error": str(exc)}
    except Exception:
        logger.warning("python job: couldn't save %r", name[:60], exc_info=True)
        return {"save_error": "not saved: storage error (the job itself ran)"}
    _audit_save(kept, "chat")
    saved: dict[str, Any] = {"name": kept.name, "version": kept.version, "enabled": kept.enabled}
    if not kept.enabled:
        saved["note"] = "the owner turned this tool off; it won't run until they turn it on"
    return {"saved": saved}


def _why(reply: dict[str, Any]) -> str:
    """What kind of failure a failed job had, for its company-wide audit row:
    the exception's type ("ModuleNotFoundError") or the runner's own reason,
    never the message, which can quote the data the job read. The whole
    last line goes to the server log only."""
    text = str(reply.get("error") or reply.get("files_error") or "")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    if last:
        logger.warning("python job failed: %s", last[:300])
    kind = re.match(r"([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt))\b", last)
    if kind:
        return kind.group(1)[:80]
    if "s limit" in last:
        return "ran past its time limit"
    if "files are too many" in last:
        return "result files too many or too large"
    return "failed in the runner" if last else "no reason given"


def _meter(details: dict[str, Any]) -> None:
    """One audit row per job, summed by GET /audit/usage (python_jobs). The
    turn's model tokens are already in its cache_event rows."""
    from openexecutive.audit import log_event

    try:
        log_event(
            "python_job",
            f"Python job worked in {details['duration_ms'] / 1000:.1f}s" if details["ok"] else
            f"Python job failed in {details['duration_ms'] / 1000:.1f}s: {details.get('error') or 'no reason given'}",
            actor="executive",
            details=details,
        )
    except Exception:
        logger.warning("python job: couldn't record its usage", exc_info=True)


# An image the chat shows inline from its link (``show``).
_IMAGE_NAME = re.compile(r"\.(png|jpe?g|gif|webp)$", re.I)


async def _keep(
    files: dict[str, bytes], paths: dict[str, Path] | None = None, *, from_mail: bool,
    owner: str | None = None, viewer: str | None = None,
) -> dict[str, Any]:
    """Store a job's result files and return their links for the reply. They
    are kept for the conversation too, so its later file tools find them by
    handle (``conversation_files``), when small enough for it. ``paths``
    are files already on disk (streamed from the runner): moved in, and
    read only for the conversation's copy, at most ``_MAX_OUTPUT_BYTES`` in
    all. ``from_mail``: whether the asking turn used mail files, read
    before the job ran (a long job's turn has ended by now)."""
    from openexecutive.orchestrator import conversation_files
    from openexecutive.orchestrator.schedule_tools import current_session

    job_id = uuid.uuid4().hex
    folder = jobs_dir() / job_id
    await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
    # Whose files these are: the person the job ran for, or the company's
    # for work that is nobody's (``job_owner``).
    await asyncio.to_thread((folder / OWNER_FILE).write_text, owner or "")
    if viewer and viewer != owner:
        await asyncio.to_thread((folder / VIEWER_FILE).write_text, viewer)
    sizes: dict[str, int] = {}
    for name, data in files.items():
        await asyncio.to_thread((folder / name).write_bytes, data)
        sizes[name] = len(data)
    small = dict(files)
    unread: list[str] = []
    for name, path in (paths or {}).items():
        await asyncio.to_thread(os.replace, path, folder / name)
        sizes[name] = (await asyncio.to_thread((folder / name).stat)).st_size
        # Read only what the conversation can keep, and never more in all
        # than an inline result may carry (the rest stays on disk, linked).
        held = min(conversation_files.MAX_CONVERSATION_BYTES, _MAX_OUTPUT_BYTES)
        if (sizes[name] <= conversation_files.MAX_FILE_BYTES
                and sum(map(len, small.values())) + sizes[name] <= held):
            small[name] = await asyncio.to_thread((folder / name).read_bytes)
        else:
            unread.append(name)
    session_id = getattr(current_session.get(), "session_id", None)
    # A file too big to read here still replaces an older one of its name.
    await asyncio.to_thread(conversation_files.drop, str(session_id) if session_id else None, unread)
    from openexecutive.workflows.turn_files import safe_name

    kept = set(await asyncio.to_thread(
        functools.partial(
            conversation_files.keep, str(session_id) if session_id else None, small,
            from_mail=from_mail,
        )
    ))
    def _entry(n: str, size: int) -> dict[str, Any]:
        link = f"/api/backend/python-jobs/{job_id}/{urllib.parse.quote(n)}"
        # The line to put in the answer, ready made: an image shows inline,
        # any other file is a link that opens it.
        show = f"![{n}]({link})" if _IMAGE_NAME.search(n) else f"[{n}]({link})"
        return {
            "name": n, "bytes": size, "link": link, "show": show,
            **({"handle": f"file:{safe_name(n)}"} if safe_name(n) in kept else {}),
        }

    return {
        "_folder": folder,
        "files": [_entry(n, sizes[n]) for n in sorted(sizes)],
        "note": (
            "Put each file's `show` line in the answer exactly as it is: an image "
            "appears in the chat and any other file opens from it. Never write a "
            "handle (file:...) in the answer: it opens nothing for the reader. A "
            "handle is only for your own tools: it attaches the file to a draft "
            "(ghostwrite_email files) or saves it to a Drive folder (save_file); "
            "do that yourself when they asked for it. A file with no handle is too "
            "big to attach: share its link instead."
        ),
    }


def _keep_in_work_folder(
    where: Any, tool_input: dict[str, Any], job_folder: Path | None, *, from_mail: bool, from_outside: bool,
    from_private: bool = False,
) -> dict[str, Any]:
    """Copy the result files the call named in ``keep_in_work_folder`` into
    the work folder (``work_folder.here``), or the company's for a name
    given as ``company/<name>``: what the reply says about it. The files
    keep whether the turn read mail or anything from outside the team, for
    the job that takes them later."""
    from openexecutive.workflows import work_folder

    asked = tool_input.get("keep_in_work_folder")
    if not isinstance(asked, list):
        return {"work_folder_error": "keep_in_work_folder must be a list of result file names"}
    if where.own is None:
        return {"work_folder_error": "there is no work folder on this turn, so nothing was kept there"}
    from openexecutive.orchestrator.schedule_tools import current_session

    made = {p.name: p for p in job_folder.iterdir()} if job_folder is not None and job_folder.is_dir() else {}
    # Made from someone's mail, or on a turn private to the principal: the
    # whole team sees the company folder, so it goes in their own instead.
    private = from_mail or from_private or getattr(current_session.get(), "private_to_principal", False) is True
    moved: list[str] = []
    by_owner: dict[str, dict[str, Path]] = {}
    for raw in asked:
        name = str(raw)
        owner = where.own
        if name.startswith(work_folder.COMPANY_PREFIX):
            name = name[len(work_folder.COMPANY_PREFIX):]
            if private:
                moved.append(name)
            else:
                owner = work_folder.COMPANY
        if name not in made:
            return {"work_folder_error": f"no result file named {name[:80]!r}; nothing was kept in the work folder"}
        by_owner.setdefault(owner, {})[name] = made[name]
    kept_all: list[str] = []
    for owner, chosen in by_owner.items():
        try:
            kept = work_folder.keep(
                owner, chosen, made_by=where.by, made_in=where.where, from_mail=from_mail,
                from_outside=from_outside, made_for=where.own,
            )
        except OSError:
            # The job's result and files still reach the person.
            logger.warning("python job: couldn't keep files in the work folder", exc_info=True)
            kept = "couldn't keep these files in the work folder just now; the job's result is above"
        if isinstance(kept, str):
            return {"work_folder_error": kept, "kept_in_work_folder": kept_all}
        kept_all += [f"{work_folder.COMPANY_PREFIX}{n}" if owner == work_folder.COMPANY else n for n in kept]
    note = f"Kept in the work folder: {', '.join(kept_all)}."
    if moved:
        note += (
            f" {', '.join(moved)} went in their own work folder, not the company's: it was made from "
            "their mail, their own work files or a private conversation, which only they see."
        )
    return {"kept_in_work_folder": kept_all, "work_folder_note": note}


def _viewer_key() -> str | None:
    """The work folder key of the person the turn's reply is for
    (``artifact_records.current_viewer``), or None."""
    from openexecutive.orchestrator.artifact_records import current_viewer
    from openexecutive.workflows import work_folder

    try:
        pid = current_viewer().person_id
    except Exception:
        logger.warning("python job: couldn't tell who the reply is for", exc_info=True)
        return None
    return work_folder.owner_key(pid) if isinstance(pid, int) else None


def job_viewer(job_id: str) -> str | None:
    """Who else a job's files show to (``VIEWER_FILE``), or None."""
    if not _JOB_ID.match(job_id):
        return None
    try:
        return (jobs_dir() / job_id / VIEWER_FILE).read_text().strip() or None
    except OSError:
        return None


def job_owner(job_id: str) -> str | None:
    """Whose a job's result files are (a ``work_folder`` owner key), or ""
    for a job that was nobody's on the team (mail from someone not on People)
    or None for one kept before owners were recorded: both the owner's, as
    every job's files were before."""
    if not _JOB_ID.match(job_id):
        return None
    try:
        return (jobs_dir() / job_id / OWNER_FILE).read_text().strip()
    except FileNotFoundError:
        return None
    except OSError:
        logger.warning("python job: couldn't read whose job %s is", job_id, exc_info=True)
        return None


def result_file(job_id: str, name: str) -> Path | None:
    """A kept result file, or None (bad id or name, or gone)."""
    if not _JOB_ID.match(job_id) or not _SAFE_NAME.match(name):
        return None
    root = jobs_dir().resolve()
    path = (root / job_id / name).resolve()
    return path if path.is_file() and path.is_relative_to(root) else None


@functools.cache
def offered_definition() -> dict[str, Any]:
    """TOOL_DEFINITION as this instance offers it: a remote runner with more
    libraries (PYTHON_JOB_EXTRA_LIBRARIES) or command-line tools
    (PYTHON_JOB_EXTRA_COMMANDS) names them, and one that opens sites
    (PYTHON_JOB_RUNNER_SITES) offers ``sites``, or the description's
    "only the libraries listed" would have the model refuse jobs the runner
    can do. Fixed per process, so the cached tool prefix stays stable."""
    from openexecutive.config import get_settings

    settings = get_settings()
    libraries = settings.python_job_extra_libraries
    commands = settings.python_job_extra_commands
    sites = sites_offered()
    if not (settings.python_job_runner_url and (libraries or commands or sites)):
        return TOOL_DEFINITION
    description = TOOL_DEFINITION["description"]
    if libraries:
        description += f" Also installed here: {libraries}."
    if commands:
        description += f" Command-line tools here too (run them with subprocess, files in /in and /out): {commands}."
    if not sites:
        return {**TOOL_DEFINITION, "description": description}
    description += (
        " When the job needs the internet (an API, web pages to read or capture, files to download), "
        "list in sites every host it reaches, like api.example.com: only those open, "
        "for this job only, and nothing else does. Reaching a site goes through their Approvals like "
        "any step that reaches outside. Never put keys or passwords in the code."
    )
    schema = TOOL_DEFINITION["input_schema"]
    return {
        **TOOL_DEFINITION,
        "description": description,
        "input_schema": {
            **schema,
            "properties": {
                **schema["properties"],
                "sites": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": MAX_SITES,
                    "description": "Hosts the job reaches, each by its full name (api.example.com); none by default.",
                },
            },
        },
    }


PYTHON_JOB_TOOLS: list[dict[str, Any]] = [TOOL_DEFINITION]
PYTHON_JOB_TOOL_HANDLERS = {TOOL_NAME: handle_run_python_job}
