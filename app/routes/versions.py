"""Named, immutable resume versions (RE-30; browse / compare / restore in RE-31). User-scoped."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, StringConstraints, ValidationError

from app.auth.users import CurrentUser
from app.db import AsyncSessionDep
from app.resume import repo
from app.routes.pages import render, templates

router = APIRouter(prefix="/resumes")


class VersionForm(BaseModel):
    name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=repo.VERSION_NAME_MAX),
    ]
    note: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=repo.VERSION_NOTE_MAX)
    ] = ""


@router.post("/{resume_id}/versions", response_model=None)
async def save_version(
    request: Request,
    resume_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    name: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
) -> HTMLResponse | JSONResponse:
    try:
        form = VersionForm(name=name, note=note)
    except ValidationError as exc:
        field = str(exc.errors()[0]["loc"][0])
        message = (
            "Give the version a name."
            if field == "name" and not name.strip()
            else f"The {field} is too long."
        )
        return JSONResponse({"detail": message}, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)
    version = await repo.save_version(session, user.id, resume_id, form.name, form.note)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resume not found")
    resume = await repo.get_resume(session, user.id, resume_id)
    versions = await repo.list_versions(session, user.id, resume_id)
    return templates.TemplateResponse(
        request, "resumes/_version_info.html", {"resume": resume, "versions": versions}
    )


@router.get("/{resume_id}/versions", response_class=HTMLResponse)
async def versions_page(
    request: Request, resume_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> HTMLResponse:
    resume = await repo.get_resume(session, user.id, resume_id)
    if resume is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resume not found")
    versions = await repo.list_versions(session, user.id, resume_id)
    return render(request, "versions/list.html", user=user, resume=resume, versions=versions)
