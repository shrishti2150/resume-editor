"""RE-41: resume content is copied into the career vault on import, and on request."""

import uuid

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from app.models.resume import Resume
from app.models.resume_import import ResumeImport
from app.models.user import User
from app.models.vault import VaultItem
from app.resume.samples import sample_resume
from app.vault.from_resume import FROM_RESUME_TAG, items_from_doc
from tests.conftest import admin_session
from tests.test_import import RESUME_LINES, FakeClaude, claude, make_pdf, upload  # noqa: F401
from tests.test_resumes import create, signed_in


def vault_rows(email: str = "ada@example.com") -> list[VaultItem]:
    with admin_session() as s:
        user_id = s.scalars(select(User.id).where(User.email == email)).one()
        return list(
            s.scalars(
                select(VaultItem).where(VaultItem.user_id == user_id).order_by(VaultItem.title)
            )
        )


async def resume_with_sample(client: httpx.AsyncClient) -> uuid.UUID:
    rid = await create(client, "My resume")
    with admin_session() as s:
        s.get_one(Resume, rid).content = sample_resume()
        s.commit()
    return rid


# --- mapping ------------------------------------------------------------------------------


def test_items_from_doc_maps_every_section() -> None:
    items = {(i.kind, i.title): i for i in items_from_doc(sample_resume())}
    assert set(items) == {
        ("other", "Product manager with 6 years shipping B2B analytics tools."),
        ("other", "Senior Product Manager at Northwind Analytics"),
        ("other", "Product Manager at Contoso Data"),
        ("other", "B.S. in Information Science, University of Texas at Austin"),
        ("skill", "Roadmapping"),
        ("skill", "User research"),
        ("skill", "SQL"),
        ("skill", "Python"),
        ("project", "Open-source survey kit"),
        ("other", "Certified Scrum Product Owner, Scrum Alliance"),
        ("other", "Mentor, Code Austin"),
    }
    role = items[("other", "Senior Product Manager at Northwind Analytics")]
    # Bullets become plain-text notes (markup stripped), dates carried over.
    assert role.notes == (
        "Remote\n- Led a team of 8 to launch self-serve dashboards.\n"
        "- Cut onboarding time by 40% with guided setup."
    )
    assert role.start_date == "2022-03" and role.end_date is None
    assert role.tags == [FROM_RESUME_TAG, "experience"]
    assert items[("skill", "SQL")].tags == [FROM_RESUME_TAG, "skills", "technical"]
    assert items[("other", "Mentor, Code Austin")].tags == [FROM_RESUME_TAG, "volunteering"]
    project = items[("project", "Open-source survey kit")]
    assert "https://example.com/survey-kit" in project.notes
    assert "- Used by 50+ research teams." in project.notes


def test_empty_entries_are_skipped() -> None:
    doc = sample_resume()
    doc.sections[1].entries[0].title = ""  # type: ignore[union-attr]
    doc.sections[1].entries[0].organization = ""  # type: ignore[union-attr]
    titles = [i.title for i in items_from_doc(doc)]
    assert not any("Northwind" in t for t in titles)
    assert len(titles) == 10


# --- import --------------------------------------------------------------------------------


async def test_import_copies_kept_sections_to_vault(
    client: httpx.AsyncClient,
    claude: FakeClaude,  # noqa: F811
) -> None:
    await signed_in(client)
    resp = await upload(client, make_pdf(RESUME_LINES))
    with admin_session() as s:
        item = s.query(ResumeImport).one()
        keep = [str(sec.id) for sec in item.content.sections if sec.type != "summary"]
    await client.post(f"{resp.headers['location']}/save", data={"name": "CV", "keep": keep})

    rows = vault_rows()
    assert {(r.kind, r.title) for r in rows} == {
        ("other", "Data Engineer at Initech"),
        ("skill", "SQL"),
        ("skill", "Airflow"),
    }
    role = next(r for r in rows if r.kind == "other")
    assert role.notes == "- Moved 40 jobs to Airflow"
    assert role.start_date == "2021-03"
    assert all(FROM_RESUME_TAG in r.tags for r in rows)


async def test_import_does_not_duplicate_existing_vault_items(
    client: httpx.AsyncClient,
    claude: FakeClaude,  # noqa: F811
) -> None:
    await signed_in(client)
    await client.post(
        "/vault",
        data={
            "kind": "skill",
            "title": "sql",
            "notes": "",
            "tags": "",
            "start_date": "",
            "end_date": "",
        },
    )
    for _ in range(2):  # importing the same resume twice
        resp = await upload(client, make_pdf(RESUME_LINES))
        with admin_session() as s:
            item = s.query(ResumeImport).one()
            keep = [str(sec.id) for sec in item.content.sections]
        await client.post(f"{resp.headers['location']}/save", data={"name": "CV", "keep": keep})
    titles = sorted(r.title for r in vault_rows())
    assert titles == sorted(
        ["sql", "Airflow", "Data Engineer at Initech", "Builds data pipelines."]
    )


# --- save from the editor ----------------------------------------------------------------------


async def test_save_entry_and_section_to_vault(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    rid = await resume_with_sample(client)
    with admin_session() as s:
        doc = s.get_one(Resume, rid).content
    experience = doc.sections[1]
    first_role = experience.entries[0]  # type: ignore[union-attr]

    resp = await client.post(f"/resumes/{rid}/nodes/{first_role.id}/to-vault")
    assert resp.status_code == 200
    assert "1 item saved to your vault" in resp.text and 'class="vault-saved"' in resp.text
    assert [r.title for r in vault_rows()] == ["Senior Product Manager at Northwind Analytics"]

    resp = await client.post(f"/resumes/{rid}/nodes/{experience.id}/to-vault")
    assert "1 item saved to your vault, 1 already there." in resp.text
    resp = await client.post(f"/resumes/{rid}/nodes/{experience.id}/to-vault")
    assert "2 already there." in resp.text
    assert len(vault_rows()) == 2

    # Bullets and the contact block aren't entries; unknown IDs are 404s.
    bullet = first_role.bullets[0]  # type: ignore[union-attr]
    for node in (bullet.id, doc.contact.id, uuid.uuid4()):
        assert (await client.post(f"/resumes/{rid}/nodes/{node}/to-vault")).status_code == 404
    assert len(vault_rows()) == 2


async def test_save_whole_resume_to_vault(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    rid = await resume_with_sample(client)
    resp = await client.post(f"/resumes/{rid}/to-vault")
    assert resp.status_code == 200 and "11 items saved to your vault." in resp.text
    resp = await client.post(f"/resumes/{rid}/to-vault")
    assert "11 already there." in resp.text
    assert len(vault_rows()) == 11

    # The resume itself is unchanged.
    with admin_session() as s:
        assert len(s.get_one(Resume, rid).content.sections) == 7


async def test_cannot_save_another_users_resume(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        await signed_in(alice, "alice@example.com")
        rid = await resume_with_sample(alice)
        with admin_session() as s:
            entry_id = s.get_one(Resume, rid).content.sections[1].entries[0].id  # type: ignore[union-attr]
        await signed_in(bob, "bob@example.com")
        assert (await bob.post(f"/resumes/{rid}/to-vault")).status_code == 404
        assert (await bob.post(f"/resumes/{rid}/nodes/{entry_id}/to-vault")).status_code == 404
        assert vault_rows("bob@example.com") == [] and vault_rows("alice@example.com") == []
        assert (await alice.post(f"/resumes/{rid}/to-vault")).status_code == 200
        assert vault_rows("bob@example.com") == []


async def test_save_needs_login(client: httpx.AsyncClient) -> None:
    assert (await client.post(f"/resumes/{uuid.uuid4()}/to-vault")).status_code == 401


async def test_editor_shows_save_buttons(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    rid = await resume_with_sample(client)
    page = (await client.get(f"/resumes/{rid}")).text
    assert f'hx-post="/resumes/{rid}/to-vault"' in page
    assert page.count('/to-vault"') >= 1 + 7 + 8  # whole resume + sections + entries
