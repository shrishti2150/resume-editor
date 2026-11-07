"""LinkedIn context (RE-34): upload the "Save to PDF" export or paste text → review → save.

No scraping: nothing here ever requests linkedin.com. The URL is stored for reference.
"""

import uuid
from typing import Annotated, Any
from urllib.parse import quote

import anthropic
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError

from app.ai.client import AIError, get_ai_client
from app.ai.ratelimit import RateLimiter
from app.auth.users import CurrentUser
from app.config import get_settings
from app.db import AsyncSessionDep
from app.importers import ImportFileError, extract_text
from app.linkedin import actions
from app.linkedin import repo as linkedin
from app.linkedin.compare import missing_from_resume, norm
from app.resume import edit
from app.resume import repo as resumes
from app.routes.pages import optional_uuid, render
from app.schemas.linkedin import LINKEDIN_URL, LinkedInProfileData
from app.vault import repo as vault_repo

router = APIRouter(prefix="/linkedin")
linkedin_limiter = RateLimiter(limit=get_settings().ai_imports_per_hour, window_seconds=3600)
AIClient = Annotated[anthropic.AsyncAnthropic, Depends(get_ai_client)]


def _clean_url(url: str) -> str | None:
    """'' for none, the URL if it's a linkedin.com/in/ profile link, else None (invalid)."""
    url = url.strip()
    if not url:
        return ""
    if not url.startswith("http"):
        url = f"https://{url}"
    return url if LINKEDIN_URL.match(url) else None


async def _page(
    request: Request,
    user: Any,
    session: AsyncSessionDep,
    error: str = "",
    code: int = 200,
    resume_id: uuid.UUID | None = None,
    flash: str = "",
) -> HTMLResponse:
    profile = await linkedin.get_profile(session, user.id)
    data = linkedin.confirmed(profile)
    user_resumes = await resumes.list_resumes(session, user.id)
    chosen = None
    report = None
    in_vault: set[str] = set()
    if data is not None and user_resumes:
        chosen_id = resume_id or user_resumes[0].id
        chosen = await resumes.get_resume(session, user.id, chosen_id)
        if chosen is not None:
            report = missing_from_resume(chosen.content, data)
            in_vault = {norm(i.title) for i in await vault_repo.all_items(session, user.id)}
    pending = (
        LinkedInProfileData.model_validate(profile.pending)
        if profile is not None and profile.pending is not None
        else None
    )
    page = render(
        request,
        "linkedin/page.html",
        user=user,
        profile=profile,
        data=data,
        pending=pending,
        error=error,
        resumes=user_resumes,
        chosen=chosen,
        report=report,
        in_vault=in_vault,
        norm=norm,
        flash=flash,
    )
    page.status_code = code
    return page


@router.get("", response_class=HTMLResponse)
async def page(
    request: Request,
    user: CurrentUser,
    session: AsyncSessionDep,
    resume: str = "",
    added: str = "",
    error: str = "",
) -> HTMLResponse:
    flash = {"resume": "Added to the resume.", "vault": "Added to your vault."}.get(added, "")
    return await _page(
        request, user, session, error=error[:300], resume_id=optional_uuid(resume), flash=flash
    )


@router.post("/parse", response_model=None)
async def parse(
    request: Request,
    user: CurrentUser,
    session: AsyncSessionDep,
    ai: AIClient,
    text: Annotated[str, Form()] = "",
    url: Annotated[str, Form()] = "",
    file: Annotated[UploadFile | None, File()] = None,
) -> Response:
    clean_url = _clean_url(url)
    if clean_url is None:
        return await _page(
            request,
            user,
            session,
            "That doesn't look like a LinkedIn profile URL (linkedin.com/in/…).",
            422,
        )
    max_bytes = get_settings().import_max_bytes
    data = await file.read(max_bytes + 1) if file is not None else b""
    if len(data) > max_bytes:
        return await _page(request, user, session, "That file is too large.", 413)
    if data:
        try:
            profile_text = await run_in_threadpool(extract_text, data)
        except ImportFileError as exc:
            return await _page(request, user, session, str(exc), 400)
        source = "pdf"
    else:
        profile_text, source = text.strip(), "text"
    if not profile_text:
        return await _page(
            request,
            user,
            session,
            "Upload your LinkedIn PDF export or paste your profile text.",
            400,
        )
    if not linkedin_limiter.allow(user.id):
        return await _page(
            request, user, session, "Too many requests. Please try again later.", 429
        )
    try:
        parsed = await linkedin.parse_profile_text(ai, profile_text)
    except AIError as exc:
        return await _page(request, user, session, str(exc), 502)
    await linkedin.save_pending(session, user.id, parsed, source, clean_url)
    return RedirectResponse("/linkedin#review", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/confirm")
async def confirm(user: CurrentUser, session: AsyncSessionDep) -> RedirectResponse:
    await linkedin.confirm_pending(session, user.id)
    return RedirectResponse("/linkedin", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/discard")
async def discard(user: CurrentUser, session: AsyncSessionDep) -> RedirectResponse:
    await linkedin.discard_pending(session, user.id)
    return RedirectResponse("/linkedin", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/url", response_model=None)
async def save_url(
    request: Request, user: CurrentUser, session: AsyncSessionDep, url: Annotated[str, Form()] = ""
) -> Response:
    clean_url = _clean_url(url)
    if clean_url is None:
        return await _page(
            request,
            user,
            session,
            "That doesn't look like a LinkedIn profile URL (linkedin.com/in/…).",
            422,
        )
    await linkedin.set_url(session, user.id, clean_url)
    return RedirectResponse("/linkedin", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/delete")
async def delete(user: CurrentUser, session: AsyncSessionDep) -> RedirectResponse:
    await linkedin.delete_profile(session, user.id)
    return RedirectResponse("/linkedin", status_code=status.HTTP_303_SEE_OTHER)


# --- RE-35: what's on LinkedIn but missing from a resume ---------------------------------


@router.post("/missing/add")
async def add_missing(
    user: CurrentUser,
    session: AsyncSessionDep,
    resume_id: Annotated[uuid.UUID, Form()],
    key: Annotated[str, Form()],
    target: Annotated[str, Form()] = "resume",
) -> RedirectResponse:
    data = linkedin.confirmed(await linkedin.get_profile(session, user.id))
    resume = await resumes.get_resume(session, user.id, resume_id)
    if data is None or resume is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    back = f"/linkedin?resume={resume_id}"
    try:
        if target == "vault":
            await vault_repo.create_item(session, user.id, actions.to_vault_item(data, key))
            return RedirectResponse(
                f"{back}&added=vault#missing", status_code=status.HTTP_303_SEE_OTHER
            )
        result = await resumes.save_content(
            session, user.id, resume_id, lambda doc: actions.add_to_resume(doc, data, key)
        )
    except actions.UnknownItem:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown LinkedIn item") from None
    except (edit.EditError, ValidationError) as exc:
        msg = str(exc) if isinstance(exc, edit.EditError) else "That item doesn't fit the resume."
        return RedirectResponse(
            f"{back}&error={quote(msg)}#missing", status_code=status.HTTP_303_SEE_OTHER
        )
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resume not found")
    return RedirectResponse(f"{back}&added=resume#missing", status_code=status.HTTP_303_SEE_OTHER)
