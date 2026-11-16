"""RE-41: copy resume content into the career vault, so removing it from a resume never
loses it.

Imports copy everything automatically; after that, copying only happens when the user
asks (per entry or for the whole resume). One vault item per role, school, project,
certification, custom entry and skill; bullets go into the item's notes. Items are
tagged ``from-resume`` plus the section type, and an item whose kind and title already
exist in the user's vault is skipped, so saving twice never duplicates anything.
"""

import uuid
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.vault import VaultItem
from app.resume.richtext import to_plain
from app.schemas.resume import (
    AnySection,
    Bullet,
    CertificationEntry,
    CustomEntry,
    EducationEntry,
    ExperienceEntry,
    ProjectEntry,
    ResumeDocument,
    SkillGroup,
    SummarySection,
)
from app.schemas.vault import VaultItemIn
from app.vault import repo

FROM_RESUME_TAG = "from-resume"
TITLE_MAX = 200
NOTES_MAX = 4000


@dataclass(frozen=True)
class SaveResult:
    added: int
    skipped: int

    def message(self) -> str:
        if not self.added and not self.skipped:
            return "Nothing to save yet."
        parts = []
        if self.added:
            parts.append(f"{self.added} item{'s' if self.added != 1 else ''} saved to your vault")
        if self.skipped:
            parts.append(f"{self.skipped} already there")
        text = ", ".join(parts)
        return text[0].upper() + text[1:] + "."


def _join(*parts: str, sep: str = ", ") -> str:
    return sep.join(p.strip() for p in parts if p and p.strip())


def _bullet_notes(bullets: list[Bullet], *extra: str) -> str:
    lines = [e for e in extra if e]
    lines += [f"- {to_plain(b.text)}" for b in bullets if to_plain(b.text).strip()]
    return "\n".join(lines)


def _item(
    kind: str,
    title: str,
    notes: str = "",
    start: str | None = None,
    end: str | None = None,
    tags: tuple[str, ...] = (),
) -> VaultItemIn | None:
    title = " ".join(title.split())[:TITLE_MAX]
    if not title:
        return None  # an empty entry has nothing worth keeping
    data = {
        "kind": kind,
        "title": title,
        "notes": notes[:NOTES_MAX],
        "start_date": start,
        "end_date": end,
        "tags": [FROM_RESUME_TAG, *tags],
    }
    try:
        return VaultItemIn.model_validate(data)
    except ValidationError:  # e.g. dates out of order: keep the item, drop the dates
        return VaultItemIn.model_validate({**data, "start_date": None, "end_date": None})


def items_from_entry(entry: BaseModel, section: AnySection) -> list[VaultItemIn]:
    """Vault items for one resume entry (a skill group gives one item per skill)."""
    tag = section.type if section.type != "custom" else section.title.lower()
    item: VaultItemIn | None = None
    if isinstance(entry, ExperienceEntry):
        title = (
            _join(entry.title, entry.organization, sep=" at ")
            if entry.title
            else entry.organization
        )
        item = _item(
            "other",
            title,
            _bullet_notes(entry.bullets, entry.location),
            entry.start_date,
            entry.end_date,
            (tag,),
        )
    elif isinstance(entry, EducationEntry):
        degree = _join(entry.degree, entry.field_of_study, sep=" in ")
        title = _join(degree, entry.institution, sep=", ") if degree else entry.institution
        extra = _join(entry.location, f"Grade: {entry.grade}" if entry.grade else "")
        item = _item(
            "other",
            title,
            _bullet_notes(entry.bullets, extra),
            entry.start_date,
            entry.end_date,
            (tag,),
        )
    elif isinstance(entry, ProjectEntry):
        extra = _join(f"Role: {entry.role}" if entry.role else "", str(entry.url or ""))
        item = _item(
            "project",
            entry.name,
            _bullet_notes(entry.bullets, extra),
            entry.start_date,
            entry.end_date,
            (tag,),
        )
    elif isinstance(entry, CertificationEntry):
        extra = _join(
            f"Credential ID: {entry.credential_id}" if entry.credential_id else "",
            str(entry.url or ""),
        )
        item = _item(
            "other",
            _join(entry.name, entry.issuer, sep=", "),
            extra,
            entry.issued,
            entry.expires,
            (tag,),
        )
    elif isinstance(entry, CustomEntry):
        title = _join(entry.heading, entry.subheading, sep=", ")
        item = _item(
            "other",
            title,
            _bullet_notes(entry.bullets, entry.location),
            entry.start_date,
            entry.end_date,
            (tag,),
        )
    elif isinstance(entry, SkillGroup):
        group = (entry.category.lower(),) if entry.category else ()
        skills = [_item("skill", s, tags=(tag, *group)) for s in entry.skills]
        return [s for s in skills if s is not None]
    return [item] if item is not None else []


def items_from_section(section: AnySection) -> list[VaultItemIn]:
    if isinstance(section, SummarySection):
        text = to_plain(section.content).strip()
        if not text:
            return []
        title = text if len(text) <= 80 else text[:77].rstrip() + "…"
        item = _item("other", title, text, tags=("summary",))
        return [item] if item is not None else []
    return [i for entry in section.entries for i in items_from_entry(entry, section)]


def items_from_doc(doc: ResumeDocument) -> list[VaultItemIn]:
    return [i for section in doc.sections for i in items_from_section(section)]


def items_for_node(doc: ResumeDocument, node_id: uuid.UUID) -> list[VaultItemIn] | None:
    """Items for a section or an entry; None if ``node_id`` is neither."""
    for section in doc.sections:
        if section.id == node_id:
            return items_from_section(section)
        for entry in getattr(section, "entries", []):
            if entry.id == node_id:
                return items_from_entry(entry, section)
    return None


def _key(kind: str, title: str) -> tuple[str, str]:
    return kind, " ".join(title.split()).casefold()


async def save_items(
    session: AsyncSession, user_id: uuid.UUID, items: list[VaultItemIn]
) -> SaveResult:
    """Add ``items`` to the user's vault in one transaction, skipping duplicates."""
    seen = {_key(i.kind, i.title) for i in await repo.all_items(session, user_id)}
    added = skipped = 0
    for data in items:
        key = _key(data.kind, data.title)
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        session.add(VaultItem(user_id=user_id, **data.model_dump()))
        added += 1
    await session.commit()
    return SaveResult(added, skipped)
