"""Structured output for tailoring (RE-25/26), converted to EditPatch for review.

Field values are a list of {name, value} pairs (not an open object) so the schema works
with structured outputs; ``to_patches`` turns them into the editor-form dicts that
``EditPatch`` / ``apply_patch`` validate against the same whitelist as the editor.
"""

import uuid
from typing import Literal

from pydantic import BaseModel, Field

from app.resume.patch import EditPatch


class TailorField(BaseModel):
    name: str = Field(description="field name exactly as in <resume_json>, e.g. text, title")
    value: str = Field(description="new value; for skills a comma-separated list")


class TailorPatch(BaseModel):
    op: Literal["replace", "insert", "delete"]
    target_id: str = Field(description="id from <resume_json>")
    fields: list[TailorField]
    bullets: list[str] = Field(description="insert of an entry only; otherwise []")
    reason: str = Field(description="why this change helps for this job, one sentence")
    vault_item_id: str = Field(description="id from a [vault:<id>] line if used, else ''")


class TailorPlanItem(BaseModel):
    target_id: str = Field(description="section/entry/bullet id the change is about")
    summary: str = Field(description="what will change and why")


class TailorOutput(BaseModel):
    plan: list[TailorPlanItem] = Field(description="decided first: what to change and why")
    patches: list[TailorPatch]
    gaps: list[str] = Field(
        description="job requirements the user's data doesn't show; reported, never written in"
    )


def to_patches(out: TailorOutput) -> tuple[list[EditPatch], list[str]]:
    """(valid EditPatches, notes about patches that couldn't be read)."""
    patches: list[EditPatch] = []
    notes: list[str] = []
    for p in out.patches:
        try:
            target = uuid.UUID(p.target_id)
        except ValueError:
            notes.append(f"Skipped a change with an unknown target ({p.reason[:80]}).")
            continue
        vault_id: uuid.UUID | None
        try:
            vault_id = uuid.UUID(p.vault_item_id) if p.vault_item_id else None
        except ValueError:
            vault_id = None
        fields: dict[str, str | bool | list[str]] = {}
        for f in p.fields:
            fields[f.name] = f.value
        patches.append(
            EditPatch(
                op=p.op,
                target_id=target,
                fields=fields,
                bullets=p.bullets,
                reason=p.reason,
                vault_item_id=vault_id,
            )
        )
    return patches, notes
