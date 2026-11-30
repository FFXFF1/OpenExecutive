from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request

from openexecutive.api.models import CompanyProfileResponse, CompanyProfileUpdateRequest
from openexecutive.config import get_settings
from openexecutive.memory.company_profile import PROFILE_EDIT_LOCK, CompanyProfile
from openexecutive.onboarding.profile_builder import load_or_create_profile

router = APIRouter()


@router.get("/company-profile", response_model=CompanyProfileResponse)
async def get_company_profile() -> CompanyProfileResponse:
    profile = load_or_create_profile()
    if profile.is_empty():
        raise HTTPException(status_code=404, detail="No company profile found. Complete onboarding first.")
    return CompanyProfileResponse(**profile.model_dump())


@router.patch("/company-profile", response_model=CompanyProfileResponse)
async def update_company_profile(
    body: CompanyProfileUpdateRequest, request: Request
) -> CompanyProfileResponse:
    # The company profile is administration, saved by the same rule as
    # setup's saves, which write it too (``people.require_people_admin``).
    from openexecutive.api.routes.people import require_people_admin

    # Off the event loop, like the save: the check reads People from sqlite.
    await asyncio.to_thread(require_people_admin, request)
    # A worker thread: the edit holds PROFILE_EDIT_LOCK (shared with the
    # update_company_profile chat tool) around blocking file I/O, which must
    # never wait on the event loop every SSE stream shares.
    validated = await asyncio.to_thread(_apply_update, body)
    return CompanyProfileResponse(**validated.model_dump())


def _apply_update(body: CompanyProfileUpdateRequest) -> CompanyProfile:
    settings = get_settings()
    with PROFILE_EDIT_LOCK:
        profile = load_or_create_profile()
        if profile.is_empty():
            raise HTTPException(status_code=404, detail="No company profile found. Complete onboarding first.")

        update_data = body.model_dump(exclude_unset=True)
        # Convert nested Pydantic models to dicts so model_copy merges cleanly
        update_data = {
            k: v.model_dump() if hasattr(v, "model_dump") else v
            for k, v in update_data.items()
        }

        updated = profile.model_copy(update=update_data)
        validated = CompanyProfile.model_validate(updated.model_dump())
        validated.save_to_yaml(settings.company_profile_path)
    return validated
