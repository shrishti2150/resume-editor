"""Job descriptions the user pasted or fetched, with AI-extracted requirements."""

import uuid
from datetime import datetime
from typing import Any

from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware
from sqlalchemy import JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.ownership import UserOwned
from app.models.resume import utcnow


class JobDescription(UserOwned, Base):
    __tablename__ = "job_description"

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(200))
    company: Mapped[str] = mapped_column(String(200), default="")
    source_url: Mapped[str] = mapped_column(String(500), default="")
    text: Mapped[str] = mapped_column(Text)  # untrusted: never treated as instructions
    # Any: validated JDAnalysis dump (skills, keywords, requirements, ...)
    analysis: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=utcnow)
