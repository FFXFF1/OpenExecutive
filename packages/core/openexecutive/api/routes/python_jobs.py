"""Result files of Python jobs (workflows/python_job.py), for the principal.

  GET /python-jobs/running?session_id= — long jobs still running in a chat
  GET /python-jobs/{job_id}/{name} — download one file a job wrote

The Executive links these in its reply. They are the principal's alone, like
the jobs themselves (``run_python_job`` is offered only on their own turns),
and served as downloads that a browser never renders in the app's origin.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

router = APIRouter()

# A chart or picture shows in the chat (``<img>``), so it goes out as its own
# image type; anything else stays a download. Never SVG, which can carry script.
_IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                ".webp": "image/webp"}


@router.get("/python-jobs/running")
def running_jobs(session_id: str, request: Request) -> dict[str, list[dict[str, str]]]:
    """The long jobs still running in a chat the caller may write in
    (``workflows/python_job_later.py``), for the chat's "still working" line:
    each one's label and when it started. Any other chat lists none."""
    from openexecutive.api.routes.chat import may_carry_on
    from openexecutive.workflows import python_job_later

    if not may_carry_on(request, session_id):
        return {"jobs": []}
    return {"jobs": python_job_later.running(session_id)}


@router.get("/python-jobs/{job_id}/{name}")
def download_job_file(job_id: str, name: str, request: Request) -> FileResponse:
    from openexecutive.api.routes.people import caller_is_principal
    from openexecutive.workflows.python_job import result_file

    if not caller_is_principal(request):
        raise HTTPException(status_code=403, detail="Only the account owner can download these.")
    path = result_file(job_id, name)
    if path is None:
        raise HTTPException(status_code=404, detail="No such file, or it has expired.")
    return FileResponse(
        path,
        filename=path.name,
        media_type=_IMAGE_TYPES.get(path.suffix.lower(), "application/octet-stream"),
        # no-store: a result can quote Knowledge documents; keep it out of the
        # browser's disk cache, as confidential artifact downloads do.
        headers={"Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff",
                 "Cache-Control": "no-store"},
    )
