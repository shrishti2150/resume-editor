"""User-scoped storage for pending imports."""

import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.resume import Resume
from app.models.resume_import import ResumeImport
from app.resume import repo
from app.schemas.resume import ResumeDocument, ResumeSettings


async def create_import(
    session: AsyncSession,
    user_id: uuid.UUID,
    filename: str,
    content: ResumeDocument,
    needs_review_section_id: uuid.UUID | None,
) -> ResumeImport:
    item = ResumeImport(
        user_id=user_id,
        filename=filename[:255],
        content=content,
        needs_review_section_id=needs_review_section_id,
    )
    session.add(item)
    await session.commit()
    return item


async def get_import(
    session: AsyncSession, user_id: uuid.UUID, import_id: uuid.UUID
) -> ResumeImport | None:
    result = await session.execute(
        select(ResumeImport).where(ResumeImport.id == import_id, ResumeImport.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def discard_import(session: AsyncSession, user_id: uuid.UUID, import_id: uuid.UUID) -> bool:
    result = await session.execute(
        delete(ResumeImport).where(ResumeImport.id == import_id, ResumeImport.user_id == user_id)
    )
    await session.commit()
    return bool(result.rowcount)  # type: ignore[attr-defined]


async def save_import(
    session: AsyncSession,
    user_id: uuid.UUID,
    import_id: uuid.UUID,
    name: str,
    keep_section_ids: set[uuid.UUID],
) -> Resume | None:
    """Create a resume from the sections the user kept, then drop the pending import.

    A kept "Needs review" section is saved hidden, so it never reaches an export
    until the user has dealt with it.
    """
    item = await get_import(session, user_id, import_id)
    if item is None:
        return None
    doc = item.content
    kept = [s for s in doc.sections if s.id in keep_section_ids]
    content = ResumeDocument(contact=doc.contact, sections=kept)
    hidden = {item.needs_review_section_id} & set(content.section_ids())
    settings = ResumeSettings(hidden_ids={i for i in hidden if i is not None})
    await session.delete(item)
    return await repo.create_resume(session, user_id, name, content=content, settings=settings)
