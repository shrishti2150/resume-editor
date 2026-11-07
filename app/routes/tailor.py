"""Tailoring (RE-25/26/27): start, review (diff per section, accept/reject, accept all,
lock sections) and save as a new version linked to the job description. User-scoped."""

import uuid
from collections import OrderedDict
from typing import Annotated, Any

import anthropic
from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.ai.client import AIError, get_ai_client
from app.ai.ratelimit import RateLimiter
from app.auth.users import CurrentUser
from app.config import get_settings
from app.db import AsyncSessionDep
from app.jobs import repo as jobs
from app.models.resume import Resume
from app.resume import edit
from app.resume import repo as resumes
from app.resume.edit import SECTION_LABELS
from app.resume.patch import EditPatch
from app.resume.render import render_resume
from app.routes.chat import edit_view
from app.routes.pages import render
from app.tailor import service

router = APIRouter(prefix="/resumes")
tailor_limiter = RateLimiter(limit=get_settings().ai_imports_per_hour, window_seconds=3600)
AIClient = Annotated[anthropic.AsyncAnthropic, Depends(get_ai_client)]


@router.post("/{resume_id}/tailor", response_model=None)
async def start(
    request: Request,
    resume_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    ai: AIClient,
    job_id: Annotated[uuid.UUID, Form()],
    include_vault: Annotated[bool, Form()] = False,
    include_linkedin: Annotated[bool, Form()] = False,
) -> Response:
    if await resumes.get_resume(session, user.id, resume_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resume not found")
    if await jobs.get_job(session, user.id, job_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job description not found")
    back = f"/jobs/{job_id}?resume={resume_id}"
    if not tailor_limiter.allow(user.id):
        return RedirectResponse(f"{back}&tailor_error=rate#tailor", status.HTTP_303_SEE_OTHER)
    try:
        tailoring = await service.run_tailoring(
            session,
            ai,
            user.id,
            resume_id,
            job_id,
            include_vault=include_vault,
            include_linkedin=include_linkedin,
        )
    except AIError as exc:
        page = render(request, "tailor/error.html", user=user, message=str(exc), back=back)
        page.status_code = 502
        return page
    return RedirectResponse(
        f"/resumes/{resume_id}/tailor/{tailoring.id}", status.HTTP_303_SEE_OTHER
    )


def _section_title(resume: Resume, patch: EditPatch) -> tuple[str, str]:
    """(group key, heading) for the section an edit belongs to."""
    doc = resume.content
    section_id = edit.section_of(doc, patch.target_id)
    if section_id is None:
        if patch.target_id == doc.contact.id or any(
            link.id == patch.target_id for link in doc.contact.links
        ):
            return "contact", "Contact"
        return "other", "Other changes"
    section = next(s for s in doc.sections if s.id == section_id)
    return str(section.id), f"{section.title} ({SECTION_LABELS[section.type]})"


@router.get("/{resume_id}/tailor/{tailoring_id}", response_class=HTMLResponse)
async def review(
    request: Request,
    resume_id: uuid.UUID,
    tailoring_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    applied: int | None = None,
    failed: int | None = None,
) -> HTMLResponse:
    resume = await resumes.get_resume(session, user.id, resume_id)
    tailoring = await service.get_tailoring(session, user.id, resume_id, tailoring_id)
    if resume is None or tailoring is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tailoring not found")
    groups: OrderedDict[str, dict[str, Any]] = OrderedDict()
    pending = 0
    for item in await service.tailoring_edits(session, user.id, tailoring_id):
        view = edit_view(item, resume)
        key, heading = _section_title(resume, view["patch"])
        groups.setdefault(key, {"heading": heading, "section_id": key, "edits": []})[
            "edits"
        ].append(view)
        pending += item.status == "proposed"
    sections = [
        {"id": s.id, "title": s.title, "locked": s.id in resume.settings.locked_section_ids}
        for s in resume.content.sections
    ]
    return render(
        request,
        "tailor/review.html",
        user=user,
        resume=resume,
        tailoring=tailoring,
        groups=list(groups.values()),
        pending=pending,
        sections=sections,
        preview=render_resume(resume.content, resume.settings),
        default_name=f"Tailored: {tailoring.job_title}"[:100],
        applied=applied,
        failed=failed,
    )


@router.post("/{resume_id}/tailor/{tailoring_id}/accept-all")
async def accept_all(
    resume_id: uuid.UUID, tailoring_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> RedirectResponse:
    if await service.get_tailoring(session, user.id, resume_id, tailoring_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tailoring not found")
    applied, failed = await service.accept_all(session, user.id, resume_id, tailoring_id)
    return RedirectResponse(
        f"/resumes/{resume_id}/tailor/{tailoring_id}?applied={applied}&failed={failed}",
        status.HTTP_303_SEE_OTHER,
    )


@router.post("/{resume_id}/tailor/{tailoring_id}/save")
async def save(
    resume_id: uuid.UUID,
    tailoring_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    name: Annotated[str, Form()] = "",
) -> RedirectResponse:
    tailoring = await service.get_tailoring(session, user.id, resume_id, tailoring_id)
    if tailoring is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tailoring not found")
    clean = name.strip()[:100] or f"Tailored: {tailoring.job_title}"[:100]
    await service.save_as_version(session, user.id, tailoring, clean)
    return RedirectResponse(f"/resumes/{resume_id}/versions", status.HTTP_303_SEE_OTHER)


# --- RE-27: lock a section so the AI never edits it ---------------------------------------


@router.post("/{resume_id}/sections/{section_id}/lock")
async def toggle_lock(
    request: Request,
    resume_id: uuid.UUID,
    section_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    back: Annotated[str, Form()] = "",
) -> RedirectResponse:
    resume = await resumes.get_resume(session, user.id, resume_id)
    if resume is None or section_id not in set(resume.content.section_ids()):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Section not found")
    await resumes.toggle_lock(session, user.id, resume_id, section_id)
    # Only redirect within this resume's pages.
    target = back if back.startswith(f"/resumes/{resume_id}") else f"/resumes/{resume_id}"
    return RedirectResponse(target, status.HTTP_303_SEE_OTHER)
