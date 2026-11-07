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
from app.schemas.resume import ResumeDocument, dump_resume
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
        v.content = ResumeDocument()  # content is frozen (name/note are editable)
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


# --- RE-31: compare ---------------------------------------------------------------------

from app.resume import edit  # noqa: E402
from app.resume.diff import compare, has_changes  # noqa: E402
from app.schemas.resume import ExperienceSection  # noqa: E402


def _exp(doc: ResumeDocument) -> ExperienceSection:
    section = doc.sections[1]
    assert isinstance(section, ExperienceSection)
    return section


def test_compare_identical_is_unchanged() -> None:
    doc = sample_resume()
    diffs = compare(doc, doc)
    assert not has_changes(diffs)
    assert {d.status for d in diffs} == {"unchanged"}


def test_compare_matches_by_id_and_word_diffs() -> None:
    a = sample_resume()
    bullet = _exp(a).entries[0].bullets[0]
    b = edit.update_fields(a, bullet.id, {"text": "Led a team of 12 to launch dashboards."})
    b = edit.update_fields(
        b,
        b.contact.id,
        {
            "name": "Jordan R. Rivera",
            "headline": "Product Manager",
            "email": "jordan.rivera@example.com",
            "phone": "+1 555 010 0199",
            "location": "Austin, TX",
        },
    )
    b, new_id = edit.add_section(b, "custom")
    b = edit.delete(b, b.sections[2].id)  # education
    diffs = {d.title: d for d in compare(a, b)}

    assert diffs["Contact"].status == "changed"
    assert "<ins>R.</ins>" in str(diffs["Contact"].rows[0].html)
    exp_rows = " ".join(str(r.html) for r in diffs["Experience"].rows)
    assert diffs["Experience"].status == "changed"
    assert "<del>8</del>" in exp_rows and "<ins>12</ins>" in exp_rows  # one bullet, not delete+add
    assert diffs["Education"].status == "removed"
    assert diffs["Custom section"].status == "added"
    assert diffs["Skills"].status == "unchanged"


def test_compare_reports_added_removed_entries_and_reorder() -> None:
    a = sample_resume()
    b, _ = edit.add_child(a, _exp(a).id)
    b = edit.delete(b, _exp(a).entries[1].id)
    b = edit.move(b, b.sections[0].id, 1)
    diffs = {d.title: d for d in compare(a, b)}
    labels = [r.label for r in diffs["Experience"].rows]
    assert "Entry added" in labels and "Entry removed" in labels
    assert diffs["Section order"].status == "changed"


def test_compare_escapes_content() -> None:
    a = ResumeDocument()
    b = edit.update_fields(a, a.contact.id, {"name": "<script>x</script>"})
    html = " ".join(str(r.html) for d in compare(a, b) for r in d.rows)
    assert "<script>" not in html and "&lt;script&gt;" in html


# --- RE-31: routes ---------------------------------------------------------------------------


async def _with_two_versions(client: httpx.AsyncClient) -> tuple[uuid.UUID, Version, Version]:
    await signed_in(client)
    rid = await create(client, "Mine")
    await client.post(f"/resumes/{rid}/nodes/{_contact(rid)}", data={"name": "Ada Lovelace"})
    await client.post(f"/resumes/{rid}/versions", data={"name": "With name"})
    original, named = versions(rid)
    return rid, original, named


async def test_compare_page(client: httpx.AsyncClient) -> None:
    rid, original, named = await _with_two_versions(client)
    page = (await client.get(f"/resumes/{rid}/versions/compare?a={original.id}&b={named.id}")).text
    assert "<ins>Ada Lovelace</ins>" in page and "Original" in page and "With name" in page
    page = (await client.get(f"/resumes/{rid}/versions/compare?a={named.id}&b=draft")).text
    assert "No differences." in page
    assert (await client.get(f"/resumes/{rid}/versions/compare?a=nope")).status_code == 404
    other = uuid.uuid4()
    assert (await client.get(f"/resumes/{rid}/versions/compare?a={other}")).status_code == 404


async def test_restore_keeps_history_and_unsaved_work(client: httpx.AsyncClient) -> None:
    rid, original, named = await _with_two_versions(client)
    # Unsaved draft edit after the last saved version.
    await client.post(f"/resumes/{rid}/nodes/{_contact(rid)}", data={"name": "Unsaved Name"})

    resp = await client.post(f"/resumes/{rid}/versions/{original.id}/restore")
    assert resp.status_code == 303 and resp.headers["location"] == f"/resumes/{rid}"
    names = [v.name for v in versions(rid)]
    assert names == [
        "Original",
        "With name",
        "Draft before restoring “Original”",
        "Restored: Original",
    ]
    by_name = {v.name: v for v in versions(rid)}
    assert by_name["Draft before restoring “Original”"].content.contact.name == "Unsaved Name"
    with admin_session() as s:
        resume = s.get_one(Resume, rid)
        assert resume.content == original.content
        assert resume.current_version_id == by_name["Restored: Original"].id

    # Restoring when the draft is already saved doesn't add a redundant snapshot.
    await client.post(f"/resumes/{rid}/versions/{named.id}/restore")
    assert [v.name for v in versions(rid)][-1] == "Restored: With name"
    assert len(versions(rid)) == 5


async def test_rename_and_delete_versions(client: httpx.AsyncClient) -> None:
    rid, original, named = await _with_two_versions(client)
    snapshot = json.dumps(dump_resume(named.content))
    resp = await client.post(
        f"/resumes/{rid}/versions/{named.id}/rename", data={"name": "Acme PM", "note": "sent 3 Nov"}
    )
    assert resp.status_code == 303
    renamed = versions(rid)[-1]
    assert (renamed.name, renamed.note) == ("Acme PM", "sent 3 Nov")
    assert json.dumps(dump_resume(renamed.content)) == snapshot  # content still frozen
    bad = await client.post(f"/resumes/{rid}/versions/{named.id}/rename", data={"name": " "})
    assert bad.status_code == 422

    page = (await client.get(f"/resumes/{rid}/versions")).text
    assert "Acme PM" in page and "sent 3 Nov" in page and "Compare to draft" in page

    assert (await client.post(f"/resumes/{rid}/versions/{named.id}/delete")).status_code == 303
    assert [v.name for v in versions(rid)] == ["Original"]
    with admin_session() as s:
        assert s.get_one(Resume, rid).current_version_id is None  # deleted the current one
    assert (await client.post(f"/resumes/{rid}/versions/{named.id}/delete")).status_code == 404


async def test_version_actions_are_user_scoped(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        rid, original, _ = await _with_two_versions(alice)
        await signed_in(bob, "bob@example.com")
        bobs = await create(bob, "Bob's")
        base = f"/resumes/{rid}/versions/{original.id}"
        assert (await bob.post(f"{base}/restore")).status_code == 404
        assert (await bob.post(f"{base}/delete")).status_code == 404
        assert (await bob.post(f"{base}/rename", data={"name": "x"})).status_code == 404
        assert (
            await bob.get(f"/resumes/{rid}/versions/compare?a={original.id}")
        ).status_code == 404
        # Bob's own resume can't reach Alice's version either.
        assert (
            await bob.get(f"/resumes/{bobs}/versions/compare?a={original.id}")
        ).status_code == 404
        assert (
            await bob.post(f"/resumes/{bobs}/versions/{original.id}/restore")
        ).status_code == 404
        assert len(versions(rid)) == 2
