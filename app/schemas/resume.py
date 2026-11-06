"""Canonical resume schema — the single source of truth for editor, AI and export.

Two models live here:

* ``ResumeDocument`` — the *content*: contact details plus an ordered list of typed
  sections. Every section, entry and bullet carries a stable UUID; nothing is ever
  keyed by list index. AI edits are patches against these IDs.
* ``ResumeSettings`` — *presentation* per version: section order, hidden sections /
  entries, locked sections, page limit and template. Kept separate from content so
  that showing, hiding, reordering or locking never changes the content itself.

Rich text (``RichText``) is a deliberately tiny inline-markup subset:
``**bold**``, ``*italic*`` and ``[label](https://url)``. Lists are expressed
structurally (a section entry's ``bullets``), not in markup. Renderers must escape
everything else, so text is stored verbatim (``<5% churn`` is fine).

Versioning: ``schema_version`` is bumped whenever the stored shape changes, and an
upgrade function is registered in ``_MIGRATIONS``. Always load stored JSON through
``load_resume`` so old documents are upgraded before validation.
"""

import uuid
from collections.abc import Callable, Iterator
from typing import Annotated, Any, Literal

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

CURRENT_SCHEMA_VERSION: Literal[1] = 1  # bump together with the Literal below

# --- primitives ---------------------------------------------------------------

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
"""Single-line plain text: names, titles, organisations, locations."""

RichText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
"""Inline markup: **bold**, *italic*, [label](url). See module docstring."""

PartialDate = Annotated[
    str,
    StringConstraints(strip_whitespace=True, pattern=r"^\d{4}(-(0[1-9]|1[0-2]))?$"),
]
"""``YYYY`` or ``YYYY-MM``. Resumes rarely need day precision."""


def new_id() -> uuid.UUID:
    return uuid.uuid4()


class _Model(BaseModel):
    # forbid: unknown keys (e.g. from a malformed AI patch) are an error, not ignored.
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class _Node(_Model):
    id: uuid.UUID = Field(default_factory=new_id)


class Bullet(_Node):
    text: RichText = Field(min_length=1)


class _DatedEntry(_Node):
    start_date: PartialDate | None = None
    end_date: PartialDate | None = None
    current: bool = False
    """True for an ongoing role/course; ``end_date`` must then be empty."""

    @model_validator(mode="after")
    def _check_dates(self) -> "_DatedEntry":
        if self.current and self.end_date:
            raise ValueError("an entry marked current cannot have an end_date")
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date is before start_date")
        return self


# --- contact --------------------------------------------------------------------


class ContactLink(_Node):
    label: ShortText = Field(min_length=1)  # e.g. "LinkedIn", "GitHub", "Portfolio"
    url: AnyHttpUrl


class Contact(_Node):
    name: ShortText = ""
    headline: ShortText = ""  # e.g. "Senior Product Manager"
    email: EmailStr | None = None
    phone: ShortText = ""
    location: ShortText = ""
    links: list[ContactLink] = Field(default_factory=list)


# --- section entries --------------------------------------------------------------


class ExperienceEntry(_DatedEntry):
    title: ShortText = ""
    organization: ShortText = ""
    location: ShortText = ""
    bullets: list[Bullet] = Field(default_factory=list)


class EducationEntry(_DatedEntry):
    institution: ShortText = ""
    degree: ShortText = ""
    field_of_study: ShortText = ""
    location: ShortText = ""
    grade: ShortText = ""  # GPA, classification, etc.
    bullets: list[Bullet] = Field(default_factory=list)


class SkillGroup(_Node):
    category: ShortText = ""  # optional heading, e.g. "Languages"
    skills: list[ShortText] = Field(default_factory=list)

    @field_validator("skills")
    @classmethod
    def _no_blank_skills(cls, v: list[str]) -> list[str]:
        if any(not s for s in v):
            raise ValueError("skills cannot be blank")
        return v


class ProjectEntry(_DatedEntry):
    name: ShortText = ""
    role: ShortText = ""
    url: AnyHttpUrl | None = None
    bullets: list[Bullet] = Field(default_factory=list)


class CertificationEntry(_Node):
    name: ShortText = ""
    issuer: ShortText = ""
    issued: PartialDate | None = None
    expires: PartialDate | None = None
    credential_id: ShortText = ""
    url: AnyHttpUrl | None = None


class CustomEntry(_DatedEntry):
    """Generic entry for user-defined sections (volunteering, awards, publications…)."""

    heading: ShortText = ""
    subheading: ShortText = ""
    location: ShortText = ""
    bullets: list[Bullet] = Field(default_factory=list)


# --- sections ---------------------------------------------------------------------


class _Section(_Node):
    title: ShortText = Field(min_length=1)


class SummarySection(_Section):
    type: Literal["summary"] = "summary"
    title: ShortText = Field(default="Summary", min_length=1)
    content: RichText = ""


class ExperienceSection(_Section):
    type: Literal["experience"] = "experience"
    title: ShortText = Field(default="Experience", min_length=1)
    entries: list[ExperienceEntry] = Field(default_factory=list)


class EducationSection(_Section):
    type: Literal["education"] = "education"
    title: ShortText = Field(default="Education", min_length=1)
    entries: list[EducationEntry] = Field(default_factory=list)


class SkillsSection(_Section):
    type: Literal["skills"] = "skills"
    title: ShortText = Field(default="Skills", min_length=1)
    entries: list[SkillGroup] = Field(default_factory=list)


class ProjectsSection(_Section):
    type: Literal["projects"] = "projects"
    title: ShortText = Field(default="Projects", min_length=1)
    entries: list[ProjectEntry] = Field(default_factory=list)


class CertificationsSection(_Section):
    type: Literal["certifications"] = "certifications"
    title: ShortText = Field(default="Certifications", min_length=1)
    entries: list[CertificationEntry] = Field(default_factory=list)


class CustomSection(_Section):
    type: Literal["custom"] = "custom"
    entries: list[CustomEntry] = Field(default_factory=list)


AnySection = (
    SummarySection
    | ExperienceSection
    | EducationSection
    | SkillsSection
    | ProjectsSection
    | CertificationsSection
    | CustomSection
)
Section = Annotated[AnySection, Field(discriminator="type")]
SectionType = Literal[
    "summary", "experience", "education", "skills", "projects", "certifications", "custom"
]

# --- document ---------------------------------------------------------------------


class ResumeDocument(_Model):
    schema_version: Literal[1] = CURRENT_SCHEMA_VERSION
    contact: Contact = Field(default_factory=Contact)
    sections: list[Section] = Field(default_factory=list)
    """Canonical order. Per-version display order lives in ``ResumeSettings``."""

    @model_validator(mode="after")
    def _ids_unique(self) -> "ResumeDocument":
        seen: set[uuid.UUID] = set()
        for node in iter_nodes(self):
            if node.id in seen:
                raise ValueError(f"duplicate id {node.id}")
            seen.add(node.id)
        return self

    def section_ids(self) -> list[uuid.UUID]:
        return [s.id for s in self.sections]

    def find(self, node_id: uuid.UUID) -> "_Node | None":
        return next((n for n in iter_nodes(self) if n.id == node_id), None)


def iter_nodes(doc: ResumeDocument) -> Iterator[_Node]:
    """Yield every ID-bearing node: contact, links, sections, entries, bullets."""
    yield doc.contact
    yield from doc.contact.links
    for section in doc.sections:
        yield section
        for entry in getattr(section, "entries", []):
            yield entry
            yield from getattr(entry, "bullets", [])


# --- per-version presentation settings ------------------------------------------------


class ResumeSettings(_Model):
    section_order: list[uuid.UUID] = Field(default_factory=list)
    """Display order. Sections missing from the list render after, in canonical order."""
    hidden_ids: set[uuid.UUID] = Field(default_factory=set)
    """Hidden sections or entries — kept in the data, not rendered or exported."""
    locked_section_ids: set[uuid.UUID] = Field(default_factory=set)
    """Excluded from AI editing (still readable as context)."""
    page_limit: int | None = Field(default=None, ge=1, le=10)
    template: ShortText = "classic"

    def check_against(self, doc: ResumeDocument) -> None:
        """Raise ValueError if settings reference IDs that don't exist in ``doc``."""
        section_ids = set(doc.section_ids())
        entry_ids = {e.id for s in doc.sections for e in getattr(s, "entries", [])}
        if len(self.section_order) != len(set(self.section_order)):
            raise ValueError("section_order contains duplicates")
        problems = {
            "section_order": set(self.section_order) - section_ids,
            "hidden_ids": self.hidden_ids - section_ids - entry_ids,
            "locked_section_ids": self.locked_section_ids - section_ids,
        }
        bad = {k: sorted(map(str, v)) for k, v in problems.items() if v}
        if bad:
            raise ValueError(f"settings reference unknown ids: {bad}")

    def ordered_sections(self, doc: ResumeDocument) -> list[AnySection]:
        """Sections in display order (ignoring visibility)."""
        by_id = {s.id: s for s in doc.sections}
        ordered = [by_id[i] for i in self.section_order if i in by_id]
        listed = set(self.section_order)
        return ordered + [s for s in doc.sections if s.id not in listed]


# --- loading & versioning -------------------------------------------------------------

# Maps a stored schema_version to a function upgrading raw JSON to version + 1.
_MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}


def load_resume(data: dict[str, Any]) -> ResumeDocument:
    """Upgrade stored JSON to the current schema version, then validate it."""
    version = data.get("schema_version", CURRENT_SCHEMA_VERSION)
    if not isinstance(version, int) or version > CURRENT_SCHEMA_VERSION or version < 1:
        raise ValueError(f"unsupported resume schema_version: {version!r}")
    while version < CURRENT_SCHEMA_VERSION:
        data = _MIGRATIONS[version](data)
        version += 1
        data["schema_version"] = version
    return ResumeDocument.model_validate(data)


def dump_resume(doc: ResumeDocument) -> dict[str, Any]:
    """JSON-safe dict for storage (round-trips through ``load_resume``)."""
    return doc.model_dump(mode="json")
