"""How I do things: the caller's own learned skills (``memory.learned_skills``).

Each person sees, edits, undoes and removes their own skills, and nobody
else's (the principal included). The caller is resolved as for the History
notes (``api.routes.history._caller``).

Routes:
  GET    /memories/skills                 — the caller's skills
  GET    /memories/skills/{id}            — one skill with its changes
  GET    /memories/skills/{id}/skill-md   — one skill as a SKILL.md (Agent Skills format)
  PATCH  /memories/skills/{id}            — change it to their own wording
  POST   /memories/skills/{id}/undo       — put back what the latest change replaced
  POST   /memories/skills/{id}/bring-back — offer a set-aside skill again
  DELETE /memories/skills/{id}            — remove it
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from openexecutive.api.routes.history import _audit, _caller, _refuse
from openexecutive.memory import learned_skills

router = APIRouter()

_GONE = "That skill isn't there any more."


class SkillChangeOut(BaseModel):
    id: int
    at: str
    by: str
    note: str
    made: bool


class SkillOut(BaseModel):
    id: int
    name: str
    when_to_use: str
    steps: list[str]
    watch_out: list[str]
    check: str
    private: bool
    created_at: str
    updated_at: str
    uses: int
    last_used_at: str | None
    # When the look-back set it aside (the jobs that followed it kept going
    # wrong); None while it is in use.
    retired_at: str | None = None
    changes: list[SkillChangeOut] = []


class SkillsOut(BaseModel):
    skills: list[SkillOut]


class SkillEdit(BaseModel):
    name: str | None = None
    when_to_use: str | None = None
    steps: list[str] | None = None
    watch_out: list[str] | None = None
    check: str | None = None


class UndoOut(BaseModel):
    removed: bool
    skill: SkillOut | None


def _skill(row: dict[str, Any], changes: list[dict[str, Any]] | None = None) -> SkillOut:
    fields = {k: row[k] for k in SkillOut.model_fields if k != "changes"}
    return SkillOut(**fields, changes=[SkillChangeOut(**c) for c in (changes or [])])


def _with_changes(skill_id: int, person_id: int) -> SkillOut:
    row = learned_skills.get_skill(skill_id, person_id=person_id)
    if row is None:
        raise _refuse(404, "not_found", _GONE)
    return _skill(row, learned_skills.changes_for(skill_id, person_id=person_id))


@router.get("/memories/skills", response_model=SkillsOut)
async def list_learned_skills(request: Request) -> SkillsOut:
    person = _caller(request)
    assert person.id is not None
    return SkillsOut(skills=[_skill(r) for r in learned_skills.list_skills(person.id, set_aside=True)])


@router.get("/memories/skills/{skill_id}", response_model=SkillOut)
async def get_learned_skill(request: Request, skill_id: int) -> SkillOut:
    person = _caller(request)
    assert person.id is not None
    return _with_changes(skill_id, person.id)


@router.get("/memories/skills/{skill_id}/skill-md", response_class=PlainTextResponse)
async def learned_skill_md(request: Request, skill_id: int) -> PlainTextResponse:
    person = _caller(request)
    assert person.id is not None
    row = learned_skills.get_skill(skill_id, person_id=person.id)
    if row is None:
        raise _refuse(404, "not_found", _GONE)
    return PlainTextResponse(learned_skills.to_skill_md(row), media_type="text/markdown")


@router.patch("/memories/skills/{skill_id}", response_model=SkillOut)
async def edit_learned_skill(request: Request, skill_id: int, body: SkillEdit,
                             expected: int | None = None) -> SkillOut:
    """``expected``: the newest change the editor showed; 409 when a newer
    one came in, so the edit never overwrites it."""
    person = _caller(request)
    assert person.id is not None
    try:
        row = learned_skills.edit_skill(skill_id, person_id=person.id,
                                        changes=body.model_dump(exclude_none=True), expected=expected)
    except learned_skills.ChangedSince:
        raise _refuse(409, "changed_since", "It has changed since you opened it. Cancel, then edit it again "
                      "to see the latest.") from None
    except ValueError as exc:
        raise _refuse(422, "not_allowed", str(exc)) from None
    if row is None:
        raise _refuse(404, "not_found", _GONE)
    _audit("learned_skill_edited", f"Person {person.id} edited one of their skills",
           {"person_id": person.id, "skill_id": skill_id})
    return _with_changes(skill_id, person.id)


@router.post("/memories/skills/{skill_id}/bring-back", response_model=SkillOut)
async def bring_back_learned_skill(request: Request, skill_id: int) -> SkillOut:
    person = _caller(request)
    assert person.id is not None
    if learned_skills.bring_back(skill_id, person_id=person.id) is None:
        raise _refuse(404, "not_found", _GONE)
    _audit("learned_skill_brought_back", f"Person {person.id} brought back one of their skills",
           {"person_id": person.id, "skill_id": skill_id})
    return _with_changes(skill_id, person.id)


@router.post("/memories/skills/{skill_id}/undo", response_model=UndoOut)
async def undo_learned_skill(request: Request, skill_id: int, change_id: int | None = None,
                             expected: int | None = None) -> UndoOut:
    """Undo the latest change (``expected``: the change the screen showed as
    latest, 409 when a newer one came in), or, with ``change_id`` (the chat's
    chip), what that chat did from that change on, while it is still the
    newest."""
    person = _caller(request)
    assert person.id is not None
    try:
        if change_id is None:
            row = learned_skills.undo_last_change(skill_id, person_id=person.id, expected=expected)
        else:
            row = learned_skills.undo_chat_changes(skill_id, person_id=person.id, back_to=change_id)
    except learned_skills.ChangedSince:
        raise _refuse(409, "changed_since", "It has changed since. Undo it from How I do things in Memory.") from None
    except learned_skills.NameTaken as exc:
        raise _refuse(409, "name_taken", str(exc)) from None
    if row is None:
        raise _refuse(404, "not_found", "There's nothing to undo on that skill.")
    _audit("learned_skill_undone", f"Person {person.id} undid a change to one of their skills",
           {"person_id": person.id, "skill_id": skill_id})
    if not row:
        return UndoOut(removed=True, skill=None)
    return UndoOut(removed=False, skill=_with_changes(skill_id, person.id))


@router.delete("/memories/skills/{skill_id}")
async def forget_learned_skill(request: Request, skill_id: int) -> dict[str, Any]:
    person = _caller(request)
    assert person.id is not None
    if not learned_skills.forget_skill(skill_id, person_id=person.id):
        raise _refuse(404, "not_found", _GONE)
    _audit("learned_skill_forgotten", f"Person {person.id} removed one of their skills",
           {"person_id": person.id, "skill_id": skill_id})
    return {"forgotten": 1}
