"""What's on LinkedIn but missing from a resume (RE-35). Deterministic, no AI.

Items are identified by stable keys into the confirmed profile so "add" actions can
refer to them: ``role:<i>``, ``skill:<name>``, ``achievement:<i>:<j>`` (line j of role
i's description) and ``other:<j>``.
"""

import re
import uuid
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from app.resume.richtext import to_plain
from app.schemas.linkedin import LinkedInPosition, LinkedInProfileData
from app.schemas.resume import ExperienceSection, ResumeDocument, SkillsSection

ROLE_MATCH = 0.75  # company+title similarity at which a role counts as present
TEXT_MATCH = 0.6  # bullet similarity at which an achievement counts as present
_DATE = re.compile(r"^\d{4}(-(0[1-9]|1[0-2]))?$")


def norm(text: str) -> str:
    """Lowercase words; keeps '.' inside terms (node.js) but not at word edges ("SQL.")."""
    raw = re.sub(r"[^a-z0-9+#.% ]", " ", to_plain(text).lower()).split()
    words = (w.strip(".") for w in raw)
    return " ".join(w for w in words if w)


def similar(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 1.0
    return SequenceMatcher(a=a, b=b, autojunk=False).ratio()


def clean_date(value: str) -> str | None:
    value = value.strip()
    return value if _DATE.match(value) else None


def description_lines(position: LinkedInPosition) -> list[str]:
    """A role description split into achievement-sized lines (bullet symbols removed)."""
    lines = []
    for raw in position.description.splitlines():
        line = raw.strip().lstrip("-•*·–").strip()
        if len(line) >= 12:
            lines.append(line)
    return lines


@dataclass
class MissingRole:
    key: str
    position: LinkedInPosition


@dataclass
class MissingAchievement:
    key: str
    text: str
    role: str  # "Title, Company" it came from ("" for other)
    role_in_resume: bool  # can be added as a bullet to that resume entry


@dataclass
class MissingReport:
    roles: list[MissingRole] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    achievements: list[MissingAchievement] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.roles or self.skills or self.achievements)


def _resume_entries(doc: ResumeDocument) -> list[tuple[str, list[str]]]:
    """(title + organization, bullet texts) for every experience entry."""
    out = []
    for section in doc.sections:
        if isinstance(section, ExperienceSection):
            for e in section.entries:
                out.append((f"{e.title} {e.organization}", [b.text for b in e.bullets]))
    return out


def matching_entry_id(doc: ResumeDocument, position: LinkedInPosition) -> uuid.UUID | None:
    """The resume experience entry for this LinkedIn role, if any."""
    best: uuid.UUID | None = None
    best_score = 0.0
    for section in doc.sections:
        if isinstance(section, ExperienceSection):
            for e in section.entries:
                score = similar(
                    f"{position.title} {position.company}", f"{e.title} {e.organization}"
                )
                if score > best_score:
                    best, best_score = e.id, score
    return best if best_score >= ROLE_MATCH else None


def _resume_skills(doc: ResumeDocument) -> set[str]:
    skills: set[str] = set()
    for section in doc.sections:
        if isinstance(section, SkillsSection):
            for group in section.entries:
                skills.update(norm(s) for s in group.skills)
    return skills


def _all_resume_text(doc: ResumeDocument) -> str:
    return norm(" ".join(str(v) for v in doc.model_dump(mode="json").values()))


def missing_from_resume(doc: ResumeDocument, profile: LinkedInProfileData) -> MissingReport:
    report = MissingReport()
    entries = _resume_entries(doc)
    bullets = [b for _, bs in entries for b in bs]
    for i, p in enumerate(profile.positions):
        in_resume = any(
            similar(f"{p.title} {p.company}", label) >= ROLE_MATCH for label, _ in entries
        )
        if not in_resume:
            # Adding the role brings its description lines along as bullets.
            report.roles.append(MissingRole(f"role:{i}", p))
            continue
        for j, line in enumerate(description_lines(p)):
            if not any(similar(line, b) >= TEXT_MATCH for b in bullets):
                report.achievements.append(
                    MissingAchievement(
                        f"achievement:{i}:{j}",
                        line,
                        ", ".join(v for v in (p.title, p.company) if v),
                        in_resume,
                    )
                )
    skills, text = _resume_skills(doc), _all_resume_text(doc)
    for skill in profile.skills:
        n = norm(skill)
        if n and n not in skills and f" {n} " not in f" {text} ":
            report.skills.append(skill)
    for j, line in enumerate(profile.other):
        if len(line.strip()) >= 12 and not any(similar(line, b) >= TEXT_MATCH for b in bullets):
            report.achievements.append(MissingAchievement(f"other:{j}", line.strip(), "", False))
    return report
