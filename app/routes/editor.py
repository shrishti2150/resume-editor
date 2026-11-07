"""Resume editor: page, autosave of node fields, and structural edits. All user-scoped.

* Field edits (``POST /resumes/{id}/nodes/{node_id}``) autosave one node and return
  only an out-of-band preview update, so the form being typed in is never replaced.
* Structural edits (add / move / delete) return the re-rendered editor panel plus
  the preview.
* Invalid input is rejected with 422 and a readable message; nothing is saved.
"""

import uuid
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ValidationError

from app.auth.users import CurrentUser
from app.db import AsyncSessionDep
from app.linkedin import repo as linkedin_repo
from app.models.resume import Resume
from app.resume import edit, repo
from app.resume.fields import FIELD_SPECS, describe_error, display_value, specs_for
from app.resume.render import DEFAULT_TEMPLATE, TEMPLATES, render_resume
from app.routes.chat import chat_context
from app.routes.pages import render, templates
from app.schemas.resume import ResumeDocument
from app.vault import repo as vault_repo

router = APIRouter(prefix="/resumes")
ALL_SPECS = [s for specs in FIELD_SPECS.values() for s in specs]

CHILD_LABELS: dict[str, str] = {
    "Contact": "Add link",
    "ExperienceSection": "Add position",
    "EducationSection": "Add school",
    "SkillsSection": "Add skill group",
    "ProjectsSection": "Add project",
    "CertificationsSection": "Add certification",
    "CustomSection": "Add entry",
    "ExperienceEntry": "Add bullet",
    "EducationEntry": "Add bullet",
    "ProjectEntry": "Add bullet",
    "CustomEntry": "Add bullet",
}


def _child_label(node: BaseModel) -> str | None:
    return CHILD_LABELS.get(type(node).__name__)


def _editor_context(resume: Resume) -> dict[str, Any]:
    return {
        "resume": resume,
        "doc": resume.content,
        "hidden": resume.settings.hidden_ids,
        "specs_for": specs_for,
        "display_value": display_value,
        "child_label": _child_label,
        "section_labels": edit.SECTION_LABELS,
        "preview": render_resume(resume.content, resume.settings),
        "templates": TEMPLATES.values(),
        "current_template": resume.settings.template
        if resume.settings.template in TEMPLATES
        else DEFAULT_TEMPLATE,
    }


def _panel(request: Request, resume: Resume) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "resumes/_editor_response.html", _editor_context(resume)
    )


def _preview_only(request: Request, resume: Resume) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "resumes/_preview_oob.html",
        {"preview": render_resume(resume.content, resume.settings)},
    )


def _error(code: int, message: str) -> JSONResponse:
    return JSONResponse({"detail": message}, status_code=code)


async def _apply(
    session: AsyncSessionDep,
    user: CurrentUser,
    resume_id: uuid.UUID,
    transform: Callable[[ResumeDocument], ResumeDocument],
) -> Resume | JSONResponse:
    try:
        resume = await repo.save_content(session, user.id, resume_id, transform)
    except ValidationError as exc:
        return _error(status.HTTP_422_UNPROCESSABLE_CONTENT, describe_error(exc, ALL_SPECS))
    except edit.InvalidField as exc:
        return _error(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))
    except edit.NodeNotFound:
        return _error(status.HTTP_404_NOT_FOUND, "That item no longer exists. Reload the page.")
    except edit.EditError as exc:
        return _error(status.HTTP_400_BAD_REQUEST, str(exc))
    if resume is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resume not found")
    return resume


# --- pages ----------------------------------------------------------------------------


@router.get("/{resume_id}", response_class=HTMLResponse)
async def editor_page(
    request: Request, resume_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> HTMLResponse:
    resume = await repo.get_resume(session, user.id, resume_id)
    if resume is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resume not found")
    chat = await chat_context(session, user.id, resume)
    versions = await repo.list_versions(session, user.id, resume.id)
    has_vault = bool(await vault_repo.all_items(session, user.id))
    has_linkedin = (
        linkedin_repo.confirmed(await linkedin_repo.get_profile(session, user.id)) is not None
    )
    return render(
        request,
        "resumes/editor.html",
        user=user,
        chat=chat,
        versions=versions,
        has_vault=has_vault,
        has_linkedin=has_linkedin,
        **_editor_context(resume),
    )


# --- autosave -----------------------------------------------------------------------


@router.post("/{resume_id}/nodes/{node_id}", response_model=None)
async def save_node(
    request: Request,
    resume_id: uuid.UUID,
    node_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
) -> HTMLResponse | JSONResponse:
    form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
    result = await _apply(
        session, user, resume_id, lambda doc: edit.update_fields(doc, node_id, form)
    )
    return result if isinstance(result, JSONResponse) else _preview_only(request, result)


# --- structure ----------------------------------------------------------------------


@router.post("/{resume_id}/template", response_model=None)
async def set_template(
    request: Request,
    resume_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    template: Annotated[str, Form()],
) -> HTMLResponse | JSONResponse:
    if template not in TEMPLATES:
        return _error(status.HTTP_422_UNPROCESSABLE_CONTENT, "Unknown template.")
    resume = await repo.set_template(session, user.id, resume_id, template)
    if resume is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resume not found")
    return _preview_only(request, resume)


@router.post("/{resume_id}/sections", response_model=None)
async def add_section(
    request: Request,
    resume_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    section_type: Annotated[str, Form()],
) -> HTMLResponse | JSONResponse:
    result = await _apply(
        session, user, resume_id, lambda doc: edit.add_section(doc, section_type)[0]
    )
    return result if isinstance(result, JSONResponse) else _panel(request, result)


@router.post("/{resume_id}/nodes/{node_id}/children", response_model=None)
async def add_child(
    request: Request,
    resume_id: uuid.UUID,
    node_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
) -> HTMLResponse | JSONResponse:
    result = await _apply(session, user, resume_id, lambda doc: edit.add_child(doc, node_id)[0])
    return result if isinstance(result, JSONResponse) else _panel(request, result)


@router.post("/{resume_id}/nodes/{node_id}/move", response_model=None)
async def move_node(
    request: Request,
    resume_id: uuid.UUID,
    node_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    delta: Annotated[int, Form()],
) -> HTMLResponse | JSONResponse:
    result = await _apply(session, user, resume_id, lambda doc: edit.move(doc, node_id, delta))
    return result if isinstance(result, JSONResponse) else _panel(request, result)


@router.post("/{resume_id}/nodes/{node_id}/delete", response_model=None)
async def delete_node(
    request: Request,
    resume_id: uuid.UUID,
    node_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
) -> HTMLResponse | JSONResponse:
    result = await _apply(session, user, resume_id, lambda doc: edit.delete(doc, node_id))
    return result if isinstance(result, JSONResponse) else _panel(request, result)
