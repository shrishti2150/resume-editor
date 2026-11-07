"""RE-30: save named versions (and RE-31 browse/compare/restore, below)."""

import json
import uuid

import httpx
import pytest
from fastapi import FastAPI

from app.db import AsyncSessionLocal
from app.models.resume import ImmutableVersionError, Resume, Version
from app.resume import repo
from app.resume.samples import sample_resume
from app.schemas.resume import dump_resume
from tests.conftest import admin_session
from tests.test_resumes import create, signed_in


def versions(rid: uuid.UUID) -> list[Version]:
    with admin_session() as s:
        return list(
            s.query(Version).filter(Version.resume_id == rid).order_by(Version.created_at).all()
        )


async def test_save_named_version_with_note(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    rid = await create(client, "Mine")
    page = (await client.get(f"/resumes/{rid}")).text
    assert "Save version" in page and "1 saved version" in page and "Original" in page

    await client.post(f"/resumes/{rid}/nodes/{_contact(rid)}", data={"name": "Ada"})
    resp = await client.post(
        f"/resumes/{rid}/versions", data={"name": "  Acme - Sr PM ", "note": "For the Acme role"}
    )
    assert resp.status_code == 200
    assert 'id="version-info"' in resp.text and "Acme - Sr PM" in resp.text
    assert "2 saved versions" in resp.text

    original, saved = versions(rid)
    assert (saved.name, saved.note) == ("Acme - Sr PM", "For the Acme role")
    assert saved.content.contact.name == "Ada"
    assert original.content.contact.name == ""  # earlier snapshot untouched
    with admin_session() as s:
        assert s.get_one(Resume, rid).current_version_id == saved.id


def _contact(rid: uuid.UUID) -> uuid.UUID:
    with admin_session() as s:
        return s.get_one(Resume, rid).content.contact.id


async def test_versions_are_frozen_snapshots(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    rid = await create(client, "Mine")
    await client.post(f"/resumes/{rid}/versions", data={"name": "v1"})
    snapshot = json.dumps(dump_resume(versions(rid)[-1].content))

    # Editing the draft afterwards never changes a saved version.
    await client.post(f"/resumes/{rid}/nodes/{_contact(rid)}", data={"name": "Changed"})
    await client.post(f"/resumes/{rid}/sections", data={"section_type": "summary"})
    assert json.dumps(dump_resume(versions(rid)[-1].content)) == snapshot

    with admin_session() as s:
        v = s.query(Version).filter(Version.name == "v1").one()
        v.note = "tampered"
        with pytest.raises(ImmutableVersionError):
            s.flush()


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"name": "   "}, "Give the version a name"),
        ({"name": "x" * 101}, "name is too long"),
        ({"name": "ok", "note": "n" * 1001}, "note is too long"),
    ],
)
async def test_version_validation(
    client: httpx.AsyncClient, data: dict[str, str], message: str
) -> None:
    await signed_in(client)
    rid = await create(client, "Mine")
    resp = await client.post(f"/resumes/{rid}/versions", data=data)
    assert resp.status_code == 422 and message in resp.json()["detail"]
    assert len(versions(rid)) == 1


async def test_auto_snapshot_before_ai() -> None:
    async with AsyncSessionLocal() as session:
        from app.models.user import User

        user = User(email="a@example.com", hashed_password="x", is_active=True)
        session.add(user)
        await session.commit()
        resume = await repo.create_resume(session, user.id, "R", content=sample_resume())
        snap = await repo.snapshot_before_ai(session, user.id, resume.id, "tailoring to Acme PM")
        assert snap is not None
        assert snap.name == "Before tailoring to Acme PM" and snap.note == "Automatic snapshot"
        assert snap.content == resume.content
        assert await repo.snapshot_before_ai(session, uuid.uuid4(), resume.id, "x") is None


async def test_versions_page_lists_newest_first(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    rid = await create(client, "Mine")
    await client.post(f"/resumes/{rid}/versions", data={"name": "Second", "note": "n2"})
    page = (await client.get(f"/resumes/{rid}/versions")).text
    assert page.index("Second") < page.index("Original")
    assert "(current)" in page and "n2" in page


async def test_versions_are_user_scoped(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        await signed_in(alice, "alice@example.com")
        await signed_in(bob, "bob@example.com")
        rid = await create(alice, "Alice's")
        assert (await bob.post(f"/resumes/{rid}/versions", data={"name": "x"})).status_code == 404
        assert (await bob.get(f"/resumes/{rid}/versions")).status_code == 404
        assert len(versions(rid)) == 1
