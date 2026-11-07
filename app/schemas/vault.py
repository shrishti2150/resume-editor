"""Validated input for vault items."""

from typing import Annotated, Literal

from pydantic import BaseModel, StringConstraints, field_validator, model_validator

from app.schemas.resume import PartialDate

VaultKind = Literal["achievement", "project", "metric", "skill", "other"]
VAULT_KINDS: dict[str, str] = {
    "achievement": "Achievement",
    "project": "Project",
    "metric": "Metric",
    "skill": "Skill",
    "other": "Other",
}
MAX_TAGS = 20


class VaultItemIn(BaseModel):
    kind: VaultKind
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)] = ""
    start_date: PartialDate | None = None
    end_date: PartialDate | None = None
    tags: list[str] = []

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def _blank_date(cls, v: object) -> object:
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("tags", mode="before")
    @classmethod
    def _parse_tags(cls, v: object) -> object:
        """Accept "a, b, c" from forms; normalise to unique lowercase tags."""
        raw = v.split(",") if isinstance(v, str) else v
        if not isinstance(raw, list):
            return v
        tags: list[str] = []
        for tag in raw:
            clean = " ".join(str(tag).strip().lower().lstrip("#").split())
            if clean and clean not in tags:
                tags.append(clean[:40])
        if len(tags) > MAX_TAGS:
            raise ValueError(f"at most {MAX_TAGS} tags")
        return tags

    @model_validator(mode="after")
    def _dates_in_order(self) -> "VaultItemIn":
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("end date is before start date")
        return self
