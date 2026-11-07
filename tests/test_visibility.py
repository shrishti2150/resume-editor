"""RE-28: show/hide sections and entries, and reorder sections (drag-and-drop)."""

import uuid

import httpx
import pytest
from fastapi import FastAPI

from app.models.resume import Resume
from app.resume import edit
from app.resume.render import render_resume
from app.resume.samples import sample_resume
from app.schemas.resume import ExperienceSection, ResumeDocument, ResumeSettings
from tests.conftest import admin_session
from tests.test_resumes import create, signed_in


def stored(rid: uuid.UUID) -> tuple[ResumeDocument, ResumeSettings]:
    with admin_session() as s:
        r = s.get_one(Resume, rid)
        return r.content, r.settings


async def setup(client: httpx.AsyncClient, email: str = "user@example.com") -> uuid.UUID:
    await signed_in(client, email)
    rid = await create(client, "Mine")
    with admin_session() as s:
        s.get_one(Resume, rid).content = sample_resume()
        s.commit()
    return rid


def exp(doc: ResumeDocument) -> ExperienceSection:
    s = next(x for x in doc.sections if isinstance(x, ExperienceSection))
    return s


# --- pure reorder ----------------------------------------------------------------------


def test_reorder_sections_requires_every_section_once() -> None:
    doc = sample_resume()
    ids = doc.section_ids()
    new = edit.reorder_sections(doc, list(reversed(ids)))
    assert new.section_ids() == list(reversed(ids))
    assert doc.section_ids() == ids  # input untouched
    # Sections are moved as-is: their content is identical.
    assert {s.id: s for s in new.sections} == {s.id: s for s in doc.sections}
    for bad in (ids[:-1], [*ids, ids[0]], [*ids[:-1], uuid.uuid4()]):
        with pytest.raises(edit.EditError):
            edit.reorder_sections(doc, bad)


# --- HTTP -----------------------------------------------------------------------------


async def test_hide_section_and_entry_keeps_content(client: httpx.AsyncClient) -> None:
    rid = await setup(client)
    before, _ = stored(rid)
    section = exp(before)
    entry = section.entries[1]

    resp = await client.post(f"/resumes/{rid}/nodes/{entry.id}/visibility")
    assert resp.status_code == 200
    assert "🙈 Show" in resp.text and 'aria-pressed="true"' in resp.text
    preview = resp.text.split('hx-swap-oob="innerHTML"')[1]
    kept, gone = section.entries[0].bullets[0].text, entry.bullets[0].text
    assert gone not in preview and kept in preview

    await client.post(f"/resumes/{rid}/nodes/{section.id}/visibility")
    doc, settings = stored(rid)
    assert doc == before  # hidden content kept, not deleted
    assert settings.hidden_ids == {entry.id, section.id}
    rendered = str(render_resume(doc, settings))
    assert section.title not in rendered

    # Toggling again shows it.
    await client.post(f"/resumes/{rid}/nodes/{section.id}/visibility")
    await client.post(f"/resumes/{rid}/nodes/{entry.id}/visibility")
    doc, settings = stored(rid)
    assert settings.hidden_ids == set() and gone in str(render_resume(doc, settings))


async def test_only_sections_and_entries_can_be_hidden(client: httpx.AsyncClient) -> None:
    rid = await setup(client)
    doc, _ = stored(rid)
    bullet = exp(doc).entries[0].bullets[0].id
    for node in (bullet, doc.contact.id, uuid.uuid4()):
        resp = await client.post(f"/resumes/{rid}/nodes/{node}/visibility")
        assert resp.status_code == 404
    assert stored(rid)[1].hidden_ids == set()


async def test_drag_and_drop_order(client: httpx.AsyncClient) -> None:
    rid = await setup(client)
    doc, _ = stored(rid)
    ids = doc.section_ids()
    new_order = [ids[-1], *ids[:-1]]
    # A stale settings-level order would otherwise override the content order.
    with admin_session() as s:
        r = s.get_one(Resume, rid)
        r.settings = r.settings.model_copy(update={"section_order": [ids[1], ids[0]]})
        s.commit()

    resp = await client.post(
        f"/resumes/{rid}/section-order", data={"order": ",".join(map(str, new_order))}
    )
    assert resp.status_code == 200
    doc2, settings = stored(rid)
    assert doc2.section_ids() == new_order and settings.section_order == []
    assert [s.id for s in settings.ordered_sections(doc2)] == new_order
    # Editor panel and preview follow the new order.
    panel = resp.text.split('hx-swap-oob="innerHTML"')[0]
    assert panel.index(str(new_order[0])) < panel.index(str(new_order[1]))
    preview = resp.text.split('hx-swap-oob="innerHTML"')[1]
    titles = [s.title for s in doc2.sections if s.title]
    assert preview.index(titles[0]) < preview.index(titles[1])


async def test_bad_order_is_rejected(client: httpx.AsyncClient) -> None:
    rid = await setup(client)
    doc, _ = stored(rid)
    ids = doc.section_ids()
    for order in (",".join(map(str, ids[:-1])), "not-a-uuid", ""):
        resp = await client.post(f"/resumes/{rid}/section-order", data={"order": order})
        assert resp.status_code in (409, 422), order
        assert "detail" in resp.json()
    assert stored(rid)[0].section_ids() == ids


async def test_arrows_move_sections_in_display_order(client: httpx.AsyncClient) -> None:
    rid = await setup(client)
    doc, _ = stored(rid)
    a, b, *rest = doc.section_ids()
    with admin_session() as s:
        r = s.get_one(Resume, rid)
        r.settings = r.settings.model_copy(update={"section_order": [b, a, *rest]})
        s.commit()
    # Displayed as [b, a, ...]; moving a up should give [a, b, ...].
    await client.post(f"/resumes/{rid}/nodes/{a}/move", data={"delta": "-1"})
    doc2, settings = stored(rid)
    assert [s.id for s in settings.ordered_sections(doc2)] == [a, b, *rest]
    # Moving the first section up is a no-op.
    await client.post(f"/resumes/{rid}/nodes/{a}/move", data={"delta": "-1"})
    assert stored(rid)[0].section_ids() == [a, b, *rest]


async def test_editor_page_has_drag_handles_and_toggles(client: httpx.AsyncClient) -> None:
    rid = await setup(client)
    page = (await client.get(f"/resumes/{rid}")).text
    assert 'id="section-list"' in page and "drag-handle" in page
    assert "sortablejs@1.15.6" in page and 'id="section-order-form"' in page
    doc, _ = stored(rid)
    entries = sum(len(getattr(s, "entries", [])) for s in doc.sections)
    assert page.count("/visibility") == len(doc.sections) + entries


async def test_visibility_and_order_are_user_scoped(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        rid = await setup(alice, "alice@example.com")
        await signed_in(bob, "bob@example.com")
        doc, _ = stored(rid)
        section = doc.sections[0].id
        assert (await bob.post(f"/resumes/{rid}/nodes/{section}/visibility")).status_code == 404
        order = ",".join(map(str, reversed(doc.section_ids())))
        assert (
            await bob.post(f"/resumes/{rid}/section-order", data={"order": order})
        ).status_code == 404
        doc2, settings = stored(rid)
        assert doc2 == doc and settings.hidden_ids == set()
