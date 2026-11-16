"""Resume editor: page, autosave of node fields, and structural edits. All user-scoped.

* Field edits (``POST /resumes/{id}/nodes/{node_id}``) autosave one node and return
  only an out-of-band preview update, so the form being typed in is never replaced.
* Structural edits (add / move / delete) return the re-rendered editor panel plus
  the preview.
* Invalid input is rejected with 422 and a readable message; nothing is saved.
"""

import html
import uuid
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ValidationError

from app.auth.users import CurrentUser
from app.db import AsyncSessionDep
from app.jobs import repo as jobs_repo
from app.linkedin import repo as linkedin_repo
from app.models.resume import Resume
from app.resume import edit, repo
from app.resume.fields import FIELD_SPECS, describe_error, display_value, specs_for
from app.resume.render import DEFAULT_TEMPLATE, TEMPLATES, render_resume
from app.routes.chat import chat_context
from app.routes.pages import render, templates
from app.schemas.resume import ResumeDocument
from app.schemas.vault import VAULT_KINDS
from app.vault import from_resume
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
        "sections": resume.settings.ordered_sections(resume.content),
        "locked": resume.settings.locked_section_ids,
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
    job_list = await jobs_repo.list_jobs(session, user.id)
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
        jobs=job_list,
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
    resume = await repo.get_resume(session, user.id, resume_id)
    if resume is not None and node_id in set(resume.content.section_ids()) and delta in (-1, 1):
        # Sections move in *display* order, the same order drag-and-drop uses.
        order = [s.id for s in resume.settings.ordered_sections(resume.content)]
        i = order.index(node_id)
        j = i + delta
        if 0 <= j < len(order):
            order[i], order[j] = order[j], order[i]
        return await _reorder(request, session, user, resume_id, order)
    result = await _apply(session, user, resume_id, lambda doc: edit.move(doc, node_id, delta))
    return result if isinstance(result, JSONResponse) else _panel(request, result)


# --- RE-28: visibility and section order ---------------------------------------------------


async def _reorder(
    request: Request,
    session: AsyncSessionDep,
    user: CurrentUser,
    resume_id: uuid.UUID,
    order: list[uuid.UUID],
) -> HTMLResponse | JSONResponse:
    try:
        resume = await repo.reorder_sections(session, user.id, resume_id, order)
    except edit.EditError as exc:
        return _error(status.HTTP_409_CONFLICT, str(exc))
    if resume is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resume not found")
    return _panel(request, resume)


@router.post("/{resume_id}/section-order", response_model=None)
async def set_section_order(
    request: Request,
    resume_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    order: Annotated[str, Form(max_length=4000)],
) -> HTMLResponse | JSONResponse:
    """Drag-and-drop: ``order`` is every section ID, comma-separated, in the new order."""
    try:
        ids = [uuid.UUID(part) for part in order.split(",") if part.strip()]
    except ValueError:
        return _error(status.HTTP_422_UNPROCESSABLE_CONTENT, "Invalid section order.")
    return await _reorder(request, session, user, resume_id, ids)


@router.post("/{resume_id}/nodes/{node_id}/visibility", response_model=None)
async def toggle_visibility(
    request: Request,
    resume_id: uuid.UUID,
    node_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
) -> HTMLResponse:
    """Show/hide a section or entry. Hidden content is kept, just not shown or exported."""
    resume = await repo.toggle_hidden(session, user.id, resume_id, node_id)
    if resume is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Section or entry not found")
    return _panel(request, resume)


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


# --- RE-37: insert from vault ------------------------------------------------------------


def _vault_target(doc: ResumeDocument, node_id: uuid.UUID) -> str | None:
    """'bullets' / 'skills' if ``node_id`` can receive a vault item, else None."""
    node = doc.find(node_id)
    if node is None:
        return None
    if hasattr(node, "bullets"):
        return "bullets"
    if hasattr(node, "skills"):
        return "skills"
    return None


@router.get("/{resume_id}/vault-picker", response_class=HTMLResponse)
async def vault_picker(
    request: Request,
    resume_id: uuid.UUID,
    target: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
) -> HTMLResponse:
    resume = await repo.get_resume(session, user.id, resume_id)
    if resume is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resume not found")
    kind = _vault_target(resume.content, target)
    if kind is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That item can't take vault content")
    return templates.TemplateResponse(
        request,
        "resumes/_vault_picker.html",
        {
            "resume": resume,
            "target": target,
            "items": await vault_repo.all_items(session, user.id),
            "kinds": VAULT_KINDS,
            "as_skill": kind == "skills",
        },
    )


def _insert_from_vault(doc: ResumeDocument, target: uuid.UUID, text: str) -> ResumeDocument:
    kind = _vault_target(doc, target)
    if kind == "bullets":
        doc, bullet_id = edit.add_child(doc, target)
        return edit.update_fields(doc, bullet_id, {"text": text})
    if kind == "skills":
        node = doc.find(target)
        skills = [*getattr(node, "skills", []), text]
        return edit.update_fields(
            doc, target, {"category": getattr(node, "category", ""), "skills": ", ".join(skills)}
        )
    raise edit.EditError("That item can't take vault content.")


@router.post("/{resume_id}/nodes/{node_id}/from-vault", response_model=None)
async def insert_from_vault(
    request: Request,
    resume_id: uuid.UUID,
    node_id: uuid.UUID,
    user: CurrentUser,
    session: AsyncSessionDep,
    item_id: Annotated[uuid.UUID, Form()],
) -> HTMLResponse | JSONResponse:
    item = await vault_repo.get_item(session, user.id, item_id)  # read-only: never modified
    if item is None:
        return _error(status.HTTP_404_NOT_FOUND, "That vault item no longer exists.")
    text = item.title
    result = await _apply(
        session, user, resume_id, lambda doc: _insert_from_vault(doc, node_id, text)
    )
    return result if isinstance(result, JSONResponse) else _panel(request, result)


# --- RE-41: save resume content to the career vault ---------------------------------------


def _saved_note(message: str) -> HTMLResponse:
    return HTMLResponse(f'<span class="vault-saved" role="status">✓ {html.escape(message)}</span>')


@router.post("/{resume_id}/nodes/{node_id}/to-vault", response_model=None)
async def node_to_vault(
    resume_id: uuid.UUID, node_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> HTMLResponse | JSONResponse:
    """Copy one section or entry into the vault (skipping anything already there)."""
    resume = await repo.get_resume(session, user.id, resume_id)
    if resume is None:
        return _error(status.HTTP_404_NOT_FOUND, "Resume not found.")
    items = from_resume.items_for_node(resume.content, node_id)
    if items is None:
        return _error(status.HTTP_404_NOT_FOUND, "Only sections and entries can be saved.")
    result = await from_resume.save_items(session, user.id, items)
    return _saved_note(result.message())


@router.post("/{resume_id}/to-vault", response_model=None)
async def resume_to_vault(
    resume_id: uuid.UUID, user: CurrentUser, session: AsyncSessionDep
) -> HTMLResponse | JSONResponse:
    """Copy the whole resume into the vault (skipping anything already there)."""
    resume = await repo.get_resume(session, user.id, resume_id)
    if resume is None:
        return _error(status.HTTP_404_NOT_FOUND, "Resume not found.")
    result = await from_resume.save_items(
        session, user.id, from_resume.items_from_doc(resume.content)
    )
    return _saved_note(result.message())
