"""Pure, ID-addressed editing operations on a ``ResumeDocument``.

Each function takes a document and returns a *new*, fully re-validated document;
the input is never mutated. Nodes are addressed by their stable UUID only.
"""

import uuid
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ValidationError

from app.resume.fields import describe_error, parse_form, specs_for
from app.schemas.resume import (
    Bullet,
    CertificationEntry,
    CertificationsSection,
    Contact,
    ContactLink,
    CustomEntry,
    CustomSection,
    EducationEntry,
    EducationSection,
    ExperienceEntry,
    ExperienceSection,
    ProjectEntry,
    ProjectsSection,
    ResumeDocument,
    SectionType,
    SkillGroup,
    SkillsSection,
    SummarySection,
)


class EditError(ValueError):
    """The requested edit doesn't make sense for this document."""


class NodeNotFound(EditError):
    pass


class InvalidField(EditError):
    """A submitted field value failed validation; the message is user-readable."""


SECTION_CLASSES: dict[str, type[BaseModel]] = {
    "summary": SummarySection,
    "experience": ExperienceSection,
    "education": EducationSection,
    "skills": SkillsSection,
    "projects": ProjectsSection,
    "certifications": CertificationsSection,
    "custom": CustomSection,
}
SECTION_LABELS: dict[str, str] = {
    "summary": "Summary",
    "experience": "Experience",
    "education": "Education",
    "skills": "Skills",
    "projects": "Projects",
    "certifications": "Certifications",
    "custom": "Custom section",
}
ENTRY_CLASSES: dict[type[BaseModel], type[BaseModel]] = {
    ExperienceSection: ExperienceEntry,
    EducationSection: EducationEntry,
    SkillsSection: SkillGroup,
    ProjectsSection: ProjectEntry,
    CertificationsSection: CertificationEntry,
    CustomSection: CustomEntry,
}


def _edit(doc: ResumeDocument, change: Callable[[ResumeDocument], None]) -> ResumeDocument:
    """Apply ``change`` to a deep copy, then re-validate the whole document."""
    draft = doc.model_copy(deep=True)
    change(draft)
    return ResumeDocument.model_validate(draft.model_dump())


def _locate(doc: ResumeDocument, node_id: uuid.UUID) -> tuple[BaseModel, list[Any] | None]:
    """Return (node, the list containing it). Contact has no containing list."""
    if doc.contact.id == node_id:
        return doc.contact, None
    for link in doc.contact.links:
        if link.id == node_id:
            return link, doc.contact.links
    for section in doc.sections:
        if section.id == node_id:
            return section, doc.sections
        for entry in getattr(section, "entries", []):
            if entry.id == node_id:
                return entry, section.entries  # type: ignore[union-attr]
            for bullet in getattr(entry, "bullets", []):
                if bullet.id == node_id:
                    return bullet, entry.bullets
    raise NodeNotFound(f"no node {node_id}")


# --- adding ----------------------------------------------------------------------


def add_section(
    doc: ResumeDocument, section_type: SectionType | str
) -> tuple[ResumeDocument, uuid.UUID]:
    cls = SECTION_CLASSES.get(section_type)
    if cls is None:
        raise EditError(f"unknown section type {section_type!r}")
    kwargs = {"title": SECTION_LABELS[section_type]} if section_type == "custom" else {}
    section = cls(**kwargs)
    return _edit(doc, lambda d: d.sections.append(section)), section.id  # type: ignore[arg-type,attr-defined]


def add_child(doc: ResumeDocument, parent_id: uuid.UUID) -> tuple[ResumeDocument, uuid.UUID]:
    """Add an entry to a section, a bullet to an entry, or a link to the contact."""
    child: BaseModel

    def change(d: ResumeDocument) -> None:
        nonlocal child
        parent, _ = _locate(d, parent_id)
        if isinstance(parent, Contact):
            child = ContactLink(label="Link", url="https://example.com")
            parent.links.append(child)
        elif type(parent) in ENTRY_CLASSES:
            child = ENTRY_CLASSES[type(parent)]()
            parent.entries.append(child)  # type: ignore[attr-defined]
        elif hasattr(parent, "bullets"):
            child = Bullet(text="New bullet")
            parent.bullets.append(child)
        else:
            raise EditError(f"{type(parent).__name__} can't have children")

    new_doc = _edit(doc, change)
    return new_doc, child.id  # type: ignore[attr-defined]


# --- updating, moving, deleting ------------------------------------------------------


def update_fields(doc: ResumeDocument, node_id: uuid.UUID, form: dict[str, str]) -> ResumeDocument:
    """Set a node's editable fields from submitted form values."""

    def change(d: ResumeDocument) -> None:
        node, container = _locate(d, node_id)
        try:
            updated = type(node).model_validate({**node.model_dump(), **parse_form(node, form)})
        except ValidationError as exc:
            raise InvalidField(describe_error(exc, specs_for(node))) from exc
        if container is None:
            d.contact = updated  # type: ignore[assignment]
        else:
            container[_index(container, node_id)] = updated

    return _edit(doc, change)


def move(doc: ResumeDocument, node_id: uuid.UUID, delta: int) -> ResumeDocument:
    """Move a node up (-1) or down (+1) among its siblings. No-op at either end."""
    if delta not in (-1, 1):
        raise EditError("delta must be -1 or 1")

    def change(d: ResumeDocument) -> None:
        _, container = _locate(d, node_id)
        if container is None:
            raise EditError("contact can't be moved")
        i = _index(container, node_id)
        j = i + delta
        if 0 <= j < len(container):
            container[i], container[j] = container[j], container[i]

    return _edit(doc, change)


def reorder_sections(doc: ResumeDocument, order: list[uuid.UUID]) -> ResumeDocument:
    """Put sections in ``order`` (RE-28 drag-and-drop). Must list every section exactly once."""
    if len(order) != len(set(order)) or set(order) != set(doc.section_ids()):
        raise EditError("The section list is out of date. Reload the page.")

    def change(d: ResumeDocument) -> None:
        by_id = {s.id: s for s in d.sections}
        d.sections = [by_id[i] for i in order]

    return _edit(doc, change)


def delete(doc: ResumeDocument, node_id: uuid.UUID) -> ResumeDocument:
    def change(d: ResumeDocument) -> None:
        _, container = _locate(d, node_id)
        if container is None:
            raise EditError("contact can't be deleted")
        del container[_index(container, node_id)]

    return _edit(doc, change)


def _index(container: list[Any], node_id: uuid.UUID) -> int:
    return next(i for i, n in enumerate(container) if n.id == node_id)


def insert_node(
    doc: ResumeDocument, parent_id: uuid.UUID | None, index: int, node: dict[str, Any]
) -> ResumeDocument:
    """Re-insert a previously removed node (with its original ID) at ``index``.

    ``parent_id`` None means a top-level section. Used to undo deletes.
    """
    data = doc.model_dump(mode="json")

    def children(parent: dict[str, Any]) -> list[Any]:
        for key in ("links", "entries", "bullets"):
            if key in parent:
                return parent[key]  # type: ignore[no-any-return]
        raise EditError("that item can't have children")

    if parent_id is None:
        siblings = data["sections"]
    else:
        target = _find_dict(data, str(parent_id))
        if target is None:
            raise NodeNotFound(f"no node {parent_id}")
        siblings = children(target)
    siblings.insert(max(0, min(index, len(siblings))), node)
    return ResumeDocument.model_validate(data)


def _find_dict(data: dict[str, Any], node_id: str) -> dict[str, Any] | None:
    if data["contact"]["id"] == node_id:
        return data["contact"]  # type: ignore[no-any-return]
    for section in data["sections"]:
        if section["id"] == node_id:
            return section  # type: ignore[no-any-return]
        for entry in section.get("entries", []):
            if entry["id"] == node_id:
                return entry  # type: ignore[no-any-return]
    return None


def locate_parent(doc: ResumeDocument, node_id: uuid.UUID) -> tuple[uuid.UUID | None, int]:
    """(parent ID or None for top-level sections, index among siblings)."""
    if doc.contact.id == node_id:
        raise EditError("contact has no parent")
    for i, link in enumerate(doc.contact.links):
        if link.id == node_id:
            return doc.contact.id, i
    for si, section in enumerate(doc.sections):
        if section.id == node_id:
            return None, si
        for ei, entry in enumerate(getattr(section, "entries", [])):
            if entry.id == node_id:
                return section.id, ei
            for bi, bullet in enumerate(getattr(entry, "bullets", [])):
                if bullet.id == node_id:
                    return entry.id, bi
    raise NodeNotFound(f"no node {node_id}")


def section_of(doc: ResumeDocument, node_id: uuid.UUID) -> uuid.UUID | None:
    """ID of the top-level section containing ``node_id`` (None for contact/links)."""
    for section in doc.sections:
        if section.id == node_id:
            return section.id
        for entry in getattr(section, "entries", []):
            if entry.id == node_id or any(b.id == node_id for b in getattr(entry, "bullets", [])):
                return section.id
    return None
