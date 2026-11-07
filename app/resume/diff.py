"""Compare two resume documents section by section, matching nodes by stable ID.

Because every section, entry and bullet keeps its UUID across edits, a reworded
bullet shows as a word-level change of *that* bullet rather than a delete + add.
"""

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from markupsafe import Markup, escape
from pydantic import BaseModel

from app.resume.fields import display_value, specs_for
from app.resume.patch import _word_diff
from app.schemas.resume import ResumeDocument

Status = Literal["added", "removed", "changed", "unchanged"]


@dataclass
class DiffRow:
    label: str
    html: Markup


@dataclass
class SectionDiff:
    title: str
    status: Status
    rows: list[DiffRow] = field(default_factory=list)


def _values(node: BaseModel) -> dict[str, str]:
    """Editable fields as display strings (checkboxes as Yes/empty)."""
    out: dict[str, str] = {}
    for spec in specs_for(node):
        value = display_value(node, spec)
        out[spec.label] = ("Yes" if value else "") if spec.kind == "checkbox" else str(value)
    return out


def _summary(node: BaseModel) -> str:
    return " · ".join(v for v in _values(node).values() if v)


def _ins(text: str) -> Markup:
    return Markup(f"<ins>{escape(text)}</ins>")  # noqa: S704


def _del(text: str) -> Markup:
    return Markup(f"<del>{escape(text)}</del>")  # noqa: S704


def _field_rows(prefix: str, a: BaseModel, b: BaseModel) -> list[DiffRow]:
    va, vb = _values(a), _values(b)
    return [
        DiffRow(f"{prefix}{label}", _word_diff(va.get(label, ""), vb.get(label, "")))
        for label in dict.fromkeys([*va, *vb])
        if va.get(label, "") != vb.get(label, "")
    ]


def _children(node: Any, key: str) -> dict[uuid.UUID, Any]:  # Any: entries/bullets/links
    return {c.id: c for c in getattr(node, key, [])}


def _list_rows(prefix: str, a: Any, b: Any, key: str, noun: str) -> list[DiffRow]:
    """Rows for a child list (entries / bullets / links), matched by ID."""
    ca, cb = _children(a, key), _children(b, key)
    rows: list[DiffRow] = []
    for cid in dict.fromkeys([*ca, *cb]):
        if cid not in cb:
            rows.append(DiffRow(f"{prefix}{noun} removed", _del(_summary(ca[cid]))))
        elif cid not in ca:
            rows.append(DiffRow(f"{prefix}{noun} added", _ins(_summary(cb[cid]))))
        else:
            rows.extend(_field_rows(prefix, ca[cid], cb[cid]))
            if key == "entries":
                label = _summary(cb[cid])[:40] or noun
                rows.extend(_list_rows(f"{label} › ", ca[cid], cb[cid], "bullets", "Bullet"))
    if [c for c in ca if c in cb] != [c for c in cb if c in ca]:
        rows.append(DiffRow(f"{prefix}{noun}s", Markup("<em>reordered</em>")))
    return rows


def _added_rows(section: Any) -> list[DiffRow]:  # Any: any section type
    """Everything in a newly added section, shown as insertions."""
    if not hasattr(section, "entries"):
        text = _summary(section)
        return [DiffRow("Content", _ins(text))] if text else []
    rows = []
    for entry in section.entries:
        rows.append(DiffRow("Entry added", _ins(_summary(entry))))
        rows.extend(DiffRow("Bullet added", _ins(b.text)) for b in getattr(entry, "bullets", []))
    return rows


def compare(a: ResumeDocument, b: ResumeDocument) -> list[SectionDiff]:
    """Differences from ``a`` (older) to ``b`` (newer), contact first, then sections."""
    out: list[SectionDiff] = []
    contact_rows = _field_rows("", a.contact, b.contact) + _list_rows(
        "", a.contact, b.contact, "links", "Link"
    )
    out.append(SectionDiff("Contact", "changed" if contact_rows else "unchanged", contact_rows))

    sa = {s.id: s for s in a.sections}
    sb = {s.id: s for s in b.sections}
    for sid in dict.fromkeys([*(s.id for s in b.sections), *(s.id for s in a.sections)]):
        if sid not in sb:
            out.append(SectionDiff(sa[sid].title, "removed"))
            continue
        if sid not in sa:
            out.append(SectionDiff(sb[sid].title, "added", _added_rows(sb[sid])))
            continue
        rows = _field_rows("", sa[sid], sb[sid])
        if hasattr(sb[sid], "entries"):
            rows += _list_rows("", sa[sid], sb[sid], "entries", "Entry")
        out.append(SectionDiff(sb[sid].title, "changed" if rows else "unchanged", rows))

    order_a = [s for s in sa if s in sb]
    order_b = [s for s in sb if s in sa]
    if order_a != order_b:
        out.append(
            SectionDiff(
                "Section order",
                "changed",
                [DiffRow("", Markup("<em>Sections were reordered.</em>"))],
            )
        )
    return out


def has_changes(diffs: list[SectionDiff]) -> bool:
    return any(d.status != "unchanged" for d in diffs)
