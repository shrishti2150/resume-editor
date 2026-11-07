"""Job descriptions (RE-23): paste or fetch a posting, extract what it asks for. User-scoped."""

import uuid
from typing import Annotated, Any

import anthropic
from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.ai.client import AIError, get_ai_client
from app.ai.ratelimit import RateLimiter
from app.auth.users import CurrentUser
from app.config import get_settings
from app.db import AsyncSessionDep
from app.jobs import repo as jobs
from app.jobs.fetch import FetchError, fetch_text
from app.jobs.match import analyse_match
from app.resume import repo as resumes
from app.routes.pages import optional_uuid, render
from app.vault import repo as vault_repo

router = APIRouter(prefix="/jobs")
jd_limiter = RateLimiter(limit=get_settings().ai_imports_per_hour * 3, window_seconds=3600)
AIClient = Annotated[anthropic.AsyncAnthropic, Depends(get_ai_client)]
MIN_JD_CHARS = 80


async def _list_page(
    request: Request,
    user: Any,
    session: AsyncSessionDep,
    error: str = "",
    form: dict[str, str] | None = None,
    code: int = 200,
) -> HTMLResponse:
    page = render(
        request,
        "jobs/list.html",
        user=user,
        jobs=await jobs.list_jobs(session, user.id),
        error=error,
        form=form or {},
    )
    page.status_code = code
    return page


@router.get("", response_class=HTMLResponse)
async def list_page(request: Request, user: CurrentUser, session: AsyncSessionDep) -> HTMLResponse:
    return await _list_page(request, user, session)


@router.post("", response_model=None)
async def create(
    request: Request,
    user: CurrentUser,
    session: AsyncSessionDep,
    ai: AIClient,
    text: Annotated[str, Form()] = "",
    url: Annotated[str, Form()] = "",
    title: Annotated[str, Form()] = "",
    company: Annotated[str, Form()] = "",
) -> Response:
    form = {"text": text, "url": url, "title": title, "company": company}
    body, source_url = text.strip(), ""
    if not body and url.strip():
        try:
            body = await run_in_threadpool(fetch_text, url)
        except FetchError as exc:
            return await _list_page(request, user, session, str(exc), form, 400)
        source_url = url.strip()
    elif url.strip():
        source_url = url.strip()  # pasted text wins; keep the link for reference
    if len(body) < MIN_JD_CHARS:
        msg = (
            "That page didn't have enough text (it may need JavaScript). Paste the text instead."
            if source_url and not text.strip()
            else "Paste the job description (or give a link)."
        )
        return await _list_page(request, user, session, msg, form, 400)
    if not jd_limiter.allow(user.id):
        return await _list_page(
            request, user, session, "Too many requests. Try again later.", form, 429
        )
    try:
        analysis = await jobs.analyse(ai, body)
    except AIError as exc:
        return await _list_page(request, user, session, str(exc), form, 502)
    job = await jobs.create_job(
        session,
        user.id,
        text=body,
        analysis=analysis,
        title=title,
        company=company,
        source_url=source_url,
    )
    return RedirectResponse(f"/jobs/{job.id}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/{job_id}", response_class=HTMLResponse)
async def detail(
    request: Request,
    job_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    resume: str = "",
) -> HTMLResponse:
    job = await jobs.get_job(session, user.id, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job description not found")
    analysis = jobs.analysis_of(job)
    user_resumes = await resumes.list_resumes(session, user.id)
    chosen = None
    report = None
    if analysis is not None and user_resumes:
        chosen = await resumes.get_resume(
            session, user.id, optional_uuid(resume) or user_resumes[0].id
        )
        if chosen is not None:
            vault = await vault_repo.all_items(session, user.id)
            report = analyse_match(chosen.content, chosen.settings, analysis, vault)
    return render(
        request,
        "jobs/detail.html",
        user=user,
        job=job,
        a=analysis,
        resumes=user_resumes,
        chosen=chosen,
        report=report,
    )


@router.post("/{job_id}/delete")
async def delete(
    job_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> RedirectResponse:
    if not await jobs.delete_job(session, user.id, job_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job description not found")
    return RedirectResponse("/jobs", status_code=status.HTTP_303_SEE_OTHER)
