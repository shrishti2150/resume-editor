"""FastAPI Users wiring: user manager, session backend, current-user dependencies."""

import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request, Response, status
from fastapi.responses import RedirectResponse
from fastapi_users import BaseUserManager, FastAPIUsers, UUIDIDMixin
from fastapi_users.authentication import AuthenticationBackend, CookieTransport
from fastapi_users.authentication.strategy.db import AccessTokenDatabase, DatabaseStrategy
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from fastapi_users_db_sqlalchemy.access_token import SQLAlchemyAccessTokenDatabase
from httpx_oauth.clients.google import GoogleOAuth2

from app.auth.email import EmailMessage, EmailSender, get_email_sender
from app.config import get_settings
from app.db import AsyncSessionDep
from app.models.user import AccessToken, OAuthAccount, User

logger = logging.getLogger(__name__)
settings = get_settings()
SESSION_COOKIE = "re_session"


class UserManager(UUIDIDMixin, BaseUserManager[User, uuid.UUID]):
    def __init__(
        self, user_db: SQLAlchemyUserDatabase[User, uuid.UUID], sender: EmailSender
    ) -> None:
        super().__init__(user_db)
        self.sender = sender
        secret = settings.secret_key.get_secret_value()
        self.reset_password_token_secret = secret
        self.verification_token_secret = secret

    async def on_after_register(self, user: User, request: Request | None = None) -> None:
        logger.info("user registered id=%s", user.id)
        if not user.is_verified:
            await self.request_verify(user, request)

    async def on_after_request_verify(
        self, user: User, token: str, request: Request | None = None
    ) -> None:
        link = f"{settings.base_url}/verify?token={token}"
        await self.sender.send(
            EmailMessage(
                user_id=user.id,
                to=user.email,
                subject="Verify your email",
                body=f"Confirm your email address for Resume Editor:\n{link}",
            )
        )

    async def on_after_forgot_password(
        self, user: User, token: str, request: Request | None = None
    ) -> None:
        link = f"{settings.base_url}/reset-password?token={token}"
        await self.sender.send(
            EmailMessage(
                user_id=user.id,
                to=user.email,
                subject="Reset your password",
                body=f"Reset your Resume Editor password:\n{link}\n\n"
                "If you did not ask for this, ignore this email.",
            )
        )

    async def on_after_reset_password(self, user: User, request: Request | None = None) -> None:
        logger.info("password reset id=%s", user.id)


async def get_user_db(
    session: AsyncSessionDep,
) -> AsyncIterator[SQLAlchemyUserDatabase[User, uuid.UUID]]:
    yield SQLAlchemyUserDatabase(session, User, OAuthAccount)


async def get_access_token_db(
    session: AsyncSessionDep,
) -> AsyncIterator[SQLAlchemyAccessTokenDatabase[AccessToken]]:
    yield SQLAlchemyAccessTokenDatabase(session, AccessToken)


async def get_user_manager(
    user_db: Annotated[SQLAlchemyUserDatabase[User, uuid.UUID], Depends(get_user_db)],
    sender: Annotated[EmailSender, Depends(get_email_sender)],
) -> AsyncIterator[UserManager]:
    yield UserManager(user_db, sender)


def get_database_strategy(
    access_token_db: Annotated[AccessTokenDatabase[AccessToken], Depends(get_access_token_db)],
) -> DatabaseStrategy[User, uuid.UUID, AccessToken]:
    # Tokens live in the DB: they expire after the lifetime, and logout deletes them.
    return DatabaseStrategy(access_token_db, lifetime_seconds=settings.session_lifetime_seconds)


class RedirectCookieTransport(CookieTransport):
    """Cookie transport that redirects home after login (for browser OAuth callbacks)."""

    async def get_login_response(self, token: str) -> Response:
        response = RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
        return self._set_login_cookie(response, token)


def _cookie_transport[T: CookieTransport](cls: type[T]) -> T:
    return cls(
        cookie_name=SESSION_COOKIE,
        cookie_max_age=settings.session_lifetime_seconds,
        cookie_secure=settings.cookie_secure,
    )


auth_backend = AuthenticationBackend[User, uuid.UUID](
    name="cookie",
    transport=_cookie_transport(CookieTransport),
    get_strategy=get_database_strategy,
)
oauth_backend = AuthenticationBackend[User, uuid.UUID](
    name="oauth-cookie",
    transport=_cookie_transport(RedirectCookieTransport),
    get_strategy=get_database_strategy,
)

fastapi_users = FastAPIUsers[User, uuid.UUID](get_user_manager, [auth_backend, oauth_backend])

current_user = fastapi_users.current_user(active=True)
current_user_optional = fastapi_users.current_user(active=True, optional=True)

CurrentUser = Annotated[User, Depends(current_user)]
OptionalUser = Annotated[User | None, Depends(current_user_optional)]


def google_oauth_client() -> GoogleOAuth2 | None:
    """Google client, or None when credentials aren't configured."""
    if settings.google_client_id is None or settings.google_client_secret is None:
        return None
    return GoogleOAuth2(settings.google_client_id, settings.google_client_secret.get_secret_value())
