"""RE-38: account page (export all data, delete account) and the privacy policy."""

import logging
from datetime import date
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.account import service
from app.auth.users import SESSION_COOKIE, CurrentUser, OptionalUser, UserManager, get_user_manager
from app.config import get_settings
from app.db import AsyncSessionDep
from app.routes.pages import render

router = APIRouter()
log = logging.getLogger(__name__)
CONFIRM_MAX = 320


def _password_required(user: CurrentUser) -> bool:
    """Accounts created through Google never chose a password; email retyping is enough."""
    return not user.oauth_accounts


@router.get("/account", response_class=HTMLResponse)
async def account_page(request: Request, user: CurrentUser) -> HTMLResponse:
    return render(
        request, "account/account.html", user=user, password_required=_password_required(user)
    )


@router.get("/account/export.json")
async def export_data(user: CurrentUser, session: AsyncSessionDep) -> Response:
    data = await service.export_all(session, user)
    await session.commit()  # end the read transaction
    log.info("data export user=%s", user.id)
    name = f"resume-editor-data-{date.today().isoformat()}.json"
    return Response(
        service.export_json(data),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/account/delete", response_model=None)
async def delete_account(
    request: Request,
    user: CurrentUser,
    session: AsyncSessionDep,
    manager: Annotated[UserManager, Depends(get_user_manager)],
    confirm_email: Annotated[str, Form(max_length=CONFIRM_MAX)] = "",
    password: Annotated[str, Form(max_length=1024)] = "",
) -> Response:
    error = ""
    if confirm_email.strip().lower() != user.email.lower():
        error = "Type your email address exactly to confirm."
    elif _password_required(user):
        ok, _ = manager.password_helper.verify_and_update(password, user.hashed_password)
        if not ok:
            error = "That password is wrong."
    if error:
        page = render(
            request,
            "account/account.html",
            user=user,
            password_required=_password_required(user),
            delete_error=error,
        )
        page.status_code = status.HTTP_400_BAD_REQUEST
        return page
    user_id = user.id
    await service.delete_account(session, user_id)
    log.info("account deleted user=%s", user_id)
    response = RedirectResponse("/account-deleted", status.HTTP_303_SEE_OTHER)
    response.delete_cookie(SESSION_COOKIE)
    return response


@router.get("/account-deleted", response_class=HTMLResponse)
async def account_deleted(request: Request) -> HTMLResponse:
    return render(request, "account/deleted.html")


@router.get("/privacy", response_class=HTMLResponse)
async def privacy(request: Request, user: OptionalUser) -> HTMLResponse:
    settings = get_settings()
    gateway = (
        urlsplit(settings.anthropic_base_url).hostname if settings.anthropic_base_url else None
    )
    return render(request, "account/privacy.html", user=user, ai_gateway=gateway)
