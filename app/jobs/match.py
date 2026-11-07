"""How well a resume matches a job description (RE-24). Deterministic and explainable.

Only *visible* content counts (hidden sections/entries aren't exported, so a recruiter
or ATS won't see them). A term matches when it appears in the resume as a whole phrase
(case-insensitive, ignoring punctuation and simple plurals), or when every word of a
multi-word term appears.
"""

import re
from dataclasses import dataclass, field

from app.models.vault import VaultItem
from app.resume.render import visible_sections
from app.resume.richtext import to_plain
from app.schemas.job import JDAnalysis
from app.schemas.resume import ResumeDocument, ResumeSettings

SKILL_WEIGHT = 2
KEYWORD_WEIGHT = 1
_STOP = {"and", "or", "of", "the", "a", "an", "in", "with", "for", "to", "on"}


def _norm(text: str) -> str:
    """Lowercase words. Keeps '.', '/', '+', '#' inside terms (node.js, ci/cd, c++, c#) but
    strips sentence punctuation from word edges ("dashboards." -> "dashboards")."""
    raw = re.sub(r"[^a-z0-9+#./ ]", " ", to_plain(text).lower()).split()
    words = (w.strip("./") for w in raw)
    return " ".join(w for w in words if w)


def _variants(word: str) -> set[str]:
    out = {word}
    if len(word) > 3 and word.endswith("s"):
        out.add(word[:-1])
    elif len(word) > 2:
        out.add(word + "s")
    return out


def term_in(term: str, text_norm: str, words: set[str]) -> bool:
    t = _norm(term)
    if not t:
        return False
    padded = f" {text_norm} "
    if any(f" {v} " in padded for v in _variants(t)):
        return True
    parts = [p for p in t.split() if p not in _STOP]
    return len(parts) > 1 and all(_variants(p) & words for p in parts)


def visible_text(doc: ResumeDocument, settings: ResumeSettings) -> str:
    chunks: list[str] = [str(v) for _, v in doc.contact if isinstance(v, str)]
    for section in visible_sections(doc, settings):
        chunks.append(getattr(section, "title", ""))
        chunks.append(getattr(section, "content", ""))
        for entry in getattr(section, "entries", []):
            if entry.id in settings.hidden_ids:
                continue
            for _, value in entry:
                if isinstance(value, str):
                    chunks.append(value)
                elif isinstance(value, list):
                    chunks.extend(
                        v if isinstance(v, str) else getattr(v, "text", "") for v in value
                    )
    return _norm(" ".join(chunks))


@dataclass
class VaultHint:
    term: str
    items: list[VaultItem]


@dataclass
class MatchReport:
    score: int  # 0-100
    matched_skills: list[str] = field(default_factory=list)
    missing_skills: list[str] = field(default_factory=list)
    matched_keywords: list[str] = field(default_factory=list)
    missing_keywords: list[str] = field(default_factory=list)
    vault_hints: list[VaultHint] = field(default_factory=list)
    explanation: list[str] = field(default_factory=list)


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for item in items:
        key = _norm(item)
        if key and key not in seen:
            seen.add(key)
            out.append(item)
    return out


def analyse_match(
    doc: ResumeDocument, settings: ResumeSettings, jd: JDAnalysis, vault: list[VaultItem]
) -> MatchReport:
    text = visible_text(doc, settings)
    words = set(text.split())
    skills = _unique(jd.skills)
    skill_keys = {_norm(s) for s in skills}
    keywords = [k for k in _unique(jd.keywords) if _norm(k) not in skill_keys]

    report = MatchReport(score=0)
    for s in skills:
        (report.matched_skills if term_in(s, text, words) else report.missing_skills).append(s)
    for k in keywords:
        (report.matched_keywords if term_in(k, text, words) else report.missing_keywords).append(k)

    total = SKILL_WEIGHT * len(skills) + KEYWORD_WEIGHT * len(keywords)
    got = SKILL_WEIGHT * len(report.matched_skills) + KEYWORD_WEIGHT * len(report.matched_keywords)
    report.score = round(100 * got / total) if total else 0

    for term in report.missing_skills + report.missing_keywords:
        hits = []
        for item in vault:
            hay = _norm(" ".join([item.title, item.notes, *item.tags]))
            if term_in(term, hay, set(hay.split())):
                hits.append(item)
        if hits:
            report.vault_hints.append(VaultHint(term, hits))

    if total == 0:
        report.explanation.append("The job description had no skills or keywords to compare.")
        return report
    report.explanation.append(
        f"{len(report.matched_skills)} of {len(skills)} skills and "
        f"{len(report.matched_keywords)} of {len(keywords)} keywords appear in the visible resume. "
        f"Skills count double, so the score is {got} of {total} points = {report.score}%."
    )
    if report.missing_skills:
        report.explanation.append(
            "Biggest gains: add the missing skills you genuinely have ("
            + ", ".join(report.missing_skills[:5])
            + ")."
        )
    if report.vault_hints:
        report.explanation.append(
            f"Your vault has evidence for {len(report.vault_hints)} missing "
            f"term{'s' if len(report.vault_hints) != 1 else ''}; see below."
        )
    if settings.hidden_ids:
        report.explanation.append(
            "Hidden sections and entries aren't counted, because they won't be exported."
        )
    report.explanation.append(
        "Only add terms that are true for you: the score measures wording, not ability."
    )
    return report
