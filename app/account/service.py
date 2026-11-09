"""RE-38: export everything a user owns, and delete an account with all of its data.

Both work off the ``UserOwned`` registry rather than a hand-kept list, so a new table
is exported and deleted automatically (``tests/test_account.py`` checks this).
"""

import json
import uuid
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import class_mapper as sa_mapper

from app.db import Base
from app.models.user import User

EXPORT_FORMAT_VERSION = 1


def owned_models() -> list[type[Any]]:
    """Every ``UserOwned`` model, sorted by table name (stable export order)."""
    models = [m.class_ for m in Base.registry.mappers if getattr(m.class_, "__user_owned__", False)]
    return sorted(models, key=lambda cls: str(cls.__tablename__))


def _jsonable(value: Any) -> Any:  # Any: arbitrary column values
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (set, frozenset)):
        return sorted(_jsonable(v) for v in value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _row(obj: object) -> dict[str, Any]:
    columns = sa_mapper(type(obj)).column_attrs
    return {c.key: _jsonable(getattr(obj, c.key)) for c in columns}


async def export_all(session: AsyncSession, user: User) -> dict[str, Any]:
    """All of ``user``'s data as JSON-safe dicts. Secrets (password hash, session and
    OAuth tokens) are left out."""
    tables: dict[str, list[dict[str, Any]]] = {}
    for model in owned_models():
        pk = sa_mapper(model).primary_key
        result = await session.execute(select(model).where(model.user_id == user.id).order_by(*pk))
        tables[model.__tablename__] = [_row(obj) for obj in result.scalars()]
    return {
        "format_version": EXPORT_FORMAT_VERSION,
        "exported_at": datetime.now().astimezone().isoformat(),
        "account": {
            "id": str(user.id),
            "email": user.email,
            "is_verified": user.is_verified,
            "linked_logins": [
                {"provider": a.oauth_name, "account_email": a.account_email}
                for a in user.oauth_accounts
            ],
        },
        "data": tables,
    }


def export_json(data: dict[str, Any]) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


async def delete_account(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Delete the user row; every user-owned row, session token and linked login goes
    with it through ``ON DELETE CASCADE`` (foreign keys are enforced on every
    connection, see ``app/db.py``)."""
    await session.execute(delete(User).where(User.__table__.c.id == user_id))
    await session.commit()
