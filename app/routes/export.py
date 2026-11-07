"""Downloads: the current draft or a saved version as DOCX (RE-33). User-scoped.

Rendering runs in a threadpool (CLAUDE.md: blocking work off the event loop) and
outside any DB transaction. Only IDs are logged, never content.
"""

import logging
import re
import unicodedata
import uuid
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from app.auth.users import CurrentUser
from app.db import AsyncSessionDep
from app.export.docx import DOCX_MEDIA_TYPE, build_docx
from app.resume import repo
from app.schemas.resume import ResumeDocument, ResumeSettings

router = APIRouter(prefix="/resumes")
log = logging.getLogger(__name__)


def download_name(name: str, ext: str) -> tuple[str, str]:
    """(ASCII fallback, UTF-8 percent-encoded) filenames for Content-Disposition."""
    base = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", " ", name)
    base = re.sub(r"\s+", " ", base).strip(" .")[:80] or "resume"
    ascii_base = unicodedata.normalize("NFKD", base).encode("ascii", "ignore").decode()
    ascii_base = re.sub(r"[^A-Za-z0-9 ._-]+", "", ascii_base).strip(" .") or "resume"
    return f"{ascii_base}.{ext}", quote(f"{base}.{ext}")


def _file(data: bytes, name: str, ext: str, media_type: str) -> Response:
    plain, encoded = download_name(name, ext)
    return Response(
        data,
        media_type=media_type,
        headers={
            "Content-Disposition": f"attachment; filename=\"{plain}\"; filename*=UTF-8''{encoded}",
            "Cache-Control": "no-store",
        },
    )


async def _docx(doc: ResumeDocument, settings: ResumeSettings, name: str) -> Response:
    data = await run_in_threadpool(build_docx, doc, settings)
    return _file(data, name, "docx", DOCX_MEDIA_TYPE)


@router.get("/{resume_id}/export.docx")
async def export_draft_docx(
    resume_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> Response:
    resume = await repo.get_resume(session, user.id, resume_id)
    if resume is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resume not found")
    doc, settings, name = resume.content, resume.settings, resume.name
    await session.commit()  # end the read transaction before rendering
    log.info("docx export resume=%s", resume_id)
    return await _docx(doc, settings, name)


@router.get("/{resume_id}/versions/{version_id}/export.docx")
async def export_version_docx(
    resume_id: uuid.UUID, version_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> Response:
    resume = await repo.get_resume(session, user.id, resume_id)
    version = await repo.get_version(session, user.id, resume_id, version_id)
    if resume is None or version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Version not found")
    doc, settings = version.content, version.settings
    name = f"{resume.name} - {version.name}"
    await session.commit()
    log.info("docx export resume=%s version=%s", resume_id, version_id)
    return await _docx(doc, settings, name)
