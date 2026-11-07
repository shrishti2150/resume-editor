"""Named, immutable resume versions (RE-30; browse / compare / restore in RE-31). User-scoped."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, StringConstraints, ValidationError

from app.auth.users import CurrentUser
from app.db import AsyncSessionDep
from app.jobs import repo as jobs
from app.resume import repo
from app.resume.diff import compare, has_changes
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
    job_description_id: Annotated[str, Form()] = "",
) -> HTMLResponse | JSONResponse:
    jd_id: uuid.UUID | None = None
    if job_description_id:
        try:
            jd_id = uuid.UUID(job_description_id)
        except ValueError:
            jd_id = None
        if jd_id is None or await jobs.get_job(session, user.id, jd_id) is None:
            return JSONResponse({"detail": "Unknown job description."}, status_code=422)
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
    version = await repo.save_version(session, user.id, resume_id, form.name, form.note, jd_id)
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
    jd_titles = {j.id: j.title for j in await jobs.list_jobs(session, user.id)}
    return render(
        request,
        "versions/list.html",
        user=user,
        resume=resume,
        versions=versions,
        jd_titles=jd_titles,
    )


DRAFT = "draft"


async def _doc_for(
    session: AsyncSessionDep, user_id: uuid.UUID, resume: Any, ref: str
) -> tuple[str, Any]:
    """('label', ResumeDocument) for a version ID or 'draft'. 404 if unknown."""
    if ref == DRAFT:
        return "Current draft", resume.content
    try:
        version_id = uuid.UUID(ref)
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Version not found") from None
    version = await repo.get_version(session, user_id, resume.id, version_id)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Version not found")
    return version.name, version.content


@router.get("/{resume_id}/versions/compare", response_class=HTMLResponse)
async def compare_page(
    request: Request,
    resume_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    a: str,
    b: str = DRAFT,
) -> HTMLResponse:
    resume = await repo.get_resume(session, user.id, resume_id)
    if resume is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resume not found")
    label_a, doc_a = await _doc_for(session, user.id, resume, a)
    label_b, doc_b = await _doc_for(session, user.id, resume, b)
    diffs = compare(doc_a, doc_b)
    return render(
        request,
        "versions/compare.html",
        user=user,
        resume=resume,
        versions=await repo.list_versions(session, user.id, resume_id),
        a=a,
        b=b,
        label_a=label_a,
        label_b=label_b,
        diffs=diffs,
        changed=has_changes(diffs),
    )


@router.post("/{resume_id}/versions/{version_id}/rename")
async def rename(
    resume_id: uuid.UUID,
    version_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    name: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
) -> RedirectResponse:
    try:
        form = VersionForm(name=name, note=note)
    except ValidationError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Name must be 1-100 characters."
        ) from None
    if (
        await repo.rename_version(session, user.id, resume_id, version_id, form.name, form.note)
        is None
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Version not found")
    return _to_list(resume_id)


@router.post("/{resume_id}/versions/{version_id}/restore")
async def restore(
    resume_id: uuid.UUID, version_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> RedirectResponse:
    if await repo.restore_version(session, user.id, resume_id, version_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Version not found")
    return RedirectResponse(f"/resumes/{resume_id}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/{resume_id}/versions/{version_id}/delete")
async def delete(
    resume_id: uuid.UUID, version_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> RedirectResponse:
    if not await repo.delete_version(session, user.id, resume_id, version_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Version not found")
    return _to_list(resume_id)


def _to_list(resume_id: uuid.UUID) -> RedirectResponse:
    return RedirectResponse(f"/resumes/{resume_id}/versions", status_code=status.HTTP_303_SEE_OTHER)
