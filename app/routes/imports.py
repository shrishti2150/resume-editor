"""Import an existing resume: upload → extract → AI parse → review → save. User-scoped.

The file is read into memory, never written to disk or stored. Only IDs are logged.
"""

import logging
import uuid
from pathlib import PurePath
from typing import Annotated, Any

import anthropic
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.ai.client import AIError, get_ai_client, parse_resume_text
from app.ai.ratelimit import RateLimiter
from app.auth.users import CurrentUser
from app.config import get_settings
from app.db import AsyncSessionDep
from app.importers import ImportFileError, extract_text
from app.importers import repo as imports
from app.importers.parsed import to_document
from app.resume.edit import SECTION_LABELS
from app.resume.render import render_resume
from app.routes.pages import render
from app.routes.resumes import NAME_MAX
from app.schemas.resume import ResumeDocument, ResumeSettings
from app.vault import from_resume

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/imports")
import_limiter = RateLimiter(limit=get_settings().ai_imports_per_hour, window_seconds=3600)

AIClient = Annotated[anthropic.AsyncAnthropic, Depends(get_ai_client)]


def _upload_page(request: Request, user: Any, error: str = "", code: int = 200) -> HTMLResponse:
    page = render(
        request,
        "imports/upload.html",
        user=user,
        error=error,
        max_mb=get_settings().import_max_bytes // (1024 * 1024),
    )
    page.status_code = code
    return page


def _section_summary(section: Any) -> str:
    if section.type == "summary":
        words = len(section.content.split())
        return f"{words} word{'s' if words != 1 else ''}"
    n = len(section.entries)
    return f"{n} entr{'ies' if n != 1 else 'y'}"


@router.get("/new", response_class=HTMLResponse)
async def upload_page(request: Request, user: CurrentUser) -> HTMLResponse:
    return _upload_page(request, user)


@router.post("", response_model=None)
async def upload(
    request: Request,
    user: CurrentUser,
    session: AsyncSessionDep,
    ai: AIClient,
    file: Annotated[UploadFile, File()],
) -> Response:
    max_bytes = get_settings().import_max_bytes
    data = await file.read(max_bytes + 1)
    if not data:
        return _upload_page(request, user, "Choose a file to upload.", 400)
    if len(data) > max_bytes:
        return _upload_page(
            request, user, f"That file is too large (max {max_bytes // (1024 * 1024)} MB).", 413
        )
    try:
        text = await run_in_threadpool(extract_text, data)
    except ImportFileError as exc:
        return _upload_page(request, user, str(exc), 400)

    if not import_limiter.allow(user.id):
        return _upload_page(
            request, user, "You've imported a lot of files recently. Please try again later.", 429
        )
    try:
        parsed = await parse_resume_text(ai, text)
    except AIError as exc:
        return _upload_page(request, user, str(exc), 502)

    doc, review_id = to_document(parsed)
    filename = PurePath(file.filename or "Imported resume").stem or "Imported resume"
    item = await imports.create_import(session, user.id, filename, doc, review_id)
    logger.info("resume import ready id=%s user=%s", item.id, user.id)
    return RedirectResponse(f"/imports/{item.id}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/{import_id}", response_class=HTMLResponse)
async def review_page(
    request: Request, import_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> HTMLResponse:
    item = await imports.get_import(session, user.id, import_id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Import not found")
    doc: ResumeDocument = item.content
    return render(
        request,
        "imports/review.html",
        user=user,
        item=item,
        doc=doc,
        section_labels=SECTION_LABELS,
        summarize=_section_summary,
        preview=render_resume(doc, ResumeSettings()),
        default_name=item.filename[:NAME_MAX],
    )


@router.post("/{import_id}/save")
async def save(
    request: Request,
    import_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    name: Annotated[str, Form()] = "",
) -> RedirectResponse:
    form = await request.form()
    keep: set[uuid.UUID] = set()
    for raw in form.getlist("keep"):
        try:
            keep.add(uuid.UUID(str(raw)))
        except ValueError:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Invalid section") from None
    clean = name.strip()[:NAME_MAX] or "Imported resume"
    resume = await imports.save_import(session, user.id, import_id, clean, keep)
    if resume is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Import not found")
    # RE-41: everything in an imported resume is also kept in the career vault.
    saved = await from_resume.save_items(
        session, user.id, from_resume.items_from_doc(resume.content)
    )
    logger.info(
        "import saved resume=%s vault_added=%d vault_skipped=%d",
        resume.id,
        saved.added,
        saved.skipped,
    )
    return RedirectResponse(f"/resumes/{resume.id}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/{import_id}/discard")
async def discard(
    import_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> RedirectResponse:
    if not await imports.discard_import(session, user.id, import_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Import not found")
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
