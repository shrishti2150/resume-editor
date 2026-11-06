"""Editor HTTP routes: page, autosave, structural edits, errors, isolation."""

import re
import uuid

import httpx
from fastapi import FastAPI

from app.models.resume import Resume
from app.schemas.resume import ExperienceSection, ResumeDocument
from tests.conftest import admin_session
from tests.test_resumes import create, signed_in


def stored(resume_id: uuid.UUID) -> ResumeDocument:
    with admin_session() as s:
        return s.get_one(Resume, resume_id).content


async def editor_for(client: httpx.AsyncClient) -> uuid.UUID:
    await signed_in(client)
    return await create(client, "My resume")


async def add_section(client: httpx.AsyncClient, rid: uuid.UUID, kind: str) -> httpx.Response:
    return await client.post(f"/resumes/{rid}/sections", data={"section_type": kind})


async def test_editor_page_has_editor_and_preview(client: httpx.AsyncClient) -> None:
    rid = await editor_for(client)
    page = await client.get(f"/resumes/{rid}")
    assert page.status_code == 200
    assert 'id="editor"' in page.text
    assert 'id="preview"' in page.text
    assert 'id="save-status"' in page.text
    assert "Add a section" in page.text
    assert 'data-wrap="**"' not in page.text  # no rich fields until a section exists


async def test_autosave_contact_updates_draft_and_preview(client: httpx.AsyncClient) -> None:
    rid = await editor_for(client)
    contact_id = stored(rid).contact.id
    resp = await client.post(
        f"/resumes/{rid}/nodes/{contact_id}",
        data={
            "name": "Ada Lovelace",
            "headline": "Engineer",
            "email": "",
            "phone": "",
            "location": "",
        },
    )
    assert resp.status_code == 200
    assert 'id="preview" hx-swap-oob="innerHTML"' in resp.text
    assert "Ada Lovelace" in resp.text
    assert 'id="editor"' not in resp.text  # the form being typed in is not replaced
    assert stored(rid).contact.name == "Ada Lovelace"


async def test_build_resume_from_scratch(client: httpx.AsyncClient) -> None:
    rid = await editor_for(client)

    resp = await add_section(client, rid, "experience")
    assert resp.status_code == 200
    assert 'id="editor"' in resp.text and "hx-swap-oob" in resp.text
    section = stored(rid).sections[0]
    assert isinstance(section, ExperienceSection)

    await client.post(f"/resumes/{rid}/nodes/{section.id}/children")
    entry = stored(rid).sections[0].entries[0]  # type: ignore[union-attr]
    await client.post(
        f"/resumes/{rid}/nodes/{entry.id}",
        data={
            "title": "PM",
            "organization": "Acme",
            "location": "",
            "start_date": "2021-04",
            "end_date": "",
            "current": "on",
        },
    )
    await client.post(f"/resumes/{rid}/nodes/{entry.id}/children")
    bullet = stored(rid).sections[0].entries[0].bullets[0]  # type: ignore[union-attr]
    resp = await client.post(
        f"/resumes/{rid}/nodes/{bullet.id}", data={"text": "Grew revenue **3x**"}
    )
    assert resp.status_code == 200
    assert "<strong>3x</strong>" in resp.text
    assert "Apr 2021 – Present" in resp.text

    page = (await client.get(f"/resumes/{rid}")).text
    assert "Grew revenue **3x**" in page  # editor shows the markup
    assert "<strong>3x</strong>" in page  # preview shows formatting
    assert 'data-wrap="**"' in page and 'data-wrap="*"' in page


async def test_reorder_sections_and_entries(client: httpx.AsyncClient) -> None:
    rid = await editor_for(client)
    await add_section(client, rid, "summary")
    await add_section(client, rid, "skills")
    first, second = (s.id for s in stored(rid).sections)

    resp = await client.post(f"/resumes/{rid}/nodes/{second}/move", data={"delta": "-1"})
    assert resp.status_code == 200
    assert [s.id for s in stored(rid).sections] == [second, first]
    # Preview follows the new order.
    preview = resp.text.split('hx-swap-oob="innerHTML"')[1]
    assert preview.index("Skills") < preview.index("Summary")

    skills = stored(rid).sections[0]
    await client.post(f"/resumes/{rid}/nodes/{skills.id}/children")
    await client.post(f"/resumes/{rid}/nodes/{skills.id}/children")
    a, b = (e.id for e in stored(rid).sections[0].entries)  # type: ignore[union-attr]
    await client.post(f"/resumes/{rid}/nodes/{b}/move", data={"delta": "-1"})
    assert [e.id for e in stored(rid).sections[0].entries] == [b, a]  # type: ignore[union-attr]


async def test_delete_node(client: httpx.AsyncClient) -> None:
    rid = await editor_for(client)
    await add_section(client, rid, "projects")
    section_id = stored(rid).sections[0].id
    resp = await client.post(f"/resumes/{rid}/nodes/{section_id}/delete")
    assert resp.status_code == 200
    assert stored(rid).sections == []
    page = (await client.get(f"/resumes/{rid}")).text
    assert 'hx-confirm="Delete this section?"' not in page  # nothing left to delete


async def test_invalid_input_is_rejected_with_message_and_not_saved(
    client: httpx.AsyncClient,
) -> None:
    rid = await editor_for(client)
    await add_section(client, rid, "experience")
    section = stored(rid).sections[0]
    await client.post(f"/resumes/{rid}/nodes/{section.id}/children")
    entry = stored(rid).sections[0].entries[0]  # type: ignore[union-attr]

    resp = await client.post(f"/resumes/{rid}/nodes/{entry.id}", data={"start_date": "May 2020"})
    assert resp.status_code == 422
    assert resp.json()["detail"] == "Start: use YYYY or YYYY-MM"

    resp = await client.post(f"/resumes/{rid}/nodes/{section.id}", data={"title": "  "})
    assert resp.status_code == 422
    assert resp.json()["detail"] == "Section title: can't be empty"

    resp = await client.post(
        f"/resumes/{rid}/nodes/{entry.id}",
        data={"start_date": "2022", "end_date": "2020"},
    )
    assert resp.status_code == 422
    assert "end_date is before start_date" in resp.json()["detail"]
    assert stored(rid).sections[0].entries[0].start_date is None  # type: ignore[union-attr]


async def test_bad_targets(client: httpx.AsyncClient) -> None:
    rid = await editor_for(client)
    missing = uuid.uuid4()
    assert (await client.post(f"/resumes/{rid}/nodes/{missing}", data={})).status_code == 404
    assert (await client.post(f"/resumes/{rid}/nodes/{missing}/delete")).status_code == 404
    assert (await add_section(client, rid, "hobbies")).status_code == 400
    contact_id = stored(rid).contact.id
    assert (await client.post(f"/resumes/{rid}/nodes/{contact_id}/delete")).status_code == 400


async def test_saving_updates_last_edited(client: httpx.AsyncClient) -> None:
    rid = await editor_for(client)
    with admin_session() as s:
        before = s.get_one(Resume, rid).updated_at
    await add_section(client, rid, "summary")
    with admin_session() as s:
        assert s.get_one(Resume, rid).updated_at > before


async def test_editor_is_user_scoped(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        await signed_in(alice, "alice@example.com")
        await signed_in(bob, "bob@example.com")
        rid = await create(alice, "Alice's")
        contact_id = stored(rid).contact.id

        assert (await bob.get(f"/resumes/{rid}")).status_code == 404
        resp = await bob.post(f"/resumes/{rid}/nodes/{contact_id}", data={"name": "pwned"})
        assert resp.status_code == 404
        assert (
            await bob.post(f"/resumes/{rid}/sections", data={"section_type": "summary"})
        ).status_code == 404
        for action in ("children", "delete"):
            assert (
                await bob.post(f"/resumes/{rid}/nodes/{contact_id}/{action}")
            ).status_code == 404
        assert stored(rid).contact.name == ""
        assert stored(rid).sections == []


async def test_editor_requires_login(client: httpx.AsyncClient) -> None:
    rid = uuid.uuid4()
    assert (await client.get(f"/resumes/{rid}")).status_code == 401
    assert (await client.post(f"/resumes/{rid}/nodes/{rid}", data={})).status_code == 401


def test_templates_have_no_inline_user_data_in_scripts() -> None:
    # Sanity: the editor script is static; user data only appears in escaped HTML.
    from pathlib import Path

    src = Path("app/templates/resumes/editor.html").read_text(encoding="utf-8")
    script = src.split("<script>")[1]
    assert not re.search(r"\{\{", script)
