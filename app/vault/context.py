"""Vault items as compact text for AI context, within a size budget."""

from app.models.vault import VaultItem
from app.schemas.vault import VAULT_KINDS

VAULT_CHAR_BUDGET = 12_000


def item_line(item: VaultItem) -> str:
    when = ""
    if item.start_date or item.end_date:
        when = f" ({item.start_date or '?'}–{item.end_date or ''})".replace("–)", ")")
    tags = f" #{' #'.join(item.tags)}" if item.tags else ""
    notes = f": {' '.join(item.notes.split())}" if item.notes else ""
    kind = VAULT_KINDS.get(item.kind, item.kind)
    return f"- [vault:{item.id}] {kind}: {item.title}{when}{tags}{notes}"


def vault_text(items: list[VaultItem], budget: int = VAULT_CHAR_BUDGET) -> str:
    """Newest-edited items first; stops at the budget and says how many were left out."""
    lines: list[str] = []
    used = 0
    for i, item in enumerate(items):
        line = item_line(item)
        if used + len(line) > budget and lines:
            lines.append(f"({len(items) - i} more vault items omitted for length)")
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)
