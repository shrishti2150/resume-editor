"""Resumes and their immutable version snapshots.

A ``Resume`` holds the user's working draft (``content`` + ``settings``). A
``Version`` is an immutable, named snapshot of a draft; ``current_version_id``
points at the version the draft was last saved as / restored from.

Both tables carry ``user_id`` so every query can filter by owner directly.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware
from sqlalchemy import ForeignKey, String, Text, event
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.types import ResumeDocumentJSON, ResumeSettingsJSON
from app.schemas.resume import ResumeDocument, ResumeSettings


def utcnow() -> datetime:
    return datetime.now(UTC)


class Resume(Base):
    __tablename__ = "resume"

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    content: Mapped[ResumeDocument] = mapped_column(ResumeDocumentJSON())
    settings: Mapped[ResumeSettings] = mapped_column(ResumeSettingsJSON())
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID,
        ForeignKey(
            "version.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_resume_current_version_id_version",
        ),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMPAware(timezone=True), default=utcnow, onupdate=utcnow
    )

    versions: Mapped[list["Version"]] = relationship(
        back_populates="resume",
        foreign_keys="Version.resume_id",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Version.created_at.desc()",
    )


class Version(Base):
    __tablename__ = "version"

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    resume_id: Mapped[uuid.UUID] = mapped_column(
        GUID, ForeignKey("resume.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    note: Mapped[str] = mapped_column(Text, default="")
    content: Mapped[ResumeDocument] = mapped_column(ResumeDocumentJSON())
    settings: Mapped[ResumeSettings] = mapped_column(ResumeSettingsJSON())
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=utcnow)
    # job_description_id arrives with the JobDescription model (RE-23).

    resume: Mapped[Resume] = relationship(back_populates="versions", foreign_keys=[resume_id])


class ImmutableVersionError(Exception):
    pass


@event.listens_for(Version, "before_update")
def _versions_are_immutable(_mapper: Any, _conn: Any, target: Version) -> None:
    # Any: SQLAlchemy event hook arguments are untyped.
    raise ImmutableVersionError(f"version {target.id} is immutable")
