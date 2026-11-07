"""User-scoped vault storage and search."""

import uuid
from collections import Counter

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.vault import VaultItem
from app.schemas.vault import VaultItemIn


async def all_items(session: AsyncSession, user_id: uuid.UUID) -> list[VaultItem]:
    result = await session.execute(
        select(VaultItem)
        .where(VaultItem.user_id == user_id)
        .order_by(VaultItem.updated_at.desc(), VaultItem.id)
    )
    return list(result.scalars())


def matches(item: VaultItem, q: str = "", tag: str = "", kind: str = "") -> bool:
    """Case-insensitive search over title, notes and tags, plus exact tag/kind filters."""
    if kind and item.kind != kind:
        return False
    if tag and tag.lower() not in item.tags:
        return False
    if q:
        haystack = " ".join([item.title, item.notes, *item.tags]).lower()
        return all(word in haystack for word in q.lower().split())
    return True


async def search(
    session: AsyncSession, user_id: uuid.UUID, q: str = "", tag: str = "", kind: str = ""
) -> list[VaultItem]:
    # Filtering happens in Python: a user's vault is small, and this keeps the JSON tag
    # filter portable across SQLite and Postgres.
    return [i for i in await all_items(session, user_id) if matches(i, q, tag, kind)]


def tag_counts(items: list[VaultItem]) -> list[tuple[str, int]]:
    counts = Counter(tag for item in items for tag in item.tags)
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


async def get_item(
    session: AsyncSession, user_id: uuid.UUID, item_id: uuid.UUID
) -> VaultItem | None:
    result = await session.execute(
        select(VaultItem).where(VaultItem.id == item_id, VaultItem.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def create_item(session: AsyncSession, user_id: uuid.UUID, data: VaultItemIn) -> VaultItem:
    item = VaultItem(user_id=user_id, **data.model_dump())
    session.add(item)
    await session.commit()
    return item


async def update_item(
    session: AsyncSession, user_id: uuid.UUID, item_id: uuid.UUID, data: VaultItemIn
) -> VaultItem | None:
    item = await get_item(session, user_id, item_id)
    if item is None:
        return None
    for key, value in data.model_dump().items():
        setattr(item, key, value)
    await session.commit()
    return item


async def delete_item(session: AsyncSession, user_id: uuid.UUID, item_id: uuid.UUID) -> bool:
    result = await session.execute(
        delete(VaultItem).where(VaultItem.id == item_id, VaultItem.user_id == user_id)
    )
    await session.commit()
    return bool(result.rowcount)  # type: ignore[attr-defined]
