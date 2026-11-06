"""Resume dashboard actions: create, open, rename, duplicate, delete. All user-scoped."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, StringConstraints, ValidationError

from app.auth.users import CurrentUser
from app.db import AsyncSessionDep
from app.resume import repo
from app.routes.pages import render

router = APIRouter(prefix="/resumes")

NAME_MAX = 100


class ResumeName(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


def _parse_name(raw: str) -> str:
    try:
        return ResumeName(name=raw).name
    except ValidationError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Name must be 1-{NAME_MAX} characters.",
        ) from None


def _home() -> RedirectResponse:
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "Resume not found")


@router.post("")
async def create(
    user: CurrentUser, session: AsyncSessionDep, name: Annotated[str, Form()] = ""
) -> RedirectResponse:
    clean = _parse_name(name.strip() or "Untitled resume")
    resume = await repo.create_resume(session, user.id, clean)
    return RedirectResponse(f"/resumes/{resume.id}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/{resume_id}", response_class=HTMLResponse)
async def open_resume(
    request: Request, resume_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> HTMLResponse:
    resume = await repo.get_resume(session, user.id, resume_id)
    if resume is None:
        raise _not_found()
    return render(request, "resumes/open.html", user=user, resume=resume)


@router.post("/{resume_id}/rename")
async def rename(
    resume_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    name: Annotated[str, Form()],
) -> RedirectResponse:
    if await repo.rename_resume(session, user.id, resume_id, _parse_name(name)) is None:
        raise _not_found()
    return _home()


@router.post("/{resume_id}/duplicate")
async def duplicate(
    resume_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> RedirectResponse:
    source = await repo.get_resume(session, user.id, resume_id)
    if source is None:
        raise _not_found()
    copy_name = f"Copy of {source.name}"[:NAME_MAX]
    await repo.duplicate_resume(session, user.id, resume_id, copy_name)
    return _home()


@router.post("/{resume_id}/delete")
async def delete(
    resume_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> RedirectResponse:
    if not await repo.delete_resume(session, user.id, resume_id):
        raise _not_found()
    return _home()
