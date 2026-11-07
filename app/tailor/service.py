"""Run a tailoring: snapshot → AI plan + patches → stored for review. No draft changes.

CLAUDE.md: tailoring always creates a new version (on save), the pre-AI draft is kept as
an automatic snapshot, the AI only proposes ID-keyed patches, and no AI call happens
inside a write transaction.
"""

import logging
import uuid

import anthropic
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.chat_context import resume_context
from app.ai.client import structured_extract
from app.chat import repo as chats
from app.jobs import repo as jobs
from app.linkedin import repo as linkedin_repo
from app.models.chat import ChatEdit
from app.models.tailoring import Tailoring
from app.resume import repo as resumes
from app.resume.patch import PatchError
from app.schemas.job import analysis_text
from app.schemas.linkedin import profile_text
from app.schemas.tailor import TailorOutput, to_patches
from app.vault import repo as vault_repo
from app.vault.context import vault_text

logger = logging.getLogger(__name__)
TAILOR_PROMPT = "tailor_v1"
MAX_JD_CONTEXT = 12_000


class TailorError(ValueError):
    pass


async def run_tailoring(
    session: AsyncSession,
    ai: anthropic.AsyncAnthropic,
    user_id: uuid.UUID,
    resume_id: uuid.UUID,
    job_id: uuid.UUID,
    *,
    include_vault: bool = False,
    include_linkedin: bool = False,
) -> Tailoring:
    """Raises TailorError (not found) or AIError (AI failure)."""
    resume = await resumes.get_resume(session, user_id, resume_id)
    job = await jobs.get_job(session, user_id, job_id)
    if resume is None or job is None:
        raise TailorError("Resume or job description not found.")
    analysis = jobs.analysis_of(job)

    blocks = [f"<resume_json>\n{resume_context(resume.content, resume.settings)}\n</resume_json>"]
    if analysis is not None:
        blocks.append(f"<job_analysis>\n{analysis_text(analysis)}\n</job_analysis>")
    blocks.append(f"<job_description>\n{job.text[:MAX_JD_CONTEXT]}\n</job_description>")
    vault_items = await vault_repo.all_items(session, user_id)
    if include_vault and vault_items:
        blocks.append(f"<vault>\n{vault_text(vault_items)}\n</vault>")
    profile = linkedin_repo.confirmed(await linkedin_repo.get_profile(session, user_id))
    if include_linkedin and profile is not None:
        blocks.append(f"<linkedin>\n{profile_text(profile)}\n</linkedin>")
    job_title = job.title

    # Auto-snapshot before any AI tailoring (RE-30), committed before the AI call.
    snapshot = await resumes.snapshot_before_ai(
        session, user_id, resume_id, f"tailoring to {job_title}"
    )
    out = await structured_extract(
        ai,
        prompt=TAILOR_PROMPT,
        tag="",
        text="",
        content="\n\n".join(blocks),
        schema=TailorOutput,
        what="tailoring",
        refusal_message="The AI couldn't tailor this resume. Try again or edit it in the chat.",
        too_long_message="The tailoring response was cut off. Try a shorter job description.",
    )
    patches, notes = to_patches(out)

    resume = await resumes.get_resume(session, user_id, resume_id)  # fresh, after the AI call
    if resume is None:
        raise TailorError("Resume not found.")
    tailoring = Tailoring(
        user_id=user_id,
        resume_id=resume_id,
        job_description_id=job_id,
        job_title=job_title[:200],
        plan=[p.model_dump() for p in out.plan] + [{"target_id": "", "summary": n} for n in notes],
        gaps=[g for g in out.gaps if g.strip()],
        snapshot_version_id=snapshot.id if snapshot else None,
    )
    session.add(tailoring)
    await session.commit()
    vault_titles = {i.id: i.title for i in vault_items}
    await chats.add_edits(session, user_id, resume, None, patches, vault_titles, tailoring.id)
    logger.info("tailoring created id=%s edits=%s", tailoring.id, len(patches))
    return tailoring


async def get_tailoring(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, tailoring_id: uuid.UUID
) -> Tailoring | None:
    result = await session.execute(
        select(Tailoring).where(
            Tailoring.id == tailoring_id,
            Tailoring.user_id == user_id,
            Tailoring.resume_id == resume_id,
        )
    )
    return result.scalar_one_or_none()


async def tailoring_edits(
    session: AsyncSession, user_id: uuid.UUID, tailoring_id: uuid.UUID
) -> list[ChatEdit]:
    result = await session.execute(
        select(ChatEdit)
        .where(ChatEdit.user_id == user_id, ChatEdit.tailoring_id == tailoring_id)
        .order_by(ChatEdit.created_at, ChatEdit.id)
    )
    return list(result.scalars())


async def accept_all(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, tailoring_id: uuid.UUID
) -> tuple[int, int]:
    """Apply every pending edit in order. Returns (applied, failed)."""
    applied = failed = 0
    for item in await tailoring_edits(session, user_id, tailoring_id):
        if item.status != "proposed":
            continue
        try:
            await chats.apply_edit(session, user_id, resume_id, item.id)
            applied += 1
        except (PatchError, chats.EditStateError):
            failed += 1
    return applied, failed


async def save_as_version(
    session: AsyncSession, user_id: uuid.UUID, tailoring: Tailoring, name: str
) -> uuid.UUID | None:
    version = await resumes.save_version(
        session,
        user_id,
        tailoring.resume_id,
        name,
        note="Tailored with AI",
        job_description_id=tailoring.job_description_id,
    )
    if version is None:
        return None
    tailoring.status, tailoring.saved_version_id = "saved", version.id
    await session.commit()
    return version.id
