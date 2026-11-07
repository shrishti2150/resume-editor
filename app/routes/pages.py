import uuid
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app.auth.users import OptionalUser
from app.config import get_settings
from app.db import AsyncSessionDep
from app.resume import repo

templates = Jinja2Templates(directory="app/templates")
router = APIRouter()


def render(request: Request, name: str, user: Any = None, **ctx: Any) -> HTMLResponse:
    settings = get_settings()
    return templates.TemplateResponse(
        request,
        name,
        {
            "app_name": settings.app_name,
            "google_enabled": settings.google_oauth_enabled,
            "user": user,
            **ctx,
        },
    )


@router.get("/", response_class=HTMLResponse)
async def index(request: Request, user: OptionalUser, session: AsyncSessionDep) -> HTMLResponse:
    if user is None:
        return render(request, "index.html")
    resumes = await repo.list_resumes(session, user.id)
    return render(request, "resumes/dashboard.html", user=user, resumes=resumes)


@router.get("/login", response_class=HTMLResponse, response_model=None)
async def login_page(request: Request, user: OptionalUser) -> Response:
    if user is not None:
        return RedirectResponse("/", status_code=303)
    return render(request, "auth/login.html")


@router.get("/register", response_class=HTMLResponse, response_model=None)
async def register_page(request: Request, user: OptionalUser) -> Response:
    if user is not None:
        return RedirectResponse("/", status_code=303)
    return render(request, "auth/register.html")


@router.get("/forgot-password", response_class=HTMLResponse)
async def forgot_password_page(request: Request) -> HTMLResponse:
    return render(request, "auth/forgot_password.html")


@router.get("/reset-password", response_class=HTMLResponse)
async def reset_password_page(request: Request, token: str = "") -> HTMLResponse:
    return render(request, "auth/reset_password.html", token=token)


@router.get("/verify", response_class=HTMLResponse)
async def verify_page(request: Request, user: OptionalUser, token: str = "") -> HTMLResponse:
    return render(request, "auth/verify.html", user=user, token=token)


def optional_uuid(value: str) -> uuid.UUID | None:
    """Parse an optional ID from a query string; blank or malformed -> None."""
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None
