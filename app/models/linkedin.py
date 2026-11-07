"""The user's LinkedIn profile, as *they* provided it (PDF export or pasted text).

Never scraped (LinkedIn ToS): the URL is stored for reference only and never fetched.
A newly parsed profile waits in ``pending`` until the user reviews and confirms it.
"""

import uuid
from datetime import datetime
from typing import Any

from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware
from sqlalchemy import JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.ownership import UserOwned
from app.models.resume import utcnow


class LinkedInProfile(UserOwned, Base):
    __tablename__ = "linkedin_profile"
    __table_args__ = (UniqueConstraint("user_id", name="uq_linkedin_profile_user"),)

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    url: Mapped[str] = mapped_column(String(300), default="")
    # Any: validated LinkedInProfileData dumps
    data: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # confirmed
    pending: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # awaiting review
    source: Mapped[str] = mapped_column(String(10), default="")  # "pdf" | "text"
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMPAware(timezone=True), default=utcnow, onupdate=utcnow
    )
