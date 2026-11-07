import re
import uuid

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, update

from app.models.resume import ImmutableVersionError, Resume, Version
from app.resume.samples import sample_resume
from app.schemas.resume import ResumeDocument
from tests.conftest import admin_session
from tests.test_auth import login, register


async def signed_in(client: httpx.AsyncClient, email: str = "ada@example.com") -> None:
    await register(client, email)
    assert (await login(client, email)).status_code == 204


async def create(client: httpx.AsyncClient, name: str) -> uuid.UUID:
    resp = await client.post("/resumes", data={"name": name})
    assert resp.status_code == 303, resp.text
    match = re.fullmatch(r"/resumes/([0-9a-f-]{36})", resp.headers["location"])
    assert match
    return uuid.UUID(match.group(1))


def count(model: type[Resume] | type[Version]) -> int:
    with admin_session() as s:
        return s.scalar(select(func.count()).select_from(model)) or 0


# --- dashboard ------------------------------------------------------------------


async def test_anonymous_sees_landing_page(client: httpx.AsyncClient) -> None:
    resp = await client.get("/")
    assert resp.status_code == 200
    assert "Log in" in resp.text
    assert "My resumes" not in resp.text


async def test_empty_state_guides_user(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    page = (await client.get("/")).text
    assert "No resumes yet" in page
    assert "Create from scratch" in page
    assert "/imports/new" in page


async def test_create_lists_name_date_and_version(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    resume_id = await create(client, "  Product Manager  ")
    page = (await client.get("/")).text
    assert "No resumes yet" not in page
    assert f'href="/resumes/{resume_id}">Product Manager</a>' in page
    assert "Original" in page  # latest version
    with admin_session() as s:
        resume = s.get_one(Resume, resume_id)
        assert re.search(resume.updated_at.strftime("%b %d, %Y"), page)
        assert resume.current_version_id is not None
    opened = await client.get(f"/resumes/{resume_id}")
    assert opened.status_code == 200
    assert "Product Manager" in opened.text


async def test_blank_name_defaults_and_too_long_rejected(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    await create(client, "   ")
    assert "Untitled resume" in (await client.get("/")).text
    resp = await client.post("/resumes", data={"name": "x" * 101})
    assert resp.status_code == 422
    assert count(Resume) == 1


async def test_list_is_most_recently_edited_first(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    first = await create(client, "First")
    await create(client, "Second")
    await client.post(f"/resumes/{first}/rename", data={"name": "First renamed"})
    page = (await client.get("/")).text
    assert page.index("First renamed") < page.index("Second")


async def test_rename(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    resume_id = await create(client, "Old name")
    resp = await client.post(f"/resumes/{resume_id}/rename", data={"name": "New name"})
    assert resp.status_code == 303
    page = (await client.get("/")).text
    assert "New name" in page and "Old name" not in page
    bad = await client.post(f"/resumes/{resume_id}/rename", data={"name": " "})
    assert bad.status_code == 422


async def test_duplicate_copies_content_into_new_resume(
    client: httpx.AsyncClient, app: FastAPI
) -> None:
    await signed_in(client)
    resume_id = await create(client, "Original resume")
    doc = sample_resume()
    with admin_session() as s:
        s.execute(update(Resume).where(Resume.id == resume_id).values(content=doc))
        s.commit()

    resp = await client.post(f"/resumes/{resume_id}/duplicate")
    assert resp.status_code == 303
    assert "Copy of Original resume" in (await client.get("/")).text
    with admin_session() as s:
        copy = s.scalars(select(Resume).where(Resume.id != resume_id)).one()
        assert copy.name == "Copy of Original resume"
        assert copy.content == doc
        source = s.get_one(Resume, resume_id)
        assert source.content == doc  # source untouched
    assert count(Version) == 2  # each has its own "Original" snapshot


async def test_delete_removes_resume_and_versions(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    keep = await create(client, "Keep me")
    gone = await create(client, "Delete me")
    resp = await client.post(f"/resumes/{gone}/delete")
    assert resp.status_code == 303
    page = (await client.get("/")).text
    assert "Delete me" not in page and "Keep me" in page
    assert (await client.get(f"/resumes/{gone}")).status_code == 404
    with admin_session() as s:
        assert s.scalars(select(Version.resume_id)).all() == [keep]


async def test_delete_asks_for_confirmation(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    await create(client, "Mine")
    page = (await client.get("/")).text
    assert 'onsubmit="return confirm(this.dataset.confirm)"' in page
    assert "This can&#39;t be undone" in page or "This can't be undone" in page


async def test_actions_require_login(client: httpx.AsyncClient) -> None:
    rid = uuid.uuid4()
    assert (await client.post("/resumes", data={"name": "x"})).status_code == 401
    assert (await client.get(f"/resumes/{rid}")).status_code == 401
    for action in ("rename", "duplicate", "delete"):
        resp = await client.post(f"/resumes/{rid}/{action}", data={"name": "x"})
        assert resp.status_code == 401, action


# --- per-user isolation ------------------------------------------------------------


async def test_users_cannot_see_or_touch_each_others_resumes(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        await signed_in(alice, "alice@example.com")
        await signed_in(bob, "bob@example.com")
        alices = await create(alice, "Alice private resume")

        assert "Alice private resume" not in (await bob.get("/")).text
        # Another user's resume looks exactly like a missing one: 404, no hint it exists.
        assert (await bob.get(f"/resumes/{alices}")).status_code == 404
        assert (
            await bob.post(f"/resumes/{alices}/rename", data={"name": "pwned"})
        ).status_code == 404
        assert (await bob.post(f"/resumes/{alices}/duplicate")).status_code == 404
        assert (await bob.post(f"/resumes/{alices}/delete")).status_code == 404

        # Nothing changed for Alice.
        assert "Alice private resume" in (await alice.get("/")).text
        assert count(Resume) == 1
        assert count(Version) == 1


# --- versions ------------------------------------------------------------------------


async def test_versions_are_immutable(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    await create(client, "Mine")
    with admin_session() as s:
        version = s.scalars(select(Version)).one()
        version.content = ResumeDocument()  # content is frozen (name/note are editable)
        with pytest.raises(ImmutableVersionError):
            s.flush()
