"""What the AI returns for an imported resume, and its conversion to a ResumeDocument.

``ParsedResume`` is deliberately simpler than the canonical schema (no IDs, one flat
entry shape, plain strings) so it works well as a structured-output format. The
conversion re-validates everything against the canonical schema; anything that
doesn't fit is kept, verbatim, in a "Needs review" section instead of being dropped.
"""

import re
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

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
    SkillGroup,
    SkillsSection,
    SummarySection,
)

NEEDS_REVIEW_TITLE = "Needs review"
_DATE = re.compile(r"^\d{4}(-(0[1-9]|1[0-2]))?$")
_MAX_BULLET = 2000


class ParsedLink(BaseModel):
    label: str = Field(description="e.g. LinkedIn, GitHub, Portfolio")
    url: str


class ParsedContact(BaseModel):
    name: str
    headline: str
    email: str
    phone: str
    location: str
    links: list[ParsedLink]


class ParsedEntry(BaseModel):
    """One entry. Fill only the fields that apply to the section type; leave others ''."""

    title: str = Field(description="experience: job title")
    organization: str = Field(description="experience: company")
    institution: str = Field(description="education: school")
    degree: str
    field_of_study: str
    grade: str
    name: str = Field(description="project or certification name")
    role: str = Field(description="project role")
    issuer: str = Field(description="certification issuer")
    issued: str = Field(description="certification date, YYYY-MM or YYYY")
    expires: str
    credential_id: str
    category: str = Field(description="skills: group heading, e.g. Languages")
    skills: list[str] = Field(description="skills: individual skills")
    heading: str = Field(description="custom sections: main line")
    subheading: str
    location: str
    url: str
    start_date: str = Field(description="YYYY-MM or YYYY")
    end_date: str = Field(description="YYYY-MM or YYYY; empty if current")
    current: bool
    bullets: list[str] = Field(description="bullet points, verbatim")


class ParsedSection(BaseModel):
    type: Literal[
        "summary", "experience", "education", "skills", "projects", "certifications", "custom"
    ]
    title: str = Field(description="the heading as written in the resume")
    content: str = Field(description="summary sections only: the paragraph text")
    entries: list[ParsedEntry]


class ParsedResume(BaseModel):
    contact: ParsedContact
    sections: list[ParsedSection]
    unplaced: list[str] = Field(
        description="Any text from the resume that doesn't fit the fields above, verbatim"
    )


# --- conversion ------------------------------------------------------------------------


def _date(value: str) -> str | None:
    value = value.strip()
    return value if _DATE.match(value) else None


def _flatten(entry: ParsedEntry) -> str:
    """Entry as one readable line, for the Needs review section."""
    parts = [
        v
        for v in (
            entry.title,
            entry.organization,
            entry.institution,
            entry.degree,
            entry.field_of_study,
            entry.name,
            entry.role,
            entry.issuer,
            entry.heading,
            entry.subheading,
            entry.location,
            entry.start_date,
            entry.end_date,
            entry.url,
            entry.category,
            ", ".join(entry.skills),
        )
        if v and v.strip()
    ]
    return " · ".join(parts)


def _bullets(lines: list[str]) -> list[Bullet]:
    return [Bullet(text=line.strip()[:_MAX_BULLET]) for line in lines if line.strip()]


def _dates(entry: ParsedEntry, review: list[str]) -> dict[str, Any]:
    start, end = _date(entry.start_date), _date(entry.end_date)
    for raw, parsed in ((entry.start_date, start), (entry.end_date, end)):
        if raw.strip() and parsed is None:
            review.append(f"Unrecognised date “{raw.strip()}” in: {_flatten(entry)}")
    if start and end and end < start:
        review.append(f"Dates look reversed in: {_flatten(entry)}")
        start = end = None
    current = entry.current and not end
    return {"start_date": start, "end_date": end, "current": current}


def _url(value: str, context: str, review: list[str]) -> str | None:
    value = value.strip()
    if not value:
        return None
    if not re.match(r"^https?://", value):
        value = f"https://{value}"
    try:
        ContactLink(label="x", url=value)
    except ValidationError:
        review.append(f"Unrecognised link “{value}” ({context})")
        return None
    return value


def _entry(section_type: str, e: ParsedEntry, review: list[str]) -> BaseModel:
    bullets = _bullets(e.bullets)
    if section_type == "experience":
        return ExperienceEntry(
            title=e.title,
            organization=e.organization,
            location=e.location,
            bullets=bullets,
            **_dates(e, review),
        )
    if section_type == "education":
        return EducationEntry(
            institution=e.institution,
            degree=e.degree,
            field_of_study=e.field_of_study,
            location=e.location,
            grade=e.grade,
            bullets=bullets,
            **_dates(e, review),
        )
    if section_type == "skills":
        return SkillGroup(category=e.category, skills=[s.strip() for s in e.skills if s.strip()])
    if section_type == "projects":
        return ProjectEntry(
            name=e.name or e.title,
            role=e.role,
            url=_url(e.url, e.name, review),
            bullets=bullets,
            **_dates(e, review),
        )
    if section_type == "certifications":
        return CertificationEntry(
            name=e.name or e.title,
            issuer=e.issuer,
            issued=_date(e.issued),
            expires=_date(e.expires),
            credential_id=e.credential_id,
            url=_url(e.url, e.name, review),
        )
    return CustomEntry(
        heading=e.heading or e.title or e.name,
        subheading=e.subheading or e.organization,
        location=e.location,
        bullets=bullets,
        **_dates(e, review),
    )


_SECTIONS: dict[str, type[BaseModel]] = {
    "experience": ExperienceSection,
    "education": EducationSection,
    "skills": SkillsSection,
    "projects": ProjectsSection,
    "certifications": CertificationsSection,
    "custom": CustomSection,
}


def _contact(c: ParsedContact, review: list[str]) -> Contact:
    links = []
    for link in c.links:
        url = _url(link.url, link.label or "contact link", review)
        if url:
            links.append(ContactLink(label=(link.label.strip() or "Link")[:200], url=url))
    fields = {
        "name": c.name.strip()[:200],
        "headline": c.headline.strip()[:200],
        "phone": c.phone.strip()[:200],
        "location": c.location.strip()[:200],
    }
    email = c.email.strip() or None
    try:
        return Contact(email=email, links=links, **fields)
    except ValidationError:
        review.append(f"Unrecognised email “{email}”")
        return Contact(links=links, **fields)


def to_document(parsed: ParsedResume) -> tuple[ResumeDocument, uuid.UUID | None]:
    """Convert to a validated ResumeDocument.

    Returns the document and the ID of its "Needs review" section (None if
    everything fit).
    """
    review: list[str] = [line.strip() for line in parsed.unplaced if line.strip()]
    contact = _contact(parsed.contact, review)
    sections: list[BaseModel] = []

    for ps in parsed.sections:
        title = (ps.title.strip() or ps.type.capitalize())[:200]
        if ps.type == "summary":
            if ps.content.strip():
                sections.append(
                    SummarySection(title=title, content=ps.content.strip()[:_MAX_BULLET])
                )
            continue
        entries = []
        for pe in ps.entries:
            try:
                entries.append(_entry(ps.type, pe, review))
            except ValidationError:
                line = _flatten(pe)
                review.extend([line, *pe.bullets] if line else pe.bullets)
        sections.append(_SECTIONS[ps.type](title=title, entries=entries))

    review_id: uuid.UUID | None = None
    if review:
        needs_review = CustomSection(
            title=NEEDS_REVIEW_TITLE,
            entries=[
                CustomEntry(
                    heading="Text we couldn't place",
                    subheading="Move these into the right sections, then delete this one.",
                    bullets=_bullets(review),
                )
            ],
        )
        review_id = needs_review.id
        sections.append(needs_review)

    doc = ResumeDocument(contact=contact, sections=sections)
    return doc, review_id
