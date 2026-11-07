"""User-scoped data access for resumes and versions.

Every function takes the owner's ``user_id`` and filters on it. Looking up another
user's resume behaves exactly like looking up one that doesn't exist (None / 404),
so IDs can't be probed.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.resume import Resume, Version
from app.resume import edit
from app.schemas.resume import ResumeDocument, ResumeSettings


@dataclass(frozen=True)
class ResumeSummary:
    id: uuid.UUID
    name: str
    updated_at: datetime
    latest_version_name: str | None


async def list_resumes(session: AsyncSession, user_id: uuid.UUID) -> list[ResumeSummary]:
    """User's resumes, most recently edited first, with their latest version's name."""
    latest = aliased(Version)
    latest_name = (
        select(latest.name)
        .where(latest.resume_id == Resume.id, latest.user_id == user_id)
        .order_by(latest.created_at.desc())
        .limit(1)
        .scalar_subquery()
    )
    rows = await session.execute(
        select(Resume.id, Resume.name, Resume.updated_at, latest_name)
        .where(Resume.user_id == user_id)
        .order_by(Resume.updated_at.desc())
    )
    return [ResumeSummary(*row) for row in rows.all()]


async def get_resume(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID
) -> Resume | None:
    result = await session.execute(
        select(Resume).where(Resume.id == resume_id, Resume.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def _snapshot(
    session: AsyncSession,
    resume: Resume,
    name: str,
    note: str = "",
    job_description_id: uuid.UUID | None = None,
) -> Version:
    version = Version(
        user_id=resume.user_id,
        resume_id=resume.id,
        name=name,
        note=note,
        job_description_id=job_description_id,
        content=resume.content,
        settings=resume.settings,
    )
    session.add(version)
    await session.flush()
    resume.current_version_id = version.id
    return version


async def create_resume(
    session: AsyncSession,
    user_id: uuid.UUID,
    name: str,
    content: ResumeDocument | None = None,
    settings: ResumeSettings | None = None,
) -> Resume:
    """Create a resume and its first version snapshot."""
    resume = Resume(
        user_id=user_id,
        name=name,
        content=content or ResumeDocument(),
        settings=settings or ResumeSettings(),
    )
    session.add(resume)
    await session.flush()
    await _snapshot(session, resume, "Original")
    await session.commit()
    return resume


async def rename_resume(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, name: str
) -> Resume | None:
    resume = await get_resume(session, user_id, resume_id)
    if resume is None:
        return None
    resume.name = name
    await session.commit()
    return resume


async def duplicate_resume(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, name: str
) -> Resume | None:
    """Copy the current draft into a new resume (version history is not copied)."""
    source = await get_resume(session, user_id, resume_id)
    if source is None:
        return None
    return await create_resume(
        session,
        user_id,
        name,
        content=source.content.model_copy(deep=True),
        settings=source.settings.model_copy(deep=True),
    )


async def delete_resume(session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID) -> bool:
    """Delete a resume and all of its versions. Returns False if not found / not owned."""
    resume = await get_resume(session, user_id, resume_id)
    if resume is None:
        return False
    resume.current_version_id = None
    await session.flush()
    await session.execute(
        delete(Version).where(Version.resume_id == resume_id, Version.user_id == user_id)
    )
    await session.execute(delete(Resume).where(Resume.id == resume_id, Resume.user_id == user_id))
    await session.commit()
    return True


def prune_settings(settings: ResumeSettings, doc: ResumeDocument) -> ResumeSettings:
    """Drop settings references to sections/entries that no longer exist."""
    section_ids = set(doc.section_ids())
    entry_ids = {e.id for s in doc.sections for e in getattr(s, "entries", [])}
    return settings.model_copy(
        update={
            "section_order": [i for i in settings.section_order if i in section_ids],
            "hidden_ids": settings.hidden_ids & (section_ids | entry_ids),
            "locked_section_ids": settings.locked_section_ids & section_ids,
        }
    )


async def save_content(
    session: AsyncSession,
    user_id: uuid.UUID,
    resume_id: uuid.UUID,
    transform: Callable[[ResumeDocument], ResumeDocument],
) -> Resume | None:
    """Apply a pure edit to the resume's draft and save it.

    ``transform`` may raise (EditError / ValidationError); nothing is saved then.
    Returns None if the resume doesn't exist or isn't the user's.
    """
    resume = await get_resume(session, user_id, resume_id)
    if resume is None:
        return None
    new_content = transform(resume.content)
    resume.content = new_content
    resume.settings = prune_settings(resume.settings, new_content)
    await session.commit()
    return resume


async def set_template(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, template: str
) -> Resume | None:
    """Change only the presentation template; content is untouched."""
    resume = await get_resume(session, user_id, resume_id)
    if resume is None:
        return None
    resume.settings = resume.settings.model_copy(update={"template": template})
    await session.commit()
    return resume


VERSION_NAME_MAX = 100
VERSION_NOTE_MAX = 1000


async def save_version(
    session: AsyncSession,
    user_id: uuid.UUID,
    resume_id: uuid.UUID,
    name: str,
    note: str = "",
    job_description_id: uuid.UUID | None = None,
) -> Version | None:
    """Freeze the current draft as a named, immutable version and make it current.

    ``job_description_id`` must already be checked to belong to ``user_id``.
    """
    resume = await get_resume(session, user_id, resume_id)
    if resume is None:
        return None
    version = await _snapshot(
        session, resume, name[:VERSION_NAME_MAX], note[:VERSION_NOTE_MAX], job_description_id
    )
    await session.commit()
    return version


async def snapshot_before_ai(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, purpose: str
) -> Version | None:
    """Auto-snapshot taken before any AI tailoring, so the pre-AI draft can always be restored."""
    return await save_version(
        session,
        user_id,
        resume_id,
        f"Before {purpose}"[:VERSION_NAME_MAX],
        note="Automatic snapshot",
    )


async def list_versions(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID
) -> list[Version]:
    result = await session.execute(
        select(Version)
        .where(Version.user_id == user_id, Version.resume_id == resume_id)
        .order_by(Version.created_at.desc(), Version.id)
    )
    return list(result.scalars())


async def get_version(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, version_id: uuid.UUID
) -> Version | None:
    result = await session.execute(
        select(Version).where(
            Version.id == version_id, Version.user_id == user_id, Version.resume_id == resume_id
        )
    )
    return result.scalar_one_or_none()


async def rename_version(
    session: AsyncSession,
    user_id: uuid.UUID,
    resume_id: uuid.UUID,
    version_id: uuid.UUID,
    name: str,
    note: str,
) -> Version | None:
    """Only the label changes; the snapshot itself stays frozen."""
    version = await get_version(session, user_id, resume_id, version_id)
    if version is None:
        return None
    version.name, version.note = name[:VERSION_NAME_MAX], note[:VERSION_NOTE_MAX]
    await session.commit()
    return version


async def delete_version(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, version_id: uuid.UUID
) -> bool:
    version = await get_version(session, user_id, resume_id, version_id)
    if version is None:
        return False
    resume = await get_resume(session, user_id, resume_id)
    if resume is not None and resume.current_version_id == version_id:
        resume.current_version_id = None
        await session.flush()
    await session.execute(
        delete(Version).where(Version.id == version_id, Version.user_id == user_id)
    )
    await session.commit()
    return True


async def restore_version(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, version_id: uuid.UUID
) -> tuple[Resume, Version] | None:
    """Make an old version current again without losing anything.

    If the draft has changes not captured in its current version, those are saved
    first ("Draft before restoring ..."). Then the old version's content is copied
    into the draft and recorded as a new current version ("Restored: ...").
    """
    resume = await get_resume(session, user_id, resume_id)
    source = await get_version(session, user_id, resume_id, version_id)
    if resume is None or source is None:
        return None
    current = (
        await get_version(session, user_id, resume_id, resume.current_version_id)
        if resume.current_version_id
        else None
    )
    draft_saved = current is not None and (
        current.content == resume.content and current.settings == resume.settings
    )
    if not draft_saved:
        await _snapshot(
            session,
            resume,
            f"Draft before restoring “{source.name}”"[:VERSION_NAME_MAX],
            "Automatic snapshot",
        )
    resume.content = source.content.model_copy(deep=True)
    resume.settings = source.settings.model_copy(deep=True)
    await session.flush()
    restored = await _snapshot(session, resume, f"Restored: {source.name}"[:VERSION_NAME_MAX])
    await session.commit()
    return resume, restored


async def toggle_lock(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, section_id: uuid.UUID
) -> bool | None:
    """Lock/unlock a section for AI edits (RE-27). Returns the new locked state."""
    resume = await get_resume(session, user_id, resume_id)
    if resume is None or section_id not in set(resume.content.section_ids()):
        return None
    locked = set(resume.settings.locked_section_ids)
    now_locked = section_id not in locked
    locked = locked | {section_id} if now_locked else locked - {section_id}
    resume.settings = resume.settings.model_copy(update={"locked_section_ids": locked})
    await session.commit()
    return now_locked


# --- RE-28: visible sections / entries and section order ------------------------------


def hideable_ids(doc: ResumeDocument) -> set[uuid.UUID]:
    """Sections and entries can be hidden; contact, links and bullets can't."""
    return set(doc.section_ids()) | {e.id for s in doc.sections for e in getattr(s, "entries", [])}


async def toggle_hidden(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, node_id: uuid.UUID
) -> Resume | None:
    """Show/hide a section or entry. Content is never touched: hidden items stay in the
    data (and in versions), they just aren't rendered, exported or matched."""
    resume = await get_resume(session, user_id, resume_id)
    if resume is None or node_id not in hideable_ids(resume.content):
        return None
    hidden = set(resume.settings.hidden_ids)
    hidden = hidden - {node_id} if node_id in hidden else hidden | {node_id}
    resume.settings = resume.settings.model_copy(update={"hidden_ids": hidden})
    await session.commit()
    return resume


async def reorder_sections(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, order: list[uuid.UUID]
) -> Resume | None:
    """Store a new section order. Raises EditError if ``order`` isn't every section once.

    The order is written into the content itself (so version compare shows it), and any
    older settings-level ``section_order`` override is cleared so there's one order.
    """
    resume = await get_resume(session, user_id, resume_id)
    if resume is None:
        return None
    resume.content = edit.reorder_sections(resume.content, order)
    resume.settings = resume.settings.model_copy(update={"section_order": []})
    await session.commit()
    return resume
