"""User-scoped storage for job descriptions."""

import uuid

import anthropic
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.client import AIError, structured_extract
from app.models.job import JobDescription
from app.models.resume import Version
from app.schemas.job import JDAnalysis

JD_PROMPT = "jd_extract_v1"
MAX_JD_CHARS = 30_000


async def analyse(client: anthropic.AsyncAnthropic, text: str) -> JDAnalysis:
    if len(text) > MAX_JD_CHARS:
        raise AIError("That job description is very long. Paste just the role's description.")
    return await structured_extract(
        client,
        prompt=JD_PROMPT,
        tag="job_description",
        text=text,
        schema=JDAnalysis,
        what="jd extract",
        max_tokens=4000,
        refusal_message="The AI couldn't process that job description. Try pasting it again.",
        too_long_message="That job description is too long to analyse in one go.",
    )


async def list_jobs(session: AsyncSession, user_id: uuid.UUID) -> list[JobDescription]:
    result = await session.execute(
        select(JobDescription)
        .where(JobDescription.user_id == user_id)
        .order_by(JobDescription.created_at.desc(), JobDescription.id)
    )
    return list(result.scalars())


async def get_job(
    session: AsyncSession, user_id: uuid.UUID, job_id: uuid.UUID
) -> JobDescription | None:
    result = await session.execute(
        select(JobDescription).where(JobDescription.id == job_id, JobDescription.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def create_job(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    text: str,
    analysis: JDAnalysis,
    title: str = "",
    company: str = "",
    source_url: str = "",
) -> JobDescription:
    job = JobDescription(
        user_id=user_id,
        title=(title.strip() or analysis.title or "Untitled job")[:200],
        company=(company.strip() or analysis.company)[:200],
        source_url=source_url[:500],
        text=text,
        analysis=analysis.model_dump(mode="json"),
    )
    session.add(job)
    await session.commit()
    return job


async def delete_job(session: AsyncSession, user_id: uuid.UUID, job_id: uuid.UUID) -> bool:
    job = await get_job(session, user_id, job_id)
    if job is None:
        return False
    # Versions keep existing; they just lose the link.
    await session.execute(
        update(Version)
        .where(Version.user_id == user_id, Version.job_description_id == job_id)
        .values(job_description_id=None)
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        delete(JobDescription).where(JobDescription.id == job_id, JobDescription.user_id == user_id)
    )
    await session.commit()
    return True


def analysis_of(job: JobDescription) -> JDAnalysis | None:
    return JDAnalysis.model_validate(job.analysis) if job.analysis else None
