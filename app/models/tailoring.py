"""A tailoring run (RE-25): one resume tailored to one job description.

The AI's plan and proposed patches are stored for review (patches as ChatEdit rows with
``tailoring_id`` set). Nothing changes the draft until the user applies edits; saving
creates a new version linked to the job description.
"""

import uuid
from datetime import datetime
from typing import Any

from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware
from sqlalchemy import JSON, ForeignKey, ForeignKeyConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.ownership import UserOwned
from app.models.resume import utcnow


class Tailoring(UserOwned, Base):
    __tablename__ = "tailoring"
    __table_args__ = (
        ForeignKeyConstraint(
            ["resume_id", "user_id"],
            ["resume.id", "resume.user_id"],
            ondelete="CASCADE",
            name="fk_tailoring_resume_same_user",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    resume_id: Mapped[uuid.UUID] = mapped_column(GUID, index=True)
    job_description_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID, ForeignKey("job_description.id", ondelete="SET NULL"), nullable=True
    )
    job_title: Mapped[str] = mapped_column(String(200), default="")
    # Any: list of {"target_id", "summary"} / list of strings
    plan: Mapped[list[Any]] = mapped_column(JSON, default=list)
    gaps: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="review")  # review | saved
    snapshot_version_id: Mapped[uuid.UUID | None] = mapped_column(GUID, nullable=True)
    saved_version_id: Mapped[uuid.UUID | None] = mapped_column(GUID, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=utcnow)
