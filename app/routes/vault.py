"""Career vault pages: list / search / filter, add, edit, delete. User-scoped."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError

from app.auth.users import CurrentUser
from app.db import AsyncSessionDep
from app.routes.pages import render
from app.schemas.vault import VAULT_KINDS, VaultItemIn
from app.vault import repo as vault

router = APIRouter(prefix="/vault")

_LABELS = {
    "title": "Title",
    "notes": "Notes",
    "start_date": "Start",
    "end_date": "End",
    "tags": "Tags",
    "kind": "Type",
}


def _message(exc: ValidationError) -> str:
    err = exc.errors()[0]
    field = str(err["loc"][0]) if err["loc"] else ""
    label = _LABELS.get(field, "")
    if err["type"] == "string_pattern_mismatch":
        return f"{label}: use YYYY or YYYY-MM"
    if err["type"] == "string_too_short":
        return f"{label}: can't be empty"
    if err["type"] == "string_too_long":
        return f"{label}: is too long"
    msg = str(err["msg"]).removeprefix("Value error, ")
    return f"{label}: {msg}" if label else msg[:1].upper() + msg[1:]


async def _page(
    request: Request,
    user: Any,
    session: AsyncSessionDep,
    q: str = "",
    tag: str = "",
    kind: str = "",
    error: str = "",
    error_item: str = "",
    form: dict[str, str] | None = None,
    code: int = 200,
) -> HTMLResponse:
    everything = await vault.all_items(session, user.id)
    items = [i for i in everything if vault.matches(i, q, tag, kind)]
    page = render(
        request,
        "vault/list.html",
        user=user,
        items=items,
        total=len(everything),
        tags=vault.tag_counts(everything),
        kinds=VAULT_KINDS,
        q=q,
        tag=tag,
        kind=kind,
        error=error,
        error_item=error_item,
        form=form or {},
    )
    page.status_code = code
    return page


@router.get("", response_class=HTMLResponse)
async def list_page(
    request: Request,
    user: CurrentUser,
    session: AsyncSessionDep,
    q: str = "",
    tag: str = "",
    kind: str = "",
) -> HTMLResponse:
    return await _page(request, user, session, q.strip(), tag.strip(), kind.strip())


def _form(
    kind: str, title: str, notes: str, start_date: str, end_date: str, tags: str
) -> dict[str, str]:
    return {
        "kind": kind,
        "title": title,
        "notes": notes,
        "start_date": start_date,
        "end_date": end_date,
        "tags": tags,
    }


FormStr = Annotated[str, Form()]


@router.post("", response_model=None)
async def create(
    request: Request,
    user: CurrentUser,
    session: AsyncSessionDep,
    kind: FormStr = "achievement",
    title: FormStr = "",
    notes: FormStr = "",
    start_date: FormStr = "",
    end_date: FormStr = "",
    tags: FormStr = "",
) -> Response:
    form = _form(kind, title, notes, start_date, end_date, tags)
    try:
        data = VaultItemIn.model_validate(form)
    except ValidationError as exc:
        return await _page(
            request, user, session, error=_message(exc), error_item="new", form=form, code=422
        )
    await vault.create_item(session, user.id, data)
    return RedirectResponse("/vault", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/{item_id}", response_model=None)
async def update(
    request: Request,
    item_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    kind: FormStr = "achievement",
    title: FormStr = "",
    notes: FormStr = "",
    start_date: FormStr = "",
    end_date: FormStr = "",
    tags: FormStr = "",
) -> Response:
    if await vault.get_item(session, user.id, item_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Vault item not found")
    form = _form(kind, title, notes, start_date, end_date, tags)
    try:
        data = VaultItemIn.model_validate(form)
    except ValidationError as exc:
        return await _page(
            request,
            user,
            session,
            error=_message(exc),
            error_item=str(item_id),
            form=form,
            code=422,
        )
    await vault.update_item(session, user.id, item_id, data)
    return RedirectResponse("/vault", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/{item_id}/delete")
async def delete(
    item_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> RedirectResponse:
    if not await vault.delete_item(session, user.id, item_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Vault item not found")
    return RedirectResponse("/vault", status_code=status.HTTP_303_SEE_OTHER)
