"""One-click adds from LinkedIn into a resume or the vault (RE-35).

Everything copied is the user's own LinkedIn text, verbatim (no AI, nothing invented).
"""

import uuid

from app.linkedin.compare import clean_date, description_lines, matching_entry_id
from app.resume import edit
from app.schemas.linkedin import LinkedInProfileData
from app.schemas.resume import ExperienceSection, ResumeDocument, SkillsSection
from app.schemas.vault import VaultItemIn

LINKEDIN_TAG = "linkedin"


class UnknownItem(ValueError):
    pass


def _parse_key(key: str) -> list[str]:
    parts = key.split(":", 2)
    if parts[0] not in {"role", "skill", "achievement", "other"} or len(parts) < 2:
        raise UnknownItem(key)
    return parts


def _position(profile: LinkedInProfileData, index: str):  # type: ignore[no-untyped-def]
    try:
        return profile.positions[int(index)]
    except (ValueError, IndexError):
        raise UnknownItem(index) from None


def _first(doc: ResumeDocument, cls: type) -> uuid.UUID | None:
    return next((s.id for s in doc.sections if isinstance(s, cls)), None)


def add_to_resume(doc: ResumeDocument, profile: LinkedInProfileData, key: str) -> ResumeDocument:
    parts = _parse_key(key)
    kind = parts[0]
    if kind == "role":
        p = _position(profile, parts[1])
        section_id = _first(doc, ExperienceSection)
        if section_id is None:
            doc, section_id = edit.add_section(doc, "experience")
        doc, entry_id = edit.add_child(doc, section_id)
        start, end = clean_date(p.start_date), clean_date(p.end_date)
        if start and end and end < start:
            end = None
        form = {
            "title": p.title[:200],
            "organization": p.company[:200],
            "location": p.location[:200],
            "start_date": start or "",
            "end_date": "" if p.current else (end or ""),
        }
        if p.current:
            form["current"] = "on"
        doc = edit.update_fields(doc, entry_id, form)
        for line in description_lines(p):
            doc, bullet_id = edit.add_child(doc, entry_id)
            doc = edit.update_fields(doc, bullet_id, {"text": line[:2000]})
        return doc
    if kind == "skill":
        skill = parts[1]
        if skill not in profile.skills:
            raise UnknownItem(key)
        section_id = _first(doc, SkillsSection)
        if section_id is None:
            doc, section_id = edit.add_section(doc, "skills")
        section = next(s for s in doc.sections if s.id == section_id)
        assert isinstance(section, SkillsSection)
        if section.entries:
            group = section.entries[0]
            return edit.update_fields(
                doc,
                group.id,
                {"category": group.category, "skills": ", ".join([*group.skills, skill])},
            )
        doc, group_id = edit.add_child(doc, section_id)
        return edit.update_fields(doc, group_id, {"category": "", "skills": skill})
    if kind == "achievement":
        i, j = parts[1], parts[2] if len(parts) > 2 else ""
        p = _position(profile, i)
        lines = description_lines(p)
        try:
            line = lines[int(j)]
        except (ValueError, IndexError):
            raise UnknownItem(key) from None
        match_id = matching_entry_id(doc, p)
        if match_id is None:
            raise edit.EditError("That role isn't in this resume yet. Add the role first.")
        doc, bullet_id = edit.add_child(doc, match_id)
        return edit.update_fields(doc, bullet_id, {"text": line[:2000]})
    raise edit.EditError("This item can be added to your vault, not straight into the resume.")


def to_vault_item(profile: LinkedInProfileData, key: str) -> VaultItemIn:
    parts = _parse_key(key)
    kind = parts[0]
    if kind == "role":
        p = _position(profile, parts[1])
        start, end = clean_date(p.start_date), None if p.current else clean_date(p.end_date)
        if start and end and end < start:
            end = None
        title = " at ".join(v for v in (p.title, p.company) if v) or "LinkedIn role"
        return VaultItemIn(
            kind="other",
            title=title[:200],
            notes=p.description[:4000],
            start_date=start,
            end_date=end,
            tags=[LINKEDIN_TAG, "role"],
        )
    if kind == "skill":
        if parts[1] not in profile.skills:
            raise UnknownItem(key)
        return VaultItemIn(kind="skill", title=parts[1][:200], tags=[LINKEDIN_TAG])
    if kind == "achievement":
        p = _position(profile, parts[1])
        try:
            line = description_lines(p)[int(parts[2] if len(parts) > 2 else "")]
        except (ValueError, IndexError):
            raise UnknownItem(key) from None
        role = ", ".join(v for v in (p.title, p.company) if v)
        return VaultItemIn(
            kind="achievement",
            title=line[:200],
            notes=(f"{line}\n\nFrom: {role}" if len(line) > 200 else f"From: {role}")[:4000],
            tags=[LINKEDIN_TAG],
        )
    try:
        line = profile.other[int(parts[1])].strip()
    except (ValueError, IndexError):
        raise UnknownItem(key) from None
    return VaultItemIn(
        kind="achievement",
        title=line[:200],
        notes=line if len(line) > 200 else "",
        tags=[LINKEDIN_TAG],
    )
