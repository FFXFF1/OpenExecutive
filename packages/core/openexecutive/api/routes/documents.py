from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile

from openexecutive.api.models import (
    CompanyDocContent,
    DocumentUploadResponse,
    SyncedDocContent,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# Every type ``knowledge.loader.extract_text_from_file`` reads (legacy binary
# .xls is left out: openpyxl reads only .xlsx/.xlsm).
ALLOWED_EXTENSIONS = {".pdf", ".docx", ".doc", ".xlsx", ".xlsm", ".csv", ".md", ".txt"}
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
# The upload is copied to its staging file this many bytes at a time, so the
# process never holds a whole (up to 50 MB) document in memory.
_COPY_CHUNK_BYTES = 1024 * 1024
_ALERT_EXCERPT_BYTES = 8000


async def _stage_upload(file: UploadFile, suffix: str) -> Path:
    """Copy the upload to a temp file in pieces and return its path.

    Raises 413 as soon as it passes ``MAX_UPLOAD_BYTES``, removing the
    partial copy."""
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            size = 0
            while chunk := await file.read(_COPY_CHUNK_BYTES):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="File too large (max 50MB)")
                tmp.write(chunk)
        except BaseException:
            tmp.close()
            tmp_path.unlink(missing_ok=True)
            raise
    return tmp_path


def unreadable_document_error(name: str, exc: Exception) -> HTTPException:
    """422 for a document its parser could not read, in words a person can
    act on; 503 when every parser was busy and the file was never tried.
    Only the exception's type is logged: its message can quote the file."""
    from openexecutive.knowledge.isolated import IsolatedError, ParserBusy, WorkerStopped

    kind = exc.kind if isinstance(exc, IsolatedError) else type(exc).__name__
    logger.warning("documents: could not read %r (%s)", name, kind)
    if isinstance(exc, ParserBusy):
        return HTTPException(
            status_code=503,
            detail="Documents are being read right now. Try again in a minute.",
            headers={"Retry-After": "30"},
        )
    if isinstance(exc, WorkerStopped):
        reason = "it is too large or took too long to read"
    elif kind == "LegacyWordDocument":
        reason = "it is an old Word .doc file. Save it as .docx and upload it again"
    else:
        reason = "the file may be damaged, or not the type its name says"
    return HTTPException(status_code=422, detail=f"Could not read {name}: {reason}.")


async def _through(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
    """``asyncio.to_thread``, run to its end even when the request is
    cancelled. A worker thread can't be stopped, so a step of a change must
    not be taken as never having happened while its thread still runs: this
    waits for it, and raises only what the step itself raised. A step that
    finished is kept, and the rest of the change goes on."""
    return await _to_the_end(asyncio.to_thread(fn, *args, **kwargs))


async def _to_the_end(aw: Any) -> Any:
    """Await ``aw`` to its end, however often the request is cancelled
    meanwhile, and raise only what it raised itself."""
    task = asyncio.ensure_future(aw)
    while True:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                return task.result()  # its own result or exception
            # Cancelled while it still runs: wait for it.


async def _roll_back(
    store: Any,
    docs_dir: Path,
    filename: str,
    kept: dict[str, Any] | None,
    *,
    index: bool = True,
    as_was: dict[str, Any] | None = None,
) -> None:
    """Undo a change that didn't go through: the index put back as it was
    (when ``index``; ``as_was`` names the document still there when no copy
    of it was kept), then the set-aside copy taken back. Run to its end even
    when the request is cancelled again while it runs, so a half-undone
    change is never left behind. Best effort: failures are logged."""
    from openexecutive.knowledge import doc_record

    async def run() -> None:
        if index:
            await _index_as_was(store, docs_dir, filename, kept or as_was)
        if kept:
            try:
                await asyncio.to_thread(doc_record.undo_keep, docs_dir, kept)
            except Exception:
                logger.exception("documents: couldn't take back the set-aside copy of %r", filename)

    await _to_the_end(run())


async def _index_as_was(
    store: Any, docs_dir: Path, filename: str, replaced: dict[str, Any] | None
) -> None:
    """The new version's chunks went in but its file couldn't be placed: put
    the index back to the document still there (or to none). Best effort."""
    from openexecutive.knowledge.loader import UPLOAD_DOMAINS, ingest_file
    from openexecutive.knowledge.store import ChromaDBStore

    try:
        if replaced and (docs_dir / filename).is_file():
            # Replaces this name's chunks whole; with busy_raises, a document
            # with no text is left with none, and busy parsers raise (logged)
            # rather than leave it unindexed.
            domain = replaced.get("domain")
            await ingest_file(
                path=docs_dir / filename,
                store=store,
                domain=str(domain) if domain in UPLOAD_DOMAINS else "general",
                collection=ChromaDBStore.COMPANY_COLLECTION,
                source_name=filename,
                busy_raises=True,
            )
        else:
            await asyncio.to_thread(
                store.delete_documents,
                collection=ChromaDBStore.COMPANY_COLLECTION,
                where={"filename": filename},
            )
    except Exception:
        logger.exception("documents: couldn't put the index of %r back", filename)


def _place(src: Path, dest: Path) -> None:
    """Put ``src`` at ``dest`` in one step: copied beside it under a dotfile
    name (which the listing skips), then renamed over it. A copy that fails
    leaves ``dest`` exactly as it was, never emptied or half-written."""
    import secrets

    tmp = dest.with_name(f".placing-{secrets.token_hex(6)}{dest.suffix}")
    try:
        shutil.copyfile(src, tmp)
        tmp.replace(dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _read_head(path: Path, size: int) -> bytes:
    with path.open("rb") as f:
        return f.read(size)


@router.post("/documents", response_model=DocumentUploadResponse)
async def upload_document(
    file: UploadFile,
    # `Form(...)` (not a bare default) so FastAPI reads `domain` from the
    # multipart body the UI sends. A bare `domain: str = "general"` is parsed
    # as a query param, so the form field is dropped and every upload lands
    # under "general" — invisible to domain-filtered specialist retrieval.
    domain: str = Form("general"),
    request: Request = None,  # type: ignore[assignment]
) -> DocumentUploadResponse:
    if not file.filename:
        raise HTTPException(status_code=400, detail="No filename provided")

    # Strip directory components to prevent path traversal (e.g. "../../etc/passwd.md")
    safe_filename = Path(file.filename).name
    if not safe_filename or safe_filename.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid filename")

    ext = Path(safe_filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type: {ext}. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )

    # Reject an unknown domain rather than indexing under it. Specialist
    # retrieval filters on these exact values, so a typo ("finanace") would
    # return 200 and then make the document permanently unretrievable — a
    # silent, delayed failure with no way to notice it from the API.
    from openexecutive.knowledge.loader import UPLOAD_DOMAINS

    if domain not in UPLOAD_DOMAINS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown domain: {domain}. Allowed: {', '.join(sorted(UPLOAD_DOMAINS))}",
        )

    tmp_path = await _stage_upload(file, ext)
    from openexecutive.knowledge import doc_record

    replaced = None
    name_lock = doc_record.lock_for(safe_filename)
    locked = False

    try:
        # Inside the try, so a client gone while waiting still has its
        # staged file removed.
        who = await _who(request)
        await name_lock.acquire()
        locked = True
        from openexecutive.config import get_settings
        from openexecutive.knowledge.isolated import IsolatedError
        from openexecutive.knowledge.loader import ingest_file
        from openexecutive.knowledge.store import ChromaDBStore

        settings = get_settings()
        store = (
            request.app.state.store
            if request and hasattr(request.app.state, "store")
            else ChromaDBStore(persist_directory=settings.vector_store_path)
        )

        company_docs_dir = settings.company_profile_path.parent / "docs"
        # A document of this name is about to be replaced: keep the one
        # there now as an earlier copy first, so it can be put back.
        try:
            replaced = await _through(
                _keep_earlier, store, company_docs_dir, safe_filename, "replaced", who
            )
        except OSError as exc:
            logger.exception("documents: couldn't keep the earlier copy of %r", safe_filename)
            raise HTTPException(
                status_code=500,
                detail=f"Couldn't keep a copy of the {safe_filename} already there, so nothing was changed.",
            ) from exc

        # `source_name` — NOT tmp_path.name. The temp file is only a staging
        # buffer so the PDF/DOCX extractors have a real path to open; the
        # document's identity is the name the user uploaded it under. Deriving
        # identity from the random temp name instead gives every re-upload
        # fresh chunk ids (so the id-keyed upsert never collides and the
        # collection grows without bound) and stores a `filename` that the
        # DELETE endpoint below can never match.
        try:
            chunks_indexed = await ingest_file(
                path=tmp_path,
                store=store,
                domain=domain,
                collection=ChromaDBStore.COMPANY_COLLECTION,
                source_name=safe_filename,
                busy_raises=True,
            )
        except IsolatedError as exc:
            # A Word/Excel parse that failed, died or ran out of time, or any
            # file every parser was too busy to try (a PDF otherwise never
            # raises: it comes back empty, with a note). The document already
            # there is untouched, so it keeps its record.
            await _roll_back(store, company_docs_dir, safe_filename, replaced, index=False)
            raise unreadable_document_error(safe_filename, exc) from exc
        except BaseException:  # cancelled too: the change never happened
            # It may have written before failing: put the index back too.
            await _roll_back(store, company_docs_dir, safe_filename, replaced)
            raise

        company_docs_dir.mkdir(parents=True, exist_ok=True)
        dest = company_docs_dir / safe_filename
        try:
            await _through(_place, tmp_path, dest)
        except BaseException:  # cancelled too: the change never happened
            await _roll_back(store, company_docs_dir, safe_filename, replaced)
            raise
        # Logged first, and the bookkeeping run to its end: a request
        # cancelled now still leaves who did it.
        _log_change(
            "replaced" if replaced else "added",
            safe_filename,
            who,
            set_aside_id=replaced["id"] if replaced else None,
        )
        try:
            await _through(
                doc_record.record_added, company_docs_dir, safe_filename, who, domain=domain
            )
        except Exception:
            logger.exception("documents: couldn't note who added %r", safe_filename)

        # Fire the proactive-alerts pipeline. Body is a best-effort excerpt
        # for triage context; PDFs/docx won't decode cleanly and that's fine —
        # the triage prompt still sees source, title, and domain.
        try:
            from openexecutive.alerts.models import AlertEvent
            from openexecutive.alerts.pipeline import schedule_evaluation

            excerpt = ""
            if ext in {".md", ".txt", ".csv"}:
                head = await asyncio.to_thread(_read_head, tmp_path, _ALERT_EXCERPT_BYTES)
                excerpt = head.decode("utf-8", errors="replace")
            else:
                excerpt = f"Newly ingested {ext} document: {safe_filename} (domain: {domain})"

            schedule_evaluation(
                AlertEvent(
                    source="document",
                    external_id=safe_filename,
                    title=safe_filename,
                    body=excerpt,
                )
            )
        except Exception:
            # Never let an alert failure 500 the upload.
            import logging

            logging.getLogger(__name__).exception(
                "Failed to schedule alert evaluation for document upload"
            )

    finally:
        if locked:
            name_lock.release()
        tmp_path.unlink(missing_ok=True)

    await asyncio.to_thread(doc_record.prune_quietly, company_docs_dir)
    return DocumentUploadResponse(
        filename=safe_filename,
        chunks_indexed=chunks_indexed,
        domain=domain,
        status="indexed",
    )


def _store(request: Request | None) -> Any:
    from openexecutive.config import get_settings
    from openexecutive.knowledge.store import ChromaDBStore

    if request is not None and hasattr(request.app.state, "store"):
        return request.app.state.store
    return ChromaDBStore(persist_directory=get_settings().vector_store_path)


def _upload_domains(store: Any, filename: str | None = None) -> dict[str, str]:
    """filename → domain for uploaded documents, from their chunks' metadata.
    With ``filename``, only that document's chunks are read.

    The domain is only a label on the list; a store that cannot be read
    leaves the list untagged rather than failing it.
    """
    from openexecutive.knowledge.store import ChromaDBStore

    domains: dict[str, str] = {}
    try:
        rows = store.iter_chunk_metadata(
            ChromaDBStore.COMPANY_COLLECTION,
            where={"filename": filename} if filename else None,
        )
    except Exception:
        logger.exception("documents: could not read upload domains")
        return domains
    for _cid, md in rows:
        filename, domain = md.get("filename"), md.get("domain")
        if isinstance(filename, str) and isinstance(domain, str):
            domains.setdefault(filename, domain)
    return domains


@router.get("/documents")
async def list_documents(request: Request = None) -> dict:  # type: ignore[assignment]
    from openexecutive.config import get_settings
    from openexecutive.knowledge.loader import list_company_docs

    settings = get_settings()
    docs_dir = settings.company_profile_path.parent / "docs"
    docs = list_company_docs(docs_dir)
    domains = await asyncio.to_thread(_upload_domains, _store(request)) if docs else {}
    from openexecutive.knowledge.doc_record import added_by

    try:
        added = await asyncio.to_thread(added_by, docs_dir) if docs else {}
    except OSError:
        # Who added what is a label on the list: a passing read error leaves
        # it off rather than failing the list.
        logger.warning("documents: couldn't read who added each document", exc_info=True)
        added = {}
    return {
        "documents": [
            {
                **doc,
                "source": "upload",
                "domain": domains.get(doc["filename"]),
                "added_by": (added.get(doc["filename"]) or {}).get("name"),
            }
            for doc in docs
        ]
    }


# ---------------------------------------------------------------------------
# Earlier copies: a document replaced by a new upload of the same name, or
# removed, is kept (``knowledge.doc_record``) so anyone can read it and put it
# back. Declared before ``/documents/{filename}`` so "earlier" is never read
# as an uploaded file's name.
# ---------------------------------------------------------------------------


def _docs_dir() -> Path:
    from openexecutive.config import get_settings

    return get_settings().company_profile_path.parent / "docs"


async def _who(request: Request | None) -> Any:
    """Who is making this change, from the signed-in caller. The People
    reads run off the event loop."""
    from openexecutive.knowledge.doc_record import Who, who_for_person

    if request is None:
        return Who()
    from openexecutive.api.routes.chat import _resolve_caller_person_id

    def look_up() -> Any:
        return who_for_person(_resolve_caller_person_id(request))

    return await asyncio.to_thread(look_up)


def _log_change(
    how: str,
    filename: str,
    who: Any,
    *,
    earlier_id: str | None = None,
    set_aside_id: str | None = None,
) -> None:
    """An Activity row for a change to the company documents."""
    try:
        from openexecutive.audit import log_event

        by = who.name or "Someone"
        verbs = {
            "added": "added",
            "replaced": "uploaded a new version of",
            "removed": "removed",
            "put_back": "put back an earlier copy of",
            "discarded": "deleted an earlier copy of",
        }
        log_event(
            "company_document_changed",
            f"{by} {verbs.get(how, how)} {filename}",
            actor="user",
            details={
                "how": how,
                "filename": filename,
                "person_id": who.person_id,
                "earlier_id": earlier_id,
                "set_aside_id": set_aside_id,
            },
        )
    except Exception:
        logger.warning("documents: couldn't log the change to %r", filename, exc_info=True)


def _keep_earlier(
    store: Any, docs_dir: Path, filename: str, how: Any, who: Any
) -> dict[str, Any] | None:
    """``doc_record.keep_earlier``, with the domain the document is indexed
    under now (from its chunks, as ``GET /documents`` reads it), so a
    document added before the record was kept is put back where it was."""
    from openexecutive.knowledge.doc_record import keep_earlier

    domain = (
        _upload_domains(store, filename).get(filename) if (docs_dir / filename).is_file() else None
    )
    return keep_earlier(docs_dir, filename, how, who, domain=domain)


def _entry_out(e: dict[str, Any]) -> dict[str, Any]:
    _by = e.get("by")
    by: dict[str, Any] = _by if isinstance(_by, dict) else {}
    _first = e.get("added_by")
    first: dict[str, Any] = _first if isinstance(_first, dict) else {}
    return {
        "id": e["id"],
        "filename": e["filename"],
        "how": e.get("how"),
        "by": by.get("name"),
        "at": e.get("at"),
        "added_by": first.get("name"),
        "added_at": e.get("added_at"),
        "size_bytes": e.get("size_bytes"),
    }


@router.get("/documents/earlier")
async def list_earlier_documents() -> dict:
    """Earlier copies of replaced or removed documents, newest first."""
    from openexecutive.knowledge.doc_record import earlier_copies

    rows = await asyncio.to_thread(earlier_copies, _docs_dir())
    return {"earlier": [_entry_out(e) for e in rows]}


def _earlier_or_404(entry_id: str) -> tuple[dict[str, Any], Path]:
    from openexecutive.knowledge.doc_record import earlier_path, find_earlier

    docs_dir = _docs_dir()
    entry = find_earlier(docs_dir, entry_id)
    path = earlier_path(docs_dir, entry) if entry else None
    if entry is None or path is None:
        raise HTTPException(status_code=404, detail="Earlier copy not found")
    return entry, path


@router.get("/documents/earlier/{entry_id}", response_model=CompanyDocContent)
async def get_earlier_document(entry_id: str) -> CompanyDocContent:
    """An earlier copy's text, as the document page shows a document's."""
    from openexecutive.knowledge.isolated import IsolatedError
    from openexecutive.knowledge.loader import extract_text_from_file_async

    entry, path = await asyncio.to_thread(_earlier_or_404, entry_id)
    filename = str(entry["filename"])
    # Read through a copy named like the document: the readers pick the
    # parser by the file's own suffix.
    with tempfile.TemporaryDirectory() as tmp:
        named = Path(tmp) / filename
        try:
            await asyncio.to_thread(shutil.copyfile, path, named)
        except FileNotFoundError as exc:  # pruned since it was looked up
            raise HTTPException(status_code=404, detail="Earlier copy not found") from exc
        try:
            content = await extract_text_from_file_async(named, busy_raises=True)
        except IsolatedError as exc:
            raise unreadable_document_error(filename, exc) from exc
    if not content.strip():
        content = "_No text could be read from this document._"
    return CompanyDocContent(filename=filename, content=content)


@router.post("/documents/earlier/{entry_id}/put-back", response_model=DocumentUploadResponse)
async def put_back_earlier_document(
    entry_id: str,
    request: Request = None,  # type: ignore[assignment]
) -> DocumentUploadResponse:
    """Put an earlier copy back under its name. A document of that name
    there now is kept as an earlier copy in turn, so nothing is lost."""
    from openexecutive.knowledge import doc_record
    from openexecutive.knowledge.isolated import IsolatedError
    from openexecutive.knowledge.loader import UPLOAD_DOMAINS, ingest_file
    from openexecutive.knowledge.store import ChromaDBStore

    entry, _path = await asyncio.to_thread(_earlier_or_404, entry_id)
    filename = str(entry["filename"])
    docs_dir = _docs_dir()
    who = await _who(request)
    async with doc_record.lock_for(filename):
        # Read again under the lock: another change may have used it up.
        entry, path = await asyncio.to_thread(_earlier_or_404, entry_id)
        domain = entry.get("domain") if entry.get("domain") in UPLOAD_DOMAINS else "general"
        with tempfile.TemporaryDirectory() as tmp:
            # Staged before anything changes, so the copy being put back is
            # in hand whatever happens to the earlier copies after this.
            staged = Path(tmp) / filename
            try:
                await asyncio.to_thread(shutil.copyfile, path, staged)
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail="Earlier copy not found") from exc
            try:
                replaced = await _through(
                    _keep_earlier, _store(request), docs_dir, filename, "replaced", who
                )
            except OSError as exc:
                logger.exception("documents: couldn't keep the earlier copy of %r", filename)
                raise HTTPException(
                    status_code=500,
                    detail=f"Couldn't keep a copy of the {filename} there now, so nothing was changed.",
                ) from exc
            try:
                chunks_indexed = await ingest_file(
                    path=staged,
                    store=_store(request),
                    domain=str(domain),
                    collection=ChromaDBStore.COMPANY_COLLECTION,
                    source_name=filename,
                    busy_raises=True,
                )
            except IsolatedError as exc:
                await _roll_back(_store(request), docs_dir, filename, replaced, index=False)
                raise unreadable_document_error(filename, exc) from exc
            except BaseException:  # cancelled too: the change never happened
                # It may have written before failing: put the index back too.
                await _roll_back(_store(request), docs_dir, filename, replaced)
                raise
            try:
                docs_dir.mkdir(parents=True, exist_ok=True)
                await _through(_place, staged, docs_dir / filename)
            except BaseException:  # cancelled too: the change never happened
                await _roll_back(_store(request), docs_dir, filename, replaced)
                raise

        # Bookkeeping only: the put-back has gone through either way.
        # Logged first, and the bookkeeping run to its end: a request
        # cancelled now still leaves who did it.
        _log_change(
            "put_back",
            filename,
            who,
            earlier_id=entry_id,
            set_aside_id=replaced["id"] if replaced else None,
        )
        # Each step on its own: one failing doesn't skip the other.
        try:
            await _through(doc_record.forget_earlier, docs_dir, entry_id)
        except Exception:
            logger.exception("documents: couldn't drop the put-back copy of %r", filename)
        try:
            await _through(doc_record.record_put_back, docs_dir, entry, who)
        except Exception:
            logger.exception("documents: couldn't record putting back %r", filename)
        # A company's own guide that was removed is followed again once back.
        from openexecutive.knowledge.retired_playbooks import remember_document

        try:
            await asyncio.to_thread(remember_document, docs_dir, entry_id)
        except Exception:
            logger.exception("documents: couldn't follow %r as a guide again", filename)
    await asyncio.to_thread(doc_record.prune_quietly, docs_dir)
    return DocumentUploadResponse(
        filename=filename, chunks_indexed=chunks_indexed, domain=str(domain), status="indexed"
    )


@router.delete("/documents/earlier/{entry_id}")
async def delete_earlier_document(
    entry_id: str,
    request: Request = None,  # type: ignore[assignment]
) -> dict:
    """Delete an earlier copy for good, like deleting a document."""
    from openexecutive.knowledge import doc_record

    entry, _path = await asyncio.to_thread(_earlier_or_404, entry_id)
    filename = str(entry["filename"])
    who = await _who(request)
    async with doc_record.lock_for(filename):
        # Read again under the lock: a put-back may have used it up.
        await asyncio.to_thread(_earlier_or_404, entry_id)
        await _through(doc_record.forget_earlier, _docs_dir(), entry_id)
        _log_change("discarded", filename, who, earlier_id=entry_id)
    return {"deleted": entry_id}


# ---------------------------------------------------------------------------
# Connected sources (Google Drive, OneDrive, Notion): read-only lists, a viewer, and a
# "Sync now" that runs one tick of the same sync the scheduler runs. Files
# from these sources are managed where they live — removing one from the
# shared folder / Notion integration is what drops it from the knowledge base.
#
# Declared before ``/documents/{filename}`` so "sources", "drive",
# "onedrive" and "notion" are never read as an uploaded file's name.
# ---------------------------------------------------------------------------

SourceId = Literal["drive", "onedrive", "notion"]
_SOURCE_LABELS: dict[str, str] = {"drive": "Google Drive", "onedrive": "OneDrive", "notion": "Notion"}
# A manual sync this soon after the last tick is refused: the sync is
# incremental, so a second run finds nothing new and only spends API quota.
SYNC_COOLDOWN_S = 60
# The running manual sync per source. It doubles as the strong reference the
# event loop doesn't keep, and it marks a sync as started before its task has
# taken the module's run lock, so two "Sync now" requests can't both start one.
_SYNC_TASKS: dict[str, asyncio.Task[Any]] = {}


def _source_module(source: str) -> Any:
    if source == "drive":
        from openexecutive.knowledge import drive_sync

        return drive_sync
    if source == "onedrive":
        from openexecutive.knowledge import onedrive_sync

        return onedrive_sync
    if source == "notion":
        from openexecutive.knowledge import notion_sync

        return notion_sync
    raise HTTPException(status_code=404, detail="Unknown source")


def _source_enabled(source: str) -> bool:
    from openexecutive.config import get_settings

    settings = get_settings()
    if source == "drive":
        return bool(settings.drive_sync_enabled)
    if source == "onedrive":
        return bool(settings.onedrive_sync_enabled)
    return bool(settings.notion_sync_enabled and settings.notion_api_key)


def _source_interval(source: str) -> int:
    from openexecutive.config import get_settings

    settings = get_settings()
    if source == "drive":
        return int(settings.drive_sync_interval_minutes)
    if source == "onedrive":
        return int(settings.onedrive_sync_interval_minutes)
    return int(settings.notion_sync_interval_minutes)


def _list_source(source: str) -> dict[str, Any]:
    module = _source_module(source)
    listing: dict[str, Any] = (
        module.list_synced_pages() if source == "notion" else module.list_synced_files()
    )
    return listing


def _source_status(source: str) -> dict[str, Any]:
    listing = _list_source(source)
    return {
        "id": source,
        "label": _SOURCE_LABELS[source],
        "enabled": _source_enabled(source),
        "syncing": bool(_source_module(source).is_syncing()),
        "last_run": listing["last_run"],
        "last_error": listing["last_error"],
        "interval_minutes": _source_interval(source),
        "file_count": sum(1 for f in listing["files"] if f["indexed"]),
    }


@router.get("/documents/sources")
async def list_sources() -> dict:
    return {
        "sources": [
            await asyncio.to_thread(_source_status, source) for source in _SOURCE_LABELS
        ]
    }


@router.post("/documents/sources/{source}/sync", status_code=202)
async def sync_source(source: SourceId) -> dict:
    module = _source_module(source)
    if not _source_enabled(source):
        raise HTTPException(status_code=409, detail=f"{_SOURCE_LABELS[source]} is not connected")
    if module.is_syncing() or source in _SYNC_TASKS:
        raise HTTPException(status_code=409, detail="A sync is already running")
    # The cooldown runs from the latest of the last successful tick's start
    # and the end of the last tick in this process (failed ones included).
    last_run = (await asyncio.to_thread(_list_source, source))["last_run"]
    marks: list[datetime] = []
    if last_run:
        try:
            parsed = datetime.fromisoformat(last_run)
            marks.append(parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC))
        except (TypeError, ValueError):
            pass
    if (finished := module.last_finished_at()) is not None:
        marks.append(finished)
    if marks:
        elapsed = (datetime.now(UTC) - max(marks)).total_seconds()
        if 0 <= elapsed < SYNC_COOLDOWN_S:
            raise HTTPException(
                status_code=429,
                detail="Synced less than a minute ago. Try again shortly.",
                headers={"Retry-After": str(int(SYNC_COOLDOWN_S - elapsed) + 1)},
            )
    # Check again after the await above: another request may have started a
    # sync meanwhile. Nothing awaits between this check and registering the
    # task, so the two can't interleave.
    if module.is_syncing() or source in _SYNC_TASKS:
        raise HTTPException(status_code=409, detail="A sync is already running")
    runners = {
        "drive": "run_drive_sync",
        "onedrive": "run_onedrive_sync",
        "notion": "run_notion_sync",
    }
    runner = getattr(module, runners[source])
    task = asyncio.create_task(_run_manual_sync(source, runner))
    _SYNC_TASKS[source] = task
    task.add_done_callback(lambda _t: _SYNC_TASKS.pop(source, None))
    return {"source": source, "status": "started"}


async def _run_manual_sync(source: str, runner: Any) -> None:
    try:
        stats = await runner()
        logger.info("documents: manual %s sync %s", source, stats)
    except Exception:
        # The sync module has already recorded a user-facing last_error.
        logger.exception("documents: manual %s sync failed", source)


@router.get("/documents/drive")
async def list_drive_documents() -> dict:
    listing = await asyncio.to_thread(_list_source, "drive")
    return {"enabled": _source_enabled("drive"), **listing}


@router.get("/documents/drive/{file_id}", response_model=SyncedDocContent)
async def get_drive_document(file_id: str) -> SyncedDocContent:
    from openexecutive.knowledge.drive_sync import read_synced_file

    doc = await asyncio.to_thread(read_synced_file, file_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return SyncedDocContent(**doc)


@router.get("/documents/onedrive")
async def list_onedrive_documents() -> dict:
    listing = await asyncio.to_thread(_list_source, "onedrive")
    return {"enabled": _source_enabled("onedrive"), **listing}


@router.get("/documents/onedrive/{file_key}", response_model=SyncedDocContent)
async def get_onedrive_document(file_key: str) -> SyncedDocContent:
    from openexecutive.knowledge.onedrive_sync import read_synced_file

    doc = await asyncio.to_thread(read_synced_file, file_key)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return SyncedDocContent(**doc)


@router.get("/documents/notion")
async def list_notion_documents() -> dict:
    listing = await asyncio.to_thread(_list_source, "notion")
    return {"enabled": _source_enabled("notion"), **listing}


@router.get("/documents/notion/{page_id}", response_model=SyncedDocContent)
async def get_notion_document(page_id: str) -> SyncedDocContent:
    from openexecutive.knowledge.notion_sync import read_synced_page

    doc = await asyncio.to_thread(read_synced_page, page_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return SyncedDocContent(**doc)


@router.get("/documents/{filename}", response_model=CompanyDocContent)
async def get_document(
    filename: str,
    request: Request = None,  # type: ignore[assignment]
) -> CompanyDocContent:
    # Same sanitization as delete: reject anything that isn't a bare filename
    # so a crafted path can't escape the docs directory.
    safe = Path(filename).name
    if not safe or safe.startswith(".") or safe != filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    from openexecutive.config import get_settings
    from openexecutive.knowledge.isolated import IsolatedError
    from openexecutive.knowledge.loader import extract_text_from_file_async

    settings = get_settings()
    docs_dir = settings.company_profile_path.parent / "docs"
    path = docs_dir / safe
    if not path.exists():
        raise HTTPException(status_code=404, detail="Document not found")

    # Show the extracted text — exactly what gets chunked into the vector store
    # and retrieved by the Executive. Works uniformly across PDF/DOCX/MD/TXT; a
    # scanned PDF shows its converted text (knowledge/pdf_reader.py).
    try:
        content = await extract_text_from_file_async(path, busy_raises=True)
    except IsolatedError as exc:
        raise unreadable_document_error(safe, exc) from exc
    if not content.strip():
        content = "_No text could be read from this document._"
    return CompanyDocContent(filename=safe, content=content)


@router.delete("/documents/{filename}")
async def delete_document(
    filename: str,
    request: Request = None,  # type: ignore[assignment]
) -> dict:
    safe = Path(filename).name
    if not safe or safe.startswith(".") or safe != filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    from openexecutive.config import get_settings
    from openexecutive.knowledge.store import ChromaDBStore

    settings = get_settings()
    docs_dir = settings.company_profile_path.parent / "docs"
    path = docs_dir / safe
    if not path.exists():
        raise HTTPException(status_code=404, detail="Document not found")

    # Kept as an earlier copy first, so it can be put back.
    from openexecutive.knowledge import doc_record

    who = await _who(request)
    async with doc_record.lock_for(safe):
        if not path.exists():
            raise HTTPException(status_code=404, detail="Document not found")
        store = (
            request.app.state.store
            if request and hasattr(request.app.state, "store")
            else ChromaDBStore(persist_directory=settings.vector_store_path)
        )
        try:
            kept = await _through(_keep_earlier, store, docs_dir, safe, "removed", who)
        except OSError:
            # A copy that can't be kept (a full disk) never stops a removal:
            # it goes ahead without one, and Activity still says who did it.
            logger.warning(
                "documents: couldn't keep a copy of %r; removing it without one", safe, exc_info=True
            )
            kept = None
        # What the document is indexed as, should it have to be indexed again.
        as_was = (
            None
            if kept
            else {"domain": (await asyncio.to_thread(_upload_domains, store, safe)).get(safe)}
        )

        # The chunks first, so a removed document never stays in retrieval.
        try:
            await _through(
                store.delete_documents,
                collection=ChromaDBStore.COMPANY_COLLECTION,
                where={"filename": safe},
            )
        except BaseException:  # cancelled too: the change never happened
            await _roll_back(store, docs_dir, safe, kept, index=False)
            raise
        try:
            path.unlink()
        except BaseException:  # cancelled too: the change never happened
            # Still there: index it again and take the set-aside back.
            await _roll_back(store, docs_dir, safe, kept, as_was=as_was)
            raise
        if not kept:
            # No earlier copy to carry who added it: drop it with the file.
            try:
                await _through(doc_record.forget_added, docs_dir, safe)
            except Exception:
                logger.exception("documents: couldn't drop who added %r", safe)
        # A workflow that followed it (a company's own version of a guide)
        # goes back to the shipped guide, even if a new file takes the name.
        from openexecutive.knowledge.retired_playbooks import forget_document

        try:
            await asyncio.to_thread(
                forget_document, docs_dir, safe, kept["id"] if kept else None
            )
        except Exception:
            logger.exception("documents: couldn't stop following %r as a guide", safe)
        _log_change("removed", safe, who, set_aside_id=kept["id"] if kept else None)
    await asyncio.to_thread(doc_record.prune_quietly, docs_dir)
    return {"deleted": safe, "earlier_id": kept["id"] if kept else None}
