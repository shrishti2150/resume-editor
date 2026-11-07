"""Resume chat (RE-20/21/22): streaming replies and apply / reject / undo of AI edits.

``POST /resumes/{id}/chat`` streams Server-Sent Events:
  event: delta     data: {"text": "..."}         (reply text as it's generated)
  event: done      data: {"html": "..."}         (final rendered message incl. edit cards)
  event: error     data: {"message": "..."}
All user-scoped; only IDs are logged.
"""

import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

import anthropic
from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from app.ai.chat import ChatResult, stream_chat
from app.ai.chat_context import ContextTooLarge, ExtraContext, HistoryItem, build_chat_request
from app.ai.client import AIError, get_ai_client
from app.ai.ratelimit import RateLimiter
from app.auth.users import CurrentUser
from app.chat import repo as chats
from app.config import get_settings
from app.db import AsyncSessionDep, AsyncSessionLocal
from app.linkedin import repo as linkedin_repo
from app.models.chat import ChatEdit, ChatMessage
from app.models.resume import Resume
from app.resume import repo as resumes
from app.resume.patch import EditPatch, PatchError, review_rows
from app.resume.richtext import render_chat
from app.routes.pages import templates
from app.schemas.linkedin import profile_text
from app.vault import repo as vault_repo
from app.vault.context import vault_text

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/resumes")
chat_limiter = RateLimiter(limit=get_settings().ai_chat_messages_per_hour, window_seconds=3600)

AIClient = Annotated[anthropic.AsyncAnthropic, Depends(get_ai_client)]
MAX_MESSAGE_CHARS = 4000


# --- view helpers (also used by the editor page) -------------------------------------------


def edit_view(item: ChatEdit, resume: Resume) -> dict[str, Any]:
    patch = EditPatch.model_validate(item.patch)
    return {
        "item": item,
        "patch": patch,
        "rows": review_rows(resume.content, resume.settings, patch, item.undo),
    }


def message_view(message: ChatMessage, edits: list[ChatEdit], resume: Resume) -> dict[str, Any]:
    return {
        "message": message,
        "html": render_chat(message.content) if message.role == "assistant" else None,
        "edits": [edit_view(e, resume) for e in edits],
    }


async def chat_context(
    session: AsyncSessionDep, user_id: uuid.UUID, resume: Resume
) -> list[dict[str, Any]]:
    messages = await chats.list_messages(session, user_id, resume.id)
    edits = await chats.edits_by_message(session, user_id, resume.id)
    return [message_view(m, edits.get(m.id, []), resume) for m in messages]


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _history_text(message: ChatMessage, edits: list[ChatEdit]) -> str:
    """How a past assistant turn is replayed to the model (text + what happened to its edits)."""
    if message.role != "assistant" or not edits:
        return message.content
    outcomes = ", ".join(
        f"{EditPatch.model_validate(e.patch).op} {e.patch.get('target_id')}: {e.status}"
        for e in edits
    )
    return f"{message.content}\n\n[Proposed edits and what the user did: {outcomes}]"


# --- streaming chat ---------------------------------------------------------------------------


async def _reply_stream(
    request: Request,
    ai: anthropic.AsyncAnthropic,
    user_id: uuid.UUID,
    resume_id: uuid.UUID,
    text: str,
    include_vault: bool = False,
    include_linkedin: bool = False,
) -> AsyncIterator[str]:
    # Own sessions: the request-scoped one may already be closed while we stream.
    async with AsyncSessionLocal() as session:
        resume = await resumes.get_resume(session, user_id, resume_id)
        if resume is None:
            yield _sse("error", {"message": "Resume not found."})
            return
        past = await chats.list_messages(session, user_id, resume_id)
        past_edits = await chats.edits_by_message(session, user_id, resume_id)
        history = [HistoryItem(m.role, _history_text(m, past_edits.get(m.id, []))) for m in past]
        # Optional, user-enabled context (RE-21). Both come only from this user's data.
        vault_part = (
            vault_text(await vault_repo.all_items(session, user_id)) if include_vault else ""
        )
        profile = linkedin_repo.confirmed(await linkedin_repo.get_profile(session, user_id))
        linkedin_part = profile_text(profile) if include_linkedin and profile else ""
        try:
            chat_request = build_chat_request(
                doc=resume.content,
                settings=resume.settings,
                history=history,
                user_message=text,
                extra=ExtraContext(vault=vault_part, linkedin=linkedin_part),
            )
        except ContextTooLarge as exc:
            yield _sse("error", {"message": str(exc)})
            return
        await chats.add_message(session, user_id, resume_id, "user", text)

    result: ChatResult | None = None
    try:
        async for part in stream_chat(ai, chat_request):
            if isinstance(part, ChatResult):
                result = part
            else:
                yield _sse("delta", {"text": part})
    except AIError as exc:
        yield _sse("error", {"message": str(exc)})
        return
    if result is None:
        yield _sse("error", {"message": "The assistant didn't reply. Please try again."})
        return

    async with AsyncSessionLocal() as session:
        reply_text = result.text.strip() or (
            "Here are some suggested edits." if result.proposal else "(no reply)"
        )
        if result.proposal_error:
            reply_text = f"{reply_text}\n\n*{result.proposal_error}*"
        message = await chats.add_message(session, user_id, resume_id, "assistant", reply_text)
        resume = await resumes.get_resume(session, user_id, resume_id)
        if resume is None:
            yield _sse("error", {"message": "Resume not found."})
            return
        edits: list[ChatEdit] = []
        if result.proposal and result.proposal.patches:
            vault_titles = {i.id: i.title for i in await vault_repo.all_items(session, user_id)}
            edits = await chats.add_edits(
                session, user_id, resume, message.id, result.proposal.patches, vault_titles
            )
        logger.info("chat reply saved message=%s edits=%s", message.id, len(edits))
        html = templates.get_template("chat/_message.html").render(
            m=message_view(message, edits, resume), resume=resume
        )
    yield _sse("done", {"html": html})


@router.post("/{resume_id}/chat", response_model=None)
async def send(
    request: Request,
    resume_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    ai: AIClient,
    message: Annotated[str, Form()],
    include_vault: Annotated[bool, Form()] = False,
    include_linkedin: Annotated[bool, Form()] = False,
) -> StreamingResponse | JSONResponse:
    text = message.strip()
    if not text:
        return JSONResponse({"detail": "Type a message first."}, status_code=422)
    if len(text) > MAX_MESSAGE_CHARS:
        return JSONResponse(
            {"detail": f"Messages can be up to {MAX_MESSAGE_CHARS} characters."}, status_code=422
        )
    if await resumes.get_resume(session, user.id, resume_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resume not found")
    if not chat_limiter.allow(user.id):
        return JSONResponse(
            {"detail": "You've sent a lot of messages recently. Please wait a bit."},
            status_code=429,
        )
    return StreamingResponse(
        _reply_stream(request, ai, user.id, resume_id, text, include_vault, include_linkedin),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --- apply / reject / undo ------------------------------------------------------------------


def _edit_response(request: Request, item: ChatEdit, resume: Resume, refresh: bool) -> HTMLResponse:
    """The updated edit card; after apply/undo also the editor panel + preview (out of band)."""
    from app.routes.editor import _editor_context  # local import: editor imports this module

    context: dict[str, Any] = {"e": edit_view(item, resume), "resume": resume, "refresh": refresh}
    if refresh:
        context.update(_editor_context(resume))
    return templates.TemplateResponse(request, "chat/_edit_response.html", context)


def _fail(message: str, code: int = 409) -> JSONResponse:
    return JSONResponse({"detail": message}, status_code=code)


@router.post("/{resume_id}/chat/edits/{edit_id}/apply", response_model=None)
async def apply(
    request: Request,
    resume_id: uuid.UUID,
    edit_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
) -> HTMLResponse | JSONResponse:
    try:
        result = await chats.apply_edit(session, user.id, resume_id, edit_id)
    except PatchError as exc:
        item = await chats.get_edit(session, user.id, resume_id, edit_id)
        resume = await resumes.get_resume(session, user.id, resume_id)
        if item is None or resume is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Edit not found") from exc
        # 200 so the card swaps in and shows why it no longer applies.
        return _edit_response(request, item, resume, refresh=False)
    except chats.EditStateError as exc:
        return _fail(str(exc))
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Edit not found")
    return _edit_response(request, *result, refresh=True)


@router.post("/{resume_id}/chat/edits/{edit_id}/reject", response_model=None)
async def reject(
    request: Request,
    resume_id: uuid.UUID,
    edit_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
) -> HTMLResponse | JSONResponse:
    try:
        item = await chats.reject_edit(session, user.id, resume_id, edit_id)
    except chats.EditStateError as exc:
        return _fail(str(exc))
    resume = await resumes.get_resume(session, user.id, resume_id)
    if item is None or resume is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Edit not found")
    return _edit_response(request, item, resume, refresh=False)


@router.post("/{resume_id}/chat/edits/{edit_id}/undo", response_model=None)
async def undo(
    request: Request,
    resume_id: uuid.UUID,
    edit_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
) -> HTMLResponse | JSONResponse:
    try:
        result = await chats.undo_edit(session, user.id, resume_id, edit_id)
    except PatchError as exc:
        return _fail(str(exc))
    except chats.EditStateError as exc:
        return _fail(str(exc))
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Edit not found")
    return _edit_response(request, *result, refresh=True)
