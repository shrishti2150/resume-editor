"""Chat history and AI-proposed edits, both scoped to one resume of one user."""

import uuid
from datetime import datetime
from typing import Any

from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware
from sqlalchemy import JSON, ForeignKey, ForeignKeyConstraint, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.ownership import UserOwned
from app.models.resume import utcnow


def _same_user_resume_fk(table: str) -> ForeignKeyConstraint:
    # Like version: the row's (resume_id, user_id) must match its resume's, so chat
    # data can never point at another user's resume.
    return ForeignKeyConstraint(
        ["resume_id", "user_id"],
        ["resume.id", "resume.user_id"],
        ondelete="CASCADE",
        name=f"fk_{table}_resume_same_user",
    )


class ChatMessage(UserOwned, Base):
    __tablename__ = "chat_message"
    __table_args__ = (_same_user_resume_fk("chat_message"),)

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    resume_id: Mapped[uuid.UUID] = mapped_column(GUID, index=True)
    role: Mapped[str] = mapped_column(String(16))  # "user" | "assistant"
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=utcnow)


class ChatEdit(UserOwned, Base):
    """One AI-proposed patch. Nothing touches the resume until the user applies it."""

    __tablename__ = "chat_edit"
    __table_args__ = (_same_user_resume_fk("chat_edit"),)

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    resume_id: Mapped[uuid.UUID] = mapped_column(GUID, index=True)
    # A proposed edit comes from either a chat reply or a tailoring run (RE-25).
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID, ForeignKey("chat_message.id", ondelete="CASCADE"), index=True, nullable=True
    )
    tailoring_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID,
        ForeignKey("tailoring.id", ondelete="CASCADE", name="fk_chat_edit_tailoring"),
        index=True,
        nullable=True,
    )
    patch: Mapped[dict[str, Any]] = mapped_column(JSON)  # Any: validated EditPatch dump
    # proposed | applied | rejected | undone | invalid
    status: Mapped[str] = mapped_column(String(16), default="proposed")
    error: Mapped[str] = mapped_column(Text, default="")
    undo: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # Any: UndoRecord
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=utcnow)
