"""The single resume renderer shared by the live preview and (RE-32) PDF export.

Every template uses the same single-column, ATS-friendly markup
(``resume_render/_body.html``); a template is only a stylesheet
(``resume_render/<id>.css``, scoped to ``.resume-<id>``). So switching templates can
never drop, reorder or alter content, and preview and export render identical HTML.

Hidden sections/entries are skipped and sections follow ``settings.section_order``.
"""

from dataclasses import dataclass
from functools import cache, lru_cache
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from app.resume.richtext import render_inline
from app.schemas.resume import AnySection, ResumeDocument, ResumeSettings

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "resume_render"


@dataclass(frozen=True)
class TemplateInfo:
    id: str
    label: str
    description: str


TEMPLATES: dict[str, TemplateInfo] = {
    t.id: t
    for t in (
        TemplateInfo("classic", "Classic", "Serif type, centred header, ruled headings."),
        TemplateInfo("modern", "Modern", "Clean sans-serif, left-aligned, accent colour."),
        TemplateInfo("compact", "Compact", "Denser layout to fit more on each page."),
    )
}
DEFAULT_TEMPLATE = "classic"


@cache
def template_css(template_id: str) -> str:
    return (TEMPLATE_DIR / f"{template_id}.css").read_text(encoding="utf-8")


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


# Public names: DOCX export (RE-33) formats dates exactly like the preview.
date_range = _date_range
fmt_date = _fmt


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


def visible_sections(doc: ResumeDocument, settings: ResumeSettings) -> list[AnySection]:
    return [s for s in settings.ordered_sections(doc) if s.id not in settings.hidden_ids]


def render_resume(doc: ResumeDocument, settings: ResumeSettings) -> Markup:
    """Resume body HTML (with its stylesheet), safe to embed in a page."""
    template = settings.template if settings.template in TEMPLATES else DEFAULT_TEMPLATE
    body = (
        _env()
        .get_template("_body.html")
        .render(
            doc=doc,
            sections=visible_sections(doc, settings),
            hidden=settings.hidden_ids,
            template=template,
        )
    )
    # CSS is our own static file, never user input.
    return Markup(f"<style>\n{template_css(template)}</style>\n{body}")  # noqa: S704
