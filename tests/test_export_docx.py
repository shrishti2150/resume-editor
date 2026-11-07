"""RE-33: DOCX export: real headings/lists, hidden content left out, user-scoped."""

import io
import uuid
import zipfile

import httpx
from docx import Document
from fastapi import FastAPI

from app.export.docx import DOCX_MEDIA_TYPE, Run, build_docx, parse_runs
from app.models.resume import Resume
from app.resume.render import visible_sections
from app.resume.samples import sample_resume
from app.routes.export import download_name
from app.schemas.resume import (
    Bullet,
    ExperienceSection,
    ResumeDocument,
    ResumeSettings,
)
from tests.conftest import admin_session
from tests.test_resumes import create, signed_in


def exp(doc: ResumeDocument) -> ExperienceSection:
    return next(s for s in doc.sections if isinstance(s, ExperienceSection))


def open_docx(data: bytes) -> Document:  # type: ignore[valid-type]
    return Document(io.BytesIO(data))


def xml(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return z.read("word/document.xml").decode()


# --- inline markup ----------------------------------------------------------------------


def test_parse_runs() -> None:
    assert parse_runs("plain") == [Run("plain")]
    assert parse_runs("Grew **3x** in *Q1*") == [
        Run("Grew "),
        Run("3x", bold=True),
        Run(" in "),
        Run("Q1", italic=True),
    ]
    assert parse_runs("See [site](https://example.com) now") == [
        Run("See "),
        Run("site", url="https://example.com"),
        Run(" now"),
    ]
    assert parse_runs("**[x](https://a.example)**") == [
        Run("x", bold=True, url="https://a.example")
    ]
    # Not markup: kept verbatim, like the preview.
    assert parse_runs("<5% churn, 2 * 3") == [Run("<5% churn, 2 * 3")]


# --- document structure ---------------------------------------------------------------


def test_docx_uses_real_headings_and_lists() -> None:
    doc = sample_resume()
    settings = ResumeSettings()
    data = build_docx(doc, settings)
    d = open_docx(data)
    paras = d.paragraphs
    styles = [p.style.name for p in paras]

    assert paras[0].text == doc.contact.name and styles[0] == "Title"
    headings = [p.text for p in paras if p.style.name == "Heading 1"]
    assert headings == [s.title for s in visible_sections(doc, settings)]

    n_bullets = sum(
        len(getattr(e, "bullets", [])) for s in doc.sections for e in getattr(s, "entries", [])
    )
    bullet_paras = [p for p in paras if p.style.name == "List Bullet"]
    assert len(bullet_paras) == n_bullets > 0
    first = exp(doc).entries[0].bullets[0].text
    assert bullet_paras[0].text == first.replace("**", "").replace("*", "")

    body = xml(data)
    # No text boxes, shapes, drawings or tables: plain flowing paragraphs only.
    for tag in ("w:txbxContent", "wp:anchor", "v:shape", "w:drawing", "w:tbl>"):
        assert tag not in body
    assert not d.tables
    # Markup becomes formatting, never literal asterisks.
    assert "**" not in "".join(p.text for p in paras)
    summary = next(p for p in paras if "6 years" in p.text)
    assert any(r.bold and r.text == "6 years" for r in summary.runs)
    # Contact links are real hyperlinks.
    assert "w:hyperlink" in body
    rels = [r.target_ref for r in d.part.rels.values() if r.is_external]
    assert f"mailto:{doc.contact.email}" in rels
    assert "https://www.linkedin.com/in/example" in rels
    # Dates use the preview's format and sit on a right-aligned tab stop.
    head = next(p for p in paras if p.text.startswith(exp(doc).entries[0].title))
    assert "\t" in head.text and 'w:val="right"' in head._p.xml
    assert d.core_properties.author == doc.contact.name


def test_docx_respects_hidden_and_order() -> None:
    doc = sample_resume()
    section = exp(doc)
    hidden_entry = section.entries[1]
    skills = next(s for s in doc.sections if s.type == "skills")
    settings = ResumeSettings(
        hidden_ids={hidden_entry.id, skills.id},
        section_order=[section.id],
    )
    d = open_docx(build_docx(doc, settings))
    text = "\n".join(p.text for p in d.paragraphs)
    headings = [p.text for p in d.paragraphs if p.style.name == "Heading 1"]
    assert headings[0] == section.title and skills.title not in headings
    assert hidden_entry.bullets[0].text not in text
    assert section.entries[0].bullets[0].text.replace("**", "") in text


def test_docx_handles_empty_and_odd_text() -> None:
    d = open_docx(build_docx(ResumeDocument(), ResumeSettings()))
    assert all(not p.text for p in d.paragraphs)
    doc = sample_resume()
    weird = 'Cut churn <5% & fixed "quotes" — ünïcode ✓'
    exp(doc).entries[0].bullets = [Bullet(text=weird)]
    d = open_docx(build_docx(doc, ResumeSettings(template="compact")))
    assert weird in [p.text for p in d.paragraphs]


def test_download_name() -> None:
    assert download_name("Acme / Sr PM: v2", "docx") == (
        "Acme Sr PM v2.docx",
        "Acme%20Sr%20PM%20v2.docx",
    )
    plain, encoded = download_name("Résumé ✓", "docx")
    assert plain == "Resume.docx" and encoded.startswith("R%C3%A9sum%C3%A9")
    assert download_name("...", "docx")[0] == "resume.docx"


# --- HTTP -----------------------------------------------------------------------------------


async def setup(client: httpx.AsyncClient, email: str = "user@example.com") -> uuid.UUID:
    await signed_in(client, email)
    rid = await create(client, "Acme PM")
    with admin_session() as s:
        s.get_one(Resume, rid).content = sample_resume()
        s.commit()
    return rid


async def test_download_draft_and_version(client: httpx.AsyncClient) -> None:
    rid = await setup(client)
    resp = await client.get(f"/resumes/{rid}/export.docx")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == DOCX_MEDIA_TYPE
    assert 'attachment; filename="Acme PM.docx"' in resp.headers["content-disposition"]
    assert resp.headers["cache-control"] == "no-store"
    assert open_docx(resp.content).paragraphs[0].text == sample_resume().contact.name

    # A saved version exports its own snapshot, not the draft.
    await client.post(f"/resumes/{rid}/versions", data={"name": "Before edits"})
    with admin_session() as s:
        r = s.get_one(Resume, rid)
        version_id = r.current_version_id
        r.content = ResumeDocument()
        s.commit()
    resp = await client.get(f"/resumes/{rid}/versions/{version_id}/export.docx")
    assert resp.status_code == 200
    assert "Acme PM - Before edits.docx" in resp.headers["content-disposition"]
    assert open_docx(resp.content).paragraphs[0].text == sample_resume().contact.name
    draft = await client.get(f"/resumes/{rid}/export.docx")
    assert all(not p.text for p in open_docx(draft.content).paragraphs)

    page = (await client.get(f"/resumes/{rid}")).text
    assert f"/resumes/{rid}/export.docx" in page
    versions = (await client.get(f"/resumes/{rid}/versions")).text
    assert f"/versions/{version_id}/export.docx" in versions


async def test_export_is_user_scoped(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        rid = await setup(alice, "alice@example.com")
        with admin_session() as s:
            version_id = s.get_one(Resume, rid).current_version_id
        await signed_in(bob, "bob@example.com")
        assert (await bob.get(f"/resumes/{rid}/export.docx")).status_code == 404
        assert (
            await bob.get(f"/resumes/{rid}/versions/{version_id}/export.docx")
        ).status_code == 404
        bobs = await create(bob, "Bob's")
        # Alice's version through Bob's own resume ID is also a 404.
        assert (
            await bob.get(f"/resumes/{bobs}/versions/{version_id}/export.docx")
        ).status_code == 404
        assert (await alice.get(f"/resumes/{uuid.uuid4()}/export.docx")).status_code == 404


def test_docx_fonts_follow_template_not_word_theme() -> None:
    for template, font in (("classic", "Georgia"), ("modern", "Calibri")):
        d = open_docx(build_docx(sample_resume(), ResumeSettings(template=template)))
        for name in ("Normal", "Title", "Heading 1", "List Bullet"):
            style = d.styles[name]
            assert style.font.name == font, (template, name)
            assert "asciiTheme" not in style.element.xml, (template, name)
