"""ORM models. Import every model module here so Alembic autogenerate sees it."""

from app.db import Base
from app.models.chat import ChatEdit, ChatMessage
from app.models.job import JobDescription
from app.models.linkedin import LinkedInProfile
from app.models.ownership import UserOwned, install_user_scope_guard
from app.models.resume import Resume, Version
from app.models.resume_import import ResumeImport
from app.models.tailoring import Tailoring
from app.models.user import AccessToken, OAuthAccount, User
from app.models.vault import VaultItem

install_user_scope_guard()

__all__ = [
    "AccessToken",
    "Base",
    "ChatEdit",
    "ChatMessage",
    "JobDescription",
    "LinkedInProfile",
    "OAuthAccount",
    "Resume",
    "ResumeImport",
    "Tailoring",
    "User",
    "UserOwned",
    "VaultItem",
    "Version",
]
