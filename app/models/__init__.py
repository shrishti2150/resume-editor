"""ORM models. Import every model module here so Alembic autogenerate sees it."""

from app.db import Base
from app.models.ownership import UserOwned, install_user_scope_guard
from app.models.resume import Resume, Version
from app.models.user import AccessToken, OAuthAccount, User

install_user_scope_guard()

__all__ = ["AccessToken", "Base", "OAuthAccount", "Resume", "User", "UserOwned", "Version"]
