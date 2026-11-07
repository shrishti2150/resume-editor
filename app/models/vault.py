"""Career vault: facts about the user's career that aren't (yet) in a resume.

Vault items are user-provided facts the AI may draw on (CLAUDE.md AI rule 1: content
may only come from the resume, the vault, LinkedIn data, or what the user typed).
"""

import uuid
from datetime import datetime

from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware
from sqlalchemy import JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.ownership import UserOwned
from app.models.resume import utcnow


class VaultItem(UserOwned, Base):
    __tablename__ = "vault_item"

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(20))  # achievement | project | metric | skill | other
    title: Mapped[str] = mapped_column(String(200))
    notes: Mapped[str] = mapped_column(Text, default="")
    start_date: Mapped[str | None] = mapped_column(String(7), nullable=True)  # YYYY or YYYY-MM
    end_date: Mapped[str | None] = mapped_column(String(7), nullable=True)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMPAware(timezone=True), default=utcnow, onupdate=utcnow
    )
