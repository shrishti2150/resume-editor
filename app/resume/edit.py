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


def delete(doc: ResumeDocument, node_id: uuid.UUID) -> ResumeDocument:
    def change(d: ResumeDocument) -> None:
        _, container = _locate(d, node_id)
        if container is None:
            raise EditError("contact can't be deleted")
        del container[_index(container, node_id)]

    return _edit(doc, change)


def _index(container: list[Any], node_id: uuid.UUID) -> int:
    return next(i for i, n in enumerate(container) if n.id == node_id)
