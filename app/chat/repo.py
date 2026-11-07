"""User-scoped storage for chat messages and proposed edits.

Applying, rejecting and undoing edits each run in one short transaction; the AI call
itself never happens inside a transaction (CLAUDE.md: SQLite is single-writer).
"""

import uuid
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chat import ChatEdit, ChatMessage
from app.models.resume import Resume
from app.resume import repo as resumes
from app.resume.patch import EditPatch, PatchError, apply_patch, undo_patch, validate_patch


async def list_messages(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID
) -> list[ChatMessage]:
    result = await session.execute(
        select(ChatMessage)
        .where(ChatMessage.user_id == user_id, ChatMessage.resume_id == resume_id)
        .order_by(ChatMessage.created_at, ChatMessage.id)
    )
    return list(result.scalars())


async def edits_by_message(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID
) -> dict[uuid.UUID, list[ChatEdit]]:
    result = await session.execute(
        select(ChatEdit)
        .where(ChatEdit.user_id == user_id, ChatEdit.resume_id == resume_id)
        .order_by(ChatEdit.created_at, ChatEdit.id)
    )
    grouped: dict[uuid.UUID, list[ChatEdit]] = defaultdict(list)
    for item in result.scalars():
        if item.message_id is not None:  # tailoring edits aren't part of the chat
            grouped[item.message_id].append(item)
    return grouped


async def add_message(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, role: str, content: str
) -> ChatMessage:
    message = ChatMessage(user_id=user_id, resume_id=resume_id, role=role, content=content)
    session.add(message)
    await session.commit()
    return message


async def add_edits(
    session: AsyncSession,
    user_id: uuid.UUID,
    resume: Resume,
    message_id: uuid.UUID | None,
    patches: list[EditPatch],
    vault_titles: dict[uuid.UUID, str] | None = None,
    tailoring_id: uuid.UUID | None = None,
) -> list[ChatEdit]:
    """Store proposed patches, marking any that don't apply to the current resume.

    ``vault_titles`` maps the user's own vault item IDs to titles. A patch claiming a
    vault source keeps the label only if the ID is one of them; the title always comes
    from the vault, never from the model.
    """
    vault_titles = vault_titles or {}
    items = []
    for patch in patches:
        if patch.vault_item_id is not None and patch.vault_item_id in vault_titles:
            patch = patch.model_copy(update={"vault_item_title": vault_titles[patch.vault_item_id]})
        else:
            patch = patch.model_copy(update={"vault_item_id": None, "vault_item_title": ""})
        error = validate_patch(resume.content, resume.settings, patch)
        items.append(
            ChatEdit(
                user_id=user_id,
                resume_id=resume.id,
                message_id=message_id,
                tailoring_id=tailoring_id,
                patch=patch.model_dump(mode="json"),
                status="invalid" if error else "proposed",
                error=error,
            )
        )
    session.add_all(items)
    await session.commit()
    return items


async def get_edit(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, edit_id: uuid.UUID
) -> ChatEdit | None:
    result = await session.execute(
        select(ChatEdit).where(
            ChatEdit.id == edit_id, ChatEdit.user_id == user_id, ChatEdit.resume_id == resume_id
        )
    )
    return result.scalar_one_or_none()


class EditStateError(ValueError):
    """The edit isn't in a state that allows this action."""


async def apply_edit(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, edit_id: uuid.UUID
) -> tuple[ChatEdit, Resume] | None:
    """Apply a proposed edit to the draft. Raises PatchError / EditStateError."""
    resume = await resumes.get_resume(session, user_id, resume_id)
    item = await get_edit(session, user_id, resume_id, edit_id)
    if resume is None or item is None:
        return None
    if item.status not in ("proposed", "undone"):
        raise EditStateError("This edit has already been handled.")
    patch = EditPatch.model_validate(item.patch)
    try:
        new_doc, undo = apply_patch(resume.content, resume.settings, patch)
    except PatchError as exc:
        item.status, item.error = "invalid", str(exc)
        await session.commit()
        raise
    resume.content = new_doc
    resume.settings = resumes.prune_settings(resume.settings, new_doc)
    item.status, item.error, item.undo = "applied", "", undo
    await session.commit()
    return item, resume


async def reject_edit(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, edit_id: uuid.UUID
) -> ChatEdit | None:
    item = await get_edit(session, user_id, resume_id, edit_id)
    if item is None:
        return None
    if item.status not in ("proposed", "invalid"):
        raise EditStateError("Only pending edits can be rejected.")
    item.status = "rejected"
    await session.commit()
    return item


async def undo_edit(
    session: AsyncSession, user_id: uuid.UUID, resume_id: uuid.UUID, edit_id: uuid.UUID
) -> tuple[ChatEdit, Resume] | None:
    """Reverse an applied edit. Raises PatchError (changed since) / EditStateError."""
    resume = await resumes.get_resume(session, user_id, resume_id)
    item = await get_edit(session, user_id, resume_id, edit_id)
    if resume is None or item is None:
        return None
    if item.status != "applied" or item.undo is None:
        raise EditStateError("Only applied edits can be undone.")
    new_doc = undo_patch(resume.content, item.undo)
    resume.content = new_doc
    resume.settings = resumes.prune_settings(resume.settings, new_doc)
    item.status = "undone"
    await session.commit()
    return item, resume
