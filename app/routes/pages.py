from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app.auth.users import OptionalUser
from app.config import get_settings

templates = Jinja2Templates(directory="app/templates")
router = APIRouter()


def _render(request: Request, name: str, user: Any = None, **ctx: Any) -> HTMLResponse:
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
async def index(request: Request, user: OptionalUser) -> HTMLResponse:
    return _render(request, "index.html", user=user)


@router.get("/login", response_class=HTMLResponse, response_model=None)
async def login_page(request: Request, user: OptionalUser) -> Response:
    if user is not None:
        return RedirectResponse("/", status_code=303)
    return _render(request, "auth/login.html")


@router.get("/register", response_class=HTMLResponse, response_model=None)
async def register_page(request: Request, user: OptionalUser) -> Response:
    if user is not None:
        return RedirectResponse("/", status_code=303)
    return _render(request, "auth/register.html")


@router.get("/forgot-password", response_class=HTMLResponse)
async def forgot_password_page(request: Request) -> HTMLResponse:
    return _render(request, "auth/forgot_password.html")


@router.get("/reset-password", response_class=HTMLResponse)
async def reset_password_page(request: Request, token: str = "") -> HTMLResponse:
    return _render(request, "auth/reset_password.html", token=token)


@router.get("/verify", response_class=HTMLResponse)
async def verify_page(request: Request, user: OptionalUser, token: str = "") -> HTMLResponse:
    return _render(request, "auth/verify.html", user=user, token=token)
