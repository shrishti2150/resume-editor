"""DOCX export (RE-33) with python-docx.

Built for editing elsewhere and for ATS parsers: real Word styles only (Title,
Heading 1, List Bullet, Normal), no text boxes, tables or floating shapes. Content and
order match the preview exactly: the same ``visible_sections`` (hidden sections and
entries are skipped) and the same entry headings and date formatting as
``resume_render/_body.html``. Inline ``**bold**``, ``*italic*`` and ``[label](url)``
become real bold/italic runs and hyperlinks.

Blocking (CPU-bound): call ``build_docx`` from a threadpool.
"""

import io
import re
from dataclasses import dataclass

from docx import Document
from docx.document import Document as DocxDocument
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Length, Pt, RGBColor
from docx.text.paragraph import Paragraph

from app.resume.render import DEFAULT_TEMPLATE, TEMPLATES, date_range, fmt_date, visible_sections
from app.schemas.resume import (
    CertificationsSection,
    EducationSection,
    ExperienceSection,
    ProjectsSection,
    ResumeDocument,
    ResumeSettings,
    SkillsSection,
    SummarySection,
)

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
LINK_COLOR = RGBColor(0x05, 0x63, 0xC1)


@dataclass(frozen=True)
class _Look:
    font: str
    size: float  # body size in pt
    heading_color: RGBColor


# Close to each preview template, using fonts every Word / Google Docs install has.
_LOOKS = {
    "classic": _Look("Georgia", 10.5, RGBColor(0x11, 0x11, 0x11)),
    "modern": _Look("Calibri", 10.5, RGBColor(0x1F, 0x4E, 0x79)),
    "compact": _Look("Calibri", 9.5, RGBColor(0x11, 0x11, 0x11)),
}

# --- inline markup -> runs -------------------------------------------------------------

_LINK = re.compile(r"\[([^\[\]]+)\]\((https?://[^\s()]+)\)")
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_ITALIC = re.compile(r"(?<!\*)\*(?=\S)(.+?)(?<=\S)\*(?!\*)")


@dataclass(frozen=True)
class Run:
    text: str
    bold: bool = False
    italic: bool = False
    url: str | None = None


def _split(text: str, pattern: re.Pattern[str]) -> list[tuple[str, bool]]:
    """Split ``text`` into (piece, matched) using the pattern's first group."""
    out: list[tuple[str, bool]] = []
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            out.append((text[pos : m.start()], False))
        out.append((m.group(1), True))
        pos = m.end()
    if pos < len(text):
        out.append((text[pos:], False))
    return out


def parse_runs(text: str) -> list[Run]:
    """The schema's inline markup as runs (same precedence as ``render_inline``)."""
    runs: list[Run] = []
    for b_text, bold in _split(text, _BOLD):
        for i_text, italic in _split(b_text, _ITALIC):
            pos = 0
            for m in _LINK.finditer(i_text):
                if m.start() > pos:
                    runs.append(Run(i_text[pos : m.start()], bold, italic))
                runs.append(Run(m.group(1), bold, italic, m.group(2)))
                pos = m.end()
            if pos < len(i_text):
                runs.append(Run(i_text[pos:], bold, italic))
    return runs


# --- low-level writers ------------------------------------------------------------------


def _hyperlink(paragraph: Paragraph, url: str, text: str, bold: bool = False) -> None:
    """A real Word hyperlink (python-docx has no public API for this)."""
    r_id = paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    props = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), str(LINK_COLOR))
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    props.append(color)
    props.append(underline)
    if bold:
        props.append(OxmlElement("w:b"))
    run.append(props)
    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    run.append(t)
    link.append(run)
    paragraph._p.append(link)


def _rich(paragraph: Paragraph, text: str) -> None:
    for r in parse_runs(text):
        if r.url:
            _hyperlink(paragraph, r.url, r.text, r.bold)
        else:
            run = paragraph.add_run(r.text)
            run.bold = r.bold or None
            run.italic = r.italic or None


def _space(paragraph: Paragraph, before: float = 0, after: float = 0) -> None:
    fmt = paragraph.paragraph_format
    fmt.space_before = Pt(before)
    fmt.space_after = Pt(after)


class _Writer:
    def __init__(self, look: _Look) -> None:
        self.doc: DocxDocument = Document()
        self.look = look
        section = self.doc.sections[0]
        margin = Pt(54)  # 0.75"
        section.left_margin = section.right_margin = margin
        section.top_margin = section.bottom_margin = Pt(48)
        page_width = section.page_width or Inches(8.5)  # python-docx's default is US Letter
        self.text_width = Length(page_width - 2 * margin)
        self._styles()

    def _font(self, style_name: str, size: float) -> None:
        """Set a style's font, dropping Word's theme-font overrides (which win otherwise)."""
        style = self.doc.styles[style_name]
        style.font.name = self.look.font
        style.font.size = Pt(size)
        fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
        for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
            fonts.attrib.pop(qn(attr), None)
        for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
            fonts.set(qn(attr), self.look.font)

    def _styles(self) -> None:
        styles = self.doc.styles
        self._font("Normal", self.look.size)
        styles["Normal"].paragraph_format.space_after = Pt(2)
        for name, size in (("Title", self.look.size * 2), ("Heading 1", self.look.size + 2)):
            self._font(name, size)
            style = styles[name]
            style.font.color.rgb = self.look.heading_color
            style.font.bold = True
        styles["Title"].paragraph_format.space_after = Pt(2)
        heading = styles["Heading 1"].paragraph_format
        heading.space_before, heading.space_after = Pt(10), Pt(3)
        self._font("List Bullet", self.look.size)
        styles["List Bullet"].paragraph_format.space_after = Pt(1)

    # --- blocks ---------------------------------------------------------------------

    def contact(self, doc: ResumeDocument) -> None:
        c = doc.contact
        if c.name:
            self.doc.add_paragraph(c.name, style="Title")
        if c.headline:
            _space(self.doc.add_paragraph(c.headline), after=2)
        parts: list[tuple[str, str | None]] = []
        if c.email:
            parts.append((str(c.email), f"mailto:{c.email}"))
        parts += [(v, None) for v in (c.phone, c.location) if v]
        parts += [(link.label, str(link.url)) for link in c.links]
        if parts:
            p = self.doc.add_paragraph()
            _space(p, after=4)
            for i, (text, url) in enumerate(parts):
                if i:
                    p.add_run(" · ")
                if url:
                    _hyperlink(p, url, text)
                else:
                    p.add_run(text)

    def heading(self, title: str) -> None:
        self.doc.add_heading(title, level=1)

    def entry_head(
        self, title: str, sub: str, when: str, where: str = "", title_url: str | None = None
    ) -> None:
        """'**Title**, *Sub* — Where' with the dates right-aligned, as in the preview."""
        p = self.doc.add_paragraph()
        _space(p, before=4, after=1)
        p.paragraph_format.keep_with_next = True
        if title_url and title:
            _hyperlink(p, title_url, title, bold=True)
        elif title:
            p.add_run(title).bold = True
        if sub:
            if title:
                p.add_run(", ")
            p.add_run(sub).italic = True
        if where:
            p.add_run(f" — {where}")
        if when:
            p.paragraph_format.tab_stops.add_tab_stop(self.text_width, WD_TAB_ALIGNMENT.RIGHT)
            p.add_run(f"\t{when}")

    def bullets(self, texts: list[str]) -> None:
        for text in texts:
            _rich(self.doc.add_paragraph(style="List Bullet"), text)

    def paragraph(self, text: str, rich: bool = True) -> None:
        p = self.doc.add_paragraph()
        if rich:
            _rich(p, text)
        else:
            p.add_run(text)


def build_docx(doc: ResumeDocument, settings: ResumeSettings) -> bytes:
    template = settings.template if settings.template in TEMPLATES else DEFAULT_TEMPLATE
    w = _Writer(_LOOKS.get(template, _LOOKS[DEFAULT_TEMPLATE]))
    props = w.doc.core_properties
    props.title = f"{doc.contact.name} resume".strip() if doc.contact.name else "Resume"
    props.author = doc.contact.name  # never python-docx's default
    props.comments = props.keywords = ""

    w.contact(doc)
    hidden = settings.hidden_ids
    for s in visible_sections(doc, settings):
        w.heading(s.title)
        if isinstance(s, SummarySection):
            if s.content:
                w.paragraph(s.content)
            continue
        entries = [e for e in getattr(s, "entries", []) if e.id not in hidden]
        for e in entries:
            if isinstance(s, ExperienceSection):
                w.entry_head(e.title, e.organization, date_range(e), e.location)
            elif isinstance(s, EducationSection):
                degree = ", ".join(x for x in (e.degree, e.field_of_study) if x)
                w.entry_head(e.institution, degree, date_range(e), e.location)
                if e.grade:
                    w.paragraph(e.grade, rich=False)
            elif isinstance(s, SkillsSection):
                p = w.doc.add_paragraph()
                if e.category:
                    p.add_run(f"{e.category}: ").bold = True
                p.add_run(", ".join(e.skills))
                continue
            elif isinstance(s, ProjectsSection):
                w.entry_head(e.name, e.role, date_range(e), title_url=str(e.url) if e.url else None)
            elif isinstance(s, CertificationsSection):
                w.entry_head(e.name, e.issuer, fmt_date(e.issued) if e.issued else "")
                continue
            else:
                w.entry_head(e.heading, e.subheading, date_range(e), e.location)
            w.bullets([b.text for b in getattr(e, "bullets", [])])

    out = io.BytesIO()
    w.doc.save(out)
    return out.getvalue()
