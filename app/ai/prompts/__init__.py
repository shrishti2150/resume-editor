"""Versioned prompt files. Load by name, e.g. ``load_prompt("import_resume_v1")``."""

from functools import cache
from pathlib import Path

_DIR = Path(__file__).resolve().parent


@cache
def load_prompt(name: str) -> str:
    return (_DIR / f"{name}.md").read_text(encoding="utf-8").strip()
