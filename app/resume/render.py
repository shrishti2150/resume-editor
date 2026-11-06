"""The single resume renderer shared by the live preview and (RE-32) PDF export.

Hidden sections/entries are skipped and sections follow ``settings.section_order``.
"""

from functools import lru_cache
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from app.resume.richtext import render_inline
from app.schemas.resume import ResumeDocument, ResumeSettings

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "resume_render"
TEMPLATES = {"classic"}


def _date_range(entry: object) -> str:
    start = getattr(entry, "start_date", None)
    end = getattr(entry, "end_date", None)
    current = getattr(entry, "current", False)
    end_label = "Present" if current else (end or "")
    if start and end_label:
        return f"{_fmt(start)} – {_fmt(end_label)}"
    return _fmt(start or end_label)


_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _fmt(value: str) -> str:
    """'2022-03' -> 'Mar 2022'; '2022' and 'Present' unchanged."""
    if len(value) == 7 and value[4] == "-":
        return f"{_MONTHS[int(value[5:]) - 1]} {value[:4]}"
    return value


@lru_cache
def _env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        autoescape=select_autoescape(default=True),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["rich"] = render_inline
    env.filters["date_range"] = _date_range
    env.filters["fmt_date"] = _fmt
    return env


def visible_sections(doc: ResumeDocument, settings: ResumeSettings) -> list[object]:
    return [s for s in settings.ordered_sections(doc) if s.id not in settings.hidden_ids]


def render_resume(doc: ResumeDocument, settings: ResumeSettings) -> Markup:
    """Resume body HTML (with its stylesheet), safe to embed in a page."""
    template = settings.template if settings.template in TEMPLATES else "classic"
    html = (
        _env()
        .get_template(f"{template}.html")
        .render(
            doc=doc,
            sections=visible_sections(doc, settings),
            hidden=settings.hidden_ids,
        )
    )
    return Markup(html)  # noqa: S704 - autoescaped template output
