"""The work folder (``workflows/work_folder.py``) on the Documents page.

  GET    /work-folder                  — your files and the company's
  GET    /work-folder/{scope}/{name}   — download one (scope: yours, company)
  DELETE /work-folder/{scope}/{name}   — remove one
  POST   /work-folder/{scope}          — add files (multipart)

"yours" is the caller's own folder, shown to them alone; "company" is the
company's, shown to everyone on the team. Someone not on the team has no
folder: they see two empty lists, and every file is not found. Downloads
are served the way job results are: never rendered in the app's origin.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from openexecutive.workflows import work_folder

logger = logging.getLogger(__name__)

router = APIRouter()

_MAX_UPLOAD_BYTES = 25 * 2**20
_MAX_UPLOAD_FILES = 10


def _plain(name: str) -> str:
    """``name`` as a work folder name: starting with a letter or digit, and
    short enough with its extension kept."""
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    stem = re.sub(r"^[^A-Za-z0-9]+", "", stem) or "file"
    ext = ext[:12]
    return f"{stem[: 110 - len(ext)]}{dot}{ext}"


def _plain_names(files: dict[str, bytes]) -> dict[str, bytes]:
    """``files`` under work folder names (``_plain``), two that shorten to
    the same name kept apart as "name (2)"."""
    out: dict[str, bytes] = {}
    for raw, data in files.items():
        name = _plain(raw)
        stem, dot, ext = name.rpartition(".")
        if not dot:
            stem, ext = name, ""
        n = 2
        while name in out:
            name = f"{stem[:100]} ({n}){dot}{ext}"
            n += 1
        out[name] = data
    return out


def _owner(request: Request, scope: str) -> str | None:
    """The folder ``scope`` names for the caller, or None (no such folder)."""
    mine = work_folder.caller_owner(request)
    if mine is None:
        return None
    if scope == "yours":
        return mine
    if scope == "company":
        return work_folder.COMPANY
    return None


def _rows(owner: str | None, viewer: str | None = None) -> list[dict[str, Any]]:
    return [work_folder.as_json(e, viewer) for e in work_folder.list_files(owner)] if owner else []


@router.get("/work-folder")
async def list_work_folder(request: Request) -> dict[str, Any]:
    yours = await asyncio.to_thread(_owner, request, "yours")
    company = await asyncio.to_thread(_owner, request, "company")
    return {
        "yours": await asyncio.to_thread(_rows, yours),
        "company": await asyncio.to_thread(_rows, company, yours),
    }


@router.get("/work-folder/{scope}/{name}")
async def download_work_file(scope: str, name: str, request: Request) -> FileResponse:
    owner = await asyncio.to_thread(_owner, request, scope)
    path = work_folder.path_of(owner, name) if owner else None
    if path is None:
        raise HTTPException(status_code=404, detail="No such file.")
    return FileResponse(
        path,
        filename=path.name,
        media_type="application/octet-stream",
        headers={"Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff",
                 "Cache-Control": "no-store"},
    )


@router.delete("/work-folder/{scope}/{name}")
async def remove_work_file(scope: str, name: str, request: Request) -> dict[str, bool]:
    by = await asyncio.to_thread(work_folder.caller_owner, request)
    owner = by if scope == "yours" else work_folder.COMPANY if scope == "company" and by else None
    if not owner or not await asyncio.to_thread(work_folder.remove, owner, name):
        raise HTTPException(status_code=404, detail="No such file.")
    from openexecutive.audit import log_event

    await asyncio.to_thread(
        log_event, "work_folder_remove", f"Removed {name} from the {scope} work folder",
        details={"scope": scope, "name": name, "by": by},
    )
    return {"removed": True}


@router.post("/work-folder/{scope}")
async def add_work_files(
    scope: str,
    request: Request,
    files: list[UploadFile] = File(...),  # noqa: B008 — FastAPI multipart marker, mirrors chat.py
) -> dict[str, Any]:
    by = await asyncio.to_thread(work_folder.caller_owner, request)
    owner = by if scope == "yours" else work_folder.COMPANY if scope == "company" and by else None
    if owner is None or by is None:
        raise HTTPException(status_code=404, detail="No work folder here.")
    if len(files) > _MAX_UPLOAD_FILES:  # input-safety
        raise HTTPException(status_code=400, detail=f"At most {_MAX_UPLOAD_FILES} files at a time.")
    from openexecutive.workflows.turn_files import collect

    uploads: list[tuple[str, bytes]] = []
    for upload in files:
        body = await upload.read(_MAX_UPLOAD_BYTES + 1)
        if len(body) > _MAX_UPLOAD_BYTES:  # input-safety
            raise HTTPException(status_code=400, detail=f"Each file can be at most {_MAX_UPLOAD_BYTES // 2**20} MB.")
        uploads.append((upload.filename or "file", body))
    # Two files of the same name in one go are both kept, the second as "name (2)".
    # Someone else's company file is never replaced (``work_folder.keep``):
    # the new one is kept beside it as "name (2)".
    kept = await asyncio.to_thread(
        work_folder.keep, owner, _plain_names(collect(uploads)),
        # Checked like a file attached in chat when a job takes it.
        made_by="you", made_in="added by hand", from_outside=True, made_for=by,
    )
    if isinstance(kept, str):  # input-safety
        raise HTTPException(status_code=507 if "too full" in kept else 400, detail=kept)
    if owner == work_folder.COMPANY:
        from openexecutive.audit import log_event

        await asyncio.to_thread(
            log_event, "work_folder_add", f"Added {', '.join(kept)} to the company work folder",
            details={"scope": scope, "names": kept, "by": by},
        )
    return {"kept": kept}
