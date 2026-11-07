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
from sqlalchemy import (
    ForeignKey,
    ForeignKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    event,
    inspect,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.ownership import UserOwned
from app.models.types import ResumeDocumentJSON, ResumeSettingsJSON
from app.schemas.resume import ResumeDocument, ResumeSettings


def utcnow() -> datetime:
    return datetime.now(UTC)


class Resume(UserOwned, Base):
    __tablename__ = "resume"
    __table_args__ = (
        # Target for version's composite FK: a version can only point at a resume
        # owned by the same user.
        UniqueConstraint("id", "user_id", name="uq_resume_id_user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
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
        primaryjoin="Resume.id == foreign(Version.resume_id)",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Version.created_at.desc()",
    )


class Version(UserOwned, Base):
    __tablename__ = "version"
    __table_args__ = (
        ForeignKeyConstraint(
            ["resume_id", "user_id"],
            ["resume.id", "resume.user_id"],
            ondelete="CASCADE",
            name="fk_version_resume_same_user",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    resume_id: Mapped[uuid.UUID] = mapped_column(GUID, index=True)
    name: Mapped[str] = mapped_column(String(100))
    note: Mapped[str] = mapped_column(Text, default="")
    content: Mapped[ResumeDocument] = mapped_column(ResumeDocumentJSON())
    settings: Mapped[ResumeSettings] = mapped_column(ResumeSettingsJSON())
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=utcnow)
    # The job description this version was tailored to / saved for (RE-23).
    job_description_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID,
        ForeignKey("job_description.id", ondelete="SET NULL", name="fk_version_job_description"),
        nullable=True,
        index=True,
    )

    resume: Mapped[Resume] = relationship(
        back_populates="versions", primaryjoin="Resume.id == foreign(Version.resume_id)"
    )


class ImmutableVersionError(Exception):
    pass


# A version's snapshot is frozen; only its label (name, note) may be edited.
VERSION_MUTABLE_FIELDS = frozenset({"name", "note"})


@event.listens_for(Version, "before_update")
def _versions_are_immutable(_mapper: Any, _conn: Any, target: Version) -> None:
    # Any: SQLAlchemy event hook arguments are untyped.
    state = inspect(target)
    changed = {
        attr.key for attr in state.attrs if attr.history.has_changes()
    } - VERSION_MUTABLE_FIELDS
    if changed:
        raise ImmutableVersionError(
            f"version {target.id} is immutable (tried to change {sorted(changed)})"
        )
