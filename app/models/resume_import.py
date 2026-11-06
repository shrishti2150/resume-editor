"""A parsed upload waiting for the user to review it. Becomes a Resume on save.

The uploaded file and its extracted text are never stored, only the parsed result.
"""

import uuid
from datetime import datetime

from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware
from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.ownership import UserOwned
from app.models.resume import utcnow
from app.models.types import ResumeDocumentJSON
from app.schemas.resume import ResumeDocument


class ResumeImport(UserOwned, Base):
    __tablename__ = "resume_import"

    id: Mapped[uuid.UUID] = mapped_column(GUID, primary_key=True, default=uuid.uuid4)
    filename: Mapped[str] = mapped_column(String(255))
    content: Mapped[ResumeDocument] = mapped_column(ResumeDocumentJSON())
    needs_review_section_id: Mapped[uuid.UUID | None] = mapped_column(GUID, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPAware(timezone=True), default=utcnow)
