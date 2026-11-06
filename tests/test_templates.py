"""RE-19: resume templates."""

import json
import re
import uuid
from html.parser import HTMLParser

import httpx
import pytest
from fastapi import FastAPI

from app.models.resume import Resume
from app.resume.render import TEMPLATE_DIR, TEMPLATES, render_resume, template_css
from app.resume.richtext import to_plain
from app.resume.samples import sample_resume
from app.schemas.resume import ResumeDocument, ResumeSettings, dump_resume, iter_nodes
from tests.conftest import admin_session
from tests.test_resumes import create, signed_in


class _Text(HTMLParser):
    """Visible text and tags of rendered HTML (ignoring <style>)."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.text: list[str] = []
        self._in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self._in_style = tag == "style"

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if not self._in_style and data.strip():
            self.text.append(" ".join(data.split()))


def parse(html: str) -> _Text:
    p = _Text()
    p.feed(html)
    return p


def all_text_values(doc: ResumeDocument) -> list[str]:
    """Every user-visible string in the document."""
    values: list[str] = []
    for node in iter_nodes(doc):
        for name, value in node:
            # Dates are shown formatted ("Mar 2022"); checked separately below.
            if name in {
                "id",
                "type",
                "entries",
                "bullets",
                "links",
                "url",
                "current",
                "start_date",
                "end_date",
                "issued",
                "expires",
            }:
                continue
            if isinstance(value, str) and value:
                values.append(to_plain(value))
            elif isinstance(value, list):
                values.extend(v for v in value if isinstance(v, str))
    return values


def test_at_least_three_templates_each_with_css() -> None:
    assert len(TEMPLATES) >= 3
    for tid in TEMPLATES:
        css = template_css(tid)
        assert f".resume-{tid}" in css
        # Scoped: every rule targets this template only.
        rules = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        selectors = [sel.strip() for sel in re.findall(r"([^{}]+)\{", rules)]
        assert selectors
        assert all(sel.startswith(f".resume-{tid}") for sel in selectors), selectors


@pytest.mark.parametrize("tid", list(TEMPLATES))
def test_every_template_renders_all_content(tid: str) -> None:
    doc = sample_resume()
    html = str(render_resume(doc, ResumeSettings(template=tid)))
    text = " ".join(parse(html).text)
    for value in all_text_values(doc):
        assert value in text, (tid, value)
    assert f'class="resume resume-{tid}"' in html
    assert "Mar 2022 – Present" in text and "Jun 2019 – Feb 2022" in text


def test_switching_templates_changes_only_styling() -> None:
    doc = sample_resume()
    renders = {tid: str(render_resume(doc, ResumeSettings(template=tid))) for tid in TEMPLATES}
    bodies = {
        tid: re.sub(r"<style>.*?</style>", "", html, flags=re.S).replace(
            f"resume-{tid}", "resume-X"
        )
        for tid, html in renders.items()
    }
    # Identical markup and text order across templates; only the stylesheet differs.
    assert len(set(bodies.values())) == 1
    styles = {html.split("</style>")[0] for html in renders.values()}
    assert len(styles) == len(TEMPLATES)


@pytest.mark.parametrize("tid", list(TEMPLATES))
def test_templates_are_ats_friendly(tid: str) -> None:
    html = str(render_resume(sample_resume(), ResumeSettings(template=tid)))
    tags = set(parse(html).tags)
    # Real text only: no tables, images, icons, canvases or embedded frames.
    assert not tags & {"table", "img", "svg", "canvas", "iframe", "object"}
    css = template_css(tid)
    # Single column, normal reading order: no multi-column, floats or absolute positioning.
    for banned in ("column-count", "columns:", "float:", "position: absolute", "grid-template"):
        assert banned not in css, (tid, banned)
    # Standard section headings are real heading elements.
    assert "h1" in tags and "h2" in tags


def test_unknown_template_falls_back_to_default() -> None:
    html = str(render_resume(ResumeDocument(), ResumeSettings(template="nope")))
    assert "resume-classic" in html


def test_css_files_match_registry() -> None:
    on_disk = {p.stem for p in TEMPLATE_DIR.glob("*.css")}
    assert on_disk == set(TEMPLATES)


# --- editor route ------------------------------------------------------------------------


async def test_switch_template_keeps_content(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    rid = await create(client, "Mine")
    doc = sample_resume()
    with admin_session() as s:
        s.get_one(Resume, rid).content = doc
        s.commit()
    before = json.dumps(dump_resume(doc))

    page = (await client.get(f"/resumes/{rid}")).text
    for t in TEMPLATES.values():
        assert f'value="{t.id}"' in page
    assert 'value="classic" title="' in page and "selected" in page

    for tid in ("modern", "compact", "classic", "modern"):
        resp = await client.post(f"/resumes/{rid}/template", data={"template": tid})
        assert resp.status_code == 200
        assert 'hx-swap-oob="innerHTML"' in resp.text
        assert f"resume-{tid}" in resp.text
        with admin_session() as s:
            resume = s.get_one(Resume, rid)
            assert resume.settings.template == tid
            assert json.dumps(dump_resume(resume.content)) == before

    page = (await client.get(f"/resumes/{rid}")).text
    assert re.search(r'value="modern"[^>]*selected', page)
    assert "resume-modern" in page


async def test_unknown_template_rejected(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    rid = await create(client, "Mine")
    resp = await client.post(f"/resumes/{rid}/template", data={"template": "fancy"})
    assert resp.status_code == 422
    with admin_session() as s:
        assert s.get_one(Resume, rid).settings.template == "classic"


async def test_template_switch_is_user_scoped(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        await signed_in(alice, "alice@example.com")
        await signed_in(bob, "bob@example.com")
        rid = await create(alice, "Alice's")
        resp = await bob.post(f"/resumes/{rid}/template", data={"template": "modern"})
        assert resp.status_code == 404
        resp = await bob.post(f"/resumes/{uuid.uuid4()}/template", data={"template": "modern"})
        assert resp.status_code == 404
        with admin_session() as s:
            assert s.get_one(Resume, rid).settings.template == "classic"
