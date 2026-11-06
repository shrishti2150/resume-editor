"""Which fields of each resume node the editor shows, and how form values are parsed.

This is a whitelist: the editor can only change fields listed here, never ``id``,
``type`` or child lists.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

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
    SkillGroup,
    SkillsSection,
    SummarySection,
)

Kind = Literal["text", "rich", "date", "checkbox", "url", "email", "skills"]


@dataclass(frozen=True)
class FieldSpec:
    name: str
    label: str
    kind: Kind = "text"
    placeholder: str = ""


_DATES = (
    FieldSpec("start_date", "Start", "date", "YYYY-MM"),
    FieldSpec("end_date", "End", "date", "YYYY-MM"),
    FieldSpec("current", "Current", "checkbox"),
)
_TITLE = (FieldSpec("title", "Section title"),)

FIELD_SPECS: dict[type[BaseModel], tuple[FieldSpec, ...]] = {
    Contact: (
        FieldSpec("name", "Full name"),
        FieldSpec("headline", "Headline", placeholder="e.g. Senior Product Manager"),
        FieldSpec("email", "Email", "email"),
        FieldSpec("phone", "Phone"),
        FieldSpec("location", "Location", placeholder="City, Country"),
    ),
    ContactLink: (
        FieldSpec("label", "Label", placeholder="LinkedIn"),
        FieldSpec("url", "URL", "url", "https://"),
    ),
    SummarySection: (*_TITLE, FieldSpec("content", "Summary", "rich")),
    ExperienceSection: _TITLE,
    EducationSection: _TITLE,
    SkillsSection: _TITLE,
    ProjectsSection: _TITLE,
    CertificationsSection: _TITLE,
    CustomSection: _TITLE,
    ExperienceEntry: (
        FieldSpec("title", "Job title"),
        FieldSpec("organization", "Company"),
        FieldSpec("location", "Location"),
        *_DATES,
    ),
    EducationEntry: (
        FieldSpec("institution", "Institution"),
        FieldSpec("degree", "Degree"),
        FieldSpec("field_of_study", "Field of study"),
        FieldSpec("location", "Location"),
        FieldSpec("grade", "Grade / GPA"),
        *_DATES,
    ),
    SkillGroup: (
        FieldSpec("category", "Category", placeholder="e.g. Languages"),
        FieldSpec("skills", "Skills", "skills", "Comma-separated, e.g. SQL, Python"),
    ),
    ProjectEntry: (
        FieldSpec("name", "Project"),
        FieldSpec("role", "Role"),
        FieldSpec("url", "URL", "url", "https://"),
        *_DATES,
    ),
    CertificationEntry: (
        FieldSpec("name", "Certification"),
        FieldSpec("issuer", "Issuer"),
        FieldSpec("issued", "Issued", "date", "YYYY-MM"),
        FieldSpec("expires", "Expires", "date", "YYYY-MM"),
        FieldSpec("credential_id", "Credential ID"),
        FieldSpec("url", "URL", "url", "https://"),
    ),
    CustomEntry: (
        FieldSpec("heading", "Heading"),
        FieldSpec("subheading", "Subheading"),
        FieldSpec("location", "Location"),
        *_DATES,
    ),
    Bullet: (FieldSpec("text", "Bullet", "rich"),),
}


def specs_for(node: BaseModel) -> tuple[FieldSpec, ...]:
    return FIELD_SPECS[type(node)]


def display_value(node: BaseModel, spec: FieldSpec) -> Any:
    """Value as the form should show it."""
    value = getattr(node, spec.name)
    if spec.kind == "checkbox":
        return bool(value)
    if spec.kind == "skills":
        return ", ".join(value)
    return "" if value is None else str(value)


def parse_form(node: BaseModel, form: dict[str, str]) -> dict[str, Any]:
    """Turn submitted form values into model updates for ``node``'s editable fields."""
    updates: dict[str, Any] = {}
    for spec in specs_for(node):
        if spec.kind == "checkbox":
            updates[spec.name] = spec.name in form
            continue
        if spec.name not in form:
            continue
        raw = form[spec.name]
        if spec.kind == "skills":
            updates[spec.name] = [s.strip() for s in raw.split(",") if s.strip()]
        elif spec.kind in ("date", "url", "email"):
            updates[spec.name] = raw.strip() or None
        else:
            updates[spec.name] = raw
    return updates


def describe_error(exc: ValidationError, specs: Iterable[FieldSpec] = ()) -> str:
    """One readable line for the first validation error, using the editor's labels."""
    err = exc.errors()[0]
    field = next((str(p) for p in reversed(err["loc"]) if isinstance(p, str)), "")
    labels = {s.name: s.label for s in specs}
    label = labels.get(field, field.replace("_", " ").capitalize())
    kind, msg = err["type"], err["msg"]
    if kind == "string_pattern_mismatch":
        msg = "use YYYY or YYYY-MM"
    elif kind == "string_too_short":
        msg = "can't be empty"
    elif kind == "string_too_long":
        msg = f"is too long (max {err.get('ctx', {}).get('max_length', '?')} characters)"
    elif kind.startswith("url"):
        msg = "must be a full http(s) link"
    elif kind == "value_error":
        msg = msg.removeprefix("Value error, ")
    return f"{label}: {msg}" if label else msg
