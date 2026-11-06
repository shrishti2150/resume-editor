"""Auth API: register, login/logout, verify, password reset, Google OAuth, current user."""

from fastapi import APIRouter

from app.auth.users import auth_backend, fastapi_users, google_oauth_client, oauth_backend
from app.config import get_settings
from app.schemas.user import UserCreate, UserRead, UserUpdate


def build_auth_router() -> APIRouter:
    settings = get_settings()
    router = APIRouter()
    router.include_router(
        fastapi_users.get_auth_router(auth_backend, requires_verification=False),
        prefix="/auth",
        tags=["auth"],
    )
    router.include_router(
        fastapi_users.get_register_router(UserRead, UserCreate), prefix="/auth", tags=["auth"]
    )
    router.include_router(fastapi_users.get_verify_router(UserRead), prefix="/auth", tags=["auth"])
    router.include_router(fastapi_users.get_reset_password_router(), prefix="/auth", tags=["auth"])
    router.include_router(
        fastapi_users.get_users_router(UserRead, UserUpdate, requires_verification=False),
        prefix="/users",
        tags=["users"],
    )

    google = google_oauth_client()
    if google is not None:
        router.include_router(
            fastapi_users.get_oauth_router(
                google,
                oauth_backend,
                settings.secret_key.get_secret_value(),
                redirect_url=f"{settings.base_url}/auth/google/callback",
                associate_by_email=True,
                is_verified_by_default=True,
                csrf_token_cookie_secure=settings.cookie_secure,
            ),
            prefix="/auth/google",
            tags=["auth"],
        )
    return router
