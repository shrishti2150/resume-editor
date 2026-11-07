"""Build what the chat model sees: system prompt, trimmed history, resume context.

* The current resume goes in every turn as compact JSON (with IDs, so the model can
  target edits; empty fields dropped to save tokens; hidden/locked flags inline).
* Older history is trimmed to a character budget, oldest first, and the model is told
  when that happened, so it never silently loses track.
* Vault and LinkedIn context plug in through ``ExtraContext``; their stories (RE-10,
  RE-9) provide the data. Until then they're always empty.
"""

import json
from dataclasses import dataclass, field
from typing import Any

from app.ai.prompts import load_prompt
from app.schemas.resume import ResumeDocument, ResumeSettings, dump_resume

CHAT_PROMPT = "chat_v1"
HISTORY_CHAR_BUDGET = 24_000
MAX_RESUME_JSON_CHARS = 80_000
TRIMMED_NOTE = (
    "Earlier messages in this conversation were omitted to keep context small. "
    "If the user refers to something you can't see, ask them to repeat it."
)


@dataclass(frozen=True)
class HistoryItem:
    role: str  # "user" | "assistant"
    content: str


@dataclass(frozen=True)
class ExtraContext:
    """Optional, user-enabled context. Both are untrusted, user-provided data."""

    vault: str = ""
    linkedin: str = ""


@dataclass
class ChatRequest:
    system: str
    messages: list[dict[str, Any]]
    trimmed: bool = False
    sizes: dict[str, int] = field(default_factory=dict)


class ContextTooLarge(ValueError):
    pass


def _compact(value: Any) -> Any:  # Any: arbitrary JSON
    if isinstance(value, dict):
        out = {k: _compact(v) for k, v in value.items()}
        return {k: v for k, v in out.items() if v not in ("", None, [], {}, False)}
    if isinstance(value, list):
        return [_compact(v) for v in value]
    return value


def resume_context(doc: ResumeDocument, settings: ResumeSettings) -> str:
    """Compact JSON of the resume, with display order and hidden/locked flags."""
    data = dump_resume(doc)
    by_id = {s["id"]: s for s in data["sections"]}
    ordered = [by_id[str(s.id)] for s in settings.ordered_sections(doc)]
    hidden = {str(i) for i in settings.hidden_ids}
    locked = {str(i) for i in settings.locked_section_ids}
    for section in ordered:
        if section["id"] in hidden:
            section["hidden"] = True
        if section["id"] in locked:
            section["locked"] = True
        for entry in section.get("entries", []):
            if entry["id"] in hidden:
                entry["hidden"] = True
    data["sections"] = ordered
    data.pop("schema_version", None)
    text = json.dumps(_compact(data), ensure_ascii=False, separators=(",", ":"))
    if len(text) > MAX_RESUME_JSON_CHARS:
        raise ContextTooLarge("This resume is too large for the assistant to read in full.")
    return text


def _trim(history: list[HistoryItem]) -> tuple[list[HistoryItem], bool]:
    kept: list[HistoryItem] = []
    used = 0
    for item in reversed(history):
        used += len(item.content)
        if used > HISTORY_CHAR_BUDGET and kept:
            break
        kept.append(item)
    kept.reverse()
    # The conversation sent to the model must start with a user turn.
    while kept and kept[0].role != "user":
        kept.pop(0)
    return kept, len(kept) < len(history)


def build_chat_request(
    *,
    doc: ResumeDocument,
    settings: ResumeSettings,
    history: list[HistoryItem],
    user_message: str,
    extra: ExtraContext | None = None,
) -> ChatRequest:
    """``history`` is earlier turns (oldest first), excluding ``user_message``."""
    extra = extra or ExtraContext()
    kept, trimmed = _trim(history)
    resume_json = resume_context(doc, settings)

    blocks = [f"<resume_json>\n{resume_json}\n</resume_json>"]
    if extra.vault:
        blocks.append(f"<vault>\n{extra.vault}\n</vault>")
    if extra.linkedin:
        blocks.append(f"<linkedin>\n{extra.linkedin}\n</linkedin>")
    blocks.append(f"<user_message>\n{user_message}\n</user_message>")

    messages: list[dict[str, Any]] = [{"role": h.role, "content": h.content} for h in kept]
    messages.append({"role": "user", "content": "\n\n".join(blocks)})

    system = load_prompt(CHAT_PROMPT)
    if trimmed:
        system = f"{system}\n\n{TRIMMED_NOTE}"
    return ChatRequest(
        system=system,
        messages=messages,
        trimmed=trimmed,
        sizes={
            "resume_chars": len(resume_json),
            "history_messages": len(kept),
            "history_dropped": len(history) - len(kept),
        },
    )
