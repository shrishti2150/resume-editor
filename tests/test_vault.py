"""RE-36: career vault add / edit / delete / search / filter."""

import uuid

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from app.models.vault import VaultItem
from app.schemas.vault import VaultItemIn
from tests.conftest import admin_session
from tests.test_resumes import signed_in


def items() -> list[VaultItem]:
    with admin_session() as s:
        return list(s.query(VaultItem).order_by(VaultItem.created_at).all())


def form(**kw: str) -> dict[str, str]:
    data = {
        "kind": "achievement",
        "title": "Cut AWS costs 30%",
        "notes": "",
        "start_date": "",
        "end_date": "",
        "tags": "",
    }
    data.update(kw)
    return data


# --- schema -------------------------------------------------------------------------------


def test_tags_are_normalised() -> None:
    item = VaultItemIn(kind="skill", title="Terraform", tags=" AWS, #infra,aws , Cloud  Cost,, ")
    assert item.tags == ["aws", "infra", "cloud cost"]


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"title": "  "}, "at least 1 character"),
        ({"kind": "hobby"}, "Input should be"),
        ({"start_date": "March 2020"}, "should match pattern"),
        ({"start_date": "2022", "end_date": "2021"}, "end date is before start date"),
        ({"tags": ",".join(f"t{i}" for i in range(21))}, "at most 20 tags"),
    ],
)
def test_validation(kw: dict[str, str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        VaultItemIn.model_validate(form(**kw))


# --- pages ----------------------------------------------------------------------------------


async def test_add_edit_delete(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    page = (await client.get("/vault")).text
    assert "Career vault" in page and "+ Add to vault" in page

    resp = await client.post(
        "/vault",
        data=form(
            notes="Moved batch jobs to spot instances.\nSaved $120k/yr.",
            start_date="2023-01",
            end_date="2023-06",
            tags="aws, cost",
        ),
    )
    assert resp.status_code == 303
    [item] = items()
    assert (item.kind, item.title, item.tags) == (
        "achievement",
        "Cut AWS costs 30%",
        ["aws", "cost"],
    )
    assert (item.start_date, item.end_date) == ("2023-01", "2023-06")
    page = (await client.get("/vault")).text
    assert "Saved $120k/yr." in page and "#aws" in page

    resp = await client.post(
        f"/vault/{item.id}", data=form(kind="metric", title="Saved $120k/yr", tags="aws")
    )
    assert resp.status_code == 303
    [item] = items()
    assert (item.kind, item.title, item.tags, item.notes) == (
        "metric",
        "Saved $120k/yr",
        ["aws"],
        "",
    )

    assert (await client.post(f"/vault/{item.id}/delete")).status_code == 303
    assert items() == []
    assert (await client.post(f"/vault/{item.id}/delete")).status_code == 404


async def test_invalid_input_rerenders_with_message_and_values(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    resp = await client.post("/vault", data=form(title="Keep my typing", start_date="Spring"))
    assert resp.status_code == 422
    assert "Start: use YYYY or YYYY-MM" in resp.text
    assert 'value="Keep my typing"' in resp.text
    assert items() == []


async def test_search_and_filters(client: httpx.AsyncClient) -> None:
    await signed_in(client)
    for title, kind, tags, notes in [
        ("Cut AWS costs 30%", "achievement", "aws, cost", "spot instances"),
        ("Built design system", "project", "design, leadership", "used by 6 squads"),
        ("Mentored 4 engineers", "achievement", "leadership", ""),
    ]:
        await client.post("/vault", data=form(title=title, kind=kind, tags=tags, notes=notes))

    def shown(page: str) -> list[str]:
        return [t for t in ("Cut AWS costs", "Built design system", "Mentored 4") if t in page]

    assert shown((await client.get("/vault?q=SPOT")).text) == ["Cut AWS costs"]  # notes, any case
    assert shown((await client.get("/vault?q=leadership")).text) == [
        "Built design system",
        "Mentored 4",
    ]
    assert shown((await client.get("/vault?tag=leadership&kind=project")).text) == [
        "Built design system"
    ]
    assert shown((await client.get("/vault?q=design squads")).text) == [
        "Built design system"
    ]  # all words
    page = (await client.get("/vault?q=nothing-matches")).text
    assert "No items match" in page and "0 of 3 items" in page
    page = (await client.get("/vault")).text
    assert "#leadership (2)" in page  # tag counts, most used first
    assert page.index("#leadership (2)") < page.index("#aws (1)")


async def test_vault_requires_login(client: httpx.AsyncClient) -> None:
    assert (await client.get("/vault")).status_code == 401
    assert (await client.post("/vault", data=form())).status_code == 401


async def test_vault_is_user_scoped(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        await signed_in(alice, "alice@example.com")
        await signed_in(bob, "bob@example.com")
        await alice.post("/vault", data=form(title="Alice secret win", tags="private"))
        [item] = items()
        page = (await bob.get("/vault?q=secret")).text
        assert "Alice secret win" not in page and "#private" not in page
        assert (await bob.post(f"/vault/{item.id}", data=form(title="pwned"))).status_code == 404
        assert (await bob.post(f"/vault/{item.id}/delete")).status_code == 404
        assert (await bob.post(f"/vault/{uuid.uuid4()}/delete")).status_code == 404
        assert items()[0].title == "Alice secret win"


# --- RE-37: use vault items in resumes ---------------------------------------------------

from app.models.resume import Resume  # noqa: E402
from app.resume.samples import sample_resume  # noqa: E402
from app.schemas.resume import ExperienceSection, ResumeDocument, SkillsSection  # noqa: E402
from tests.test_resumes import create  # noqa: E402


async def _resume_and_vault(client: httpx.AsyncClient) -> tuple[uuid.UUID, VaultItem]:
    await signed_in(client)
    rid = await create(client, "Mine")
    with admin_session() as s:
        s.get_one(Resume, rid).content = sample_resume()
        s.commit()
    await client.post(
        "/vault", data=form(title="Won the 2023 hackathon", notes="Team of 3", tags="awards")
    )
    return rid, items()[0]


def _doc(rid: uuid.UUID) -> "ResumeDocument":
    with admin_session() as s:
        return s.get_one(Resume, rid).content


def _snapshot(item: VaultItem) -> tuple[object, ...]:
    return (
        item.kind,
        item.title,
        item.notes,
        item.start_date,
        item.end_date,
        item.tags,
        item.updated_at,
    )


async def test_insert_vault_item_as_bullet_and_skill(client: httpx.AsyncClient) -> None:
    rid, item = await _resume_and_vault(client)
    before = _snapshot(item)
    doc = _doc(rid)
    exp = doc.sections[1]
    assert isinstance(exp, ExperienceSection)
    entry = exp.entries[0]

    picker = await client.get(f"/resumes/{rid}/vault-picker?target={entry.id}")
    assert picker.status_code == 200
    assert "Won the 2023 hackathon" in picker.text and "as a new bullet" in picker.text

    resp = await client.post(
        f"/resumes/{rid}/nodes/{entry.id}/from-vault", data={"item_id": str(item.id)}
    )
    assert resp.status_code == 200 and 'id="editor"' in resp.text
    new_entry = _doc(rid).find(entry.id)
    assert [b.text for b in new_entry.bullets][-1] == "Won the 2023 hackathon"  # type: ignore[union-attr]

    skills = doc.sections[3]
    assert isinstance(skills, SkillsSection)
    group = skills.entries[0]
    assert "as a skill" in (await client.get(f"/resumes/{rid}/vault-picker?target={group.id}")).text
    await client.post(f"/resumes/{rid}/nodes/{group.id}/from-vault", data={"item_id": str(item.id)})
    assert _doc(rid).find(group.id).skills[-1] == "Won the 2023 hackathon"  # type: ignore[union-attr]

    assert _snapshot(items()[0]) == before  # the vault item itself is untouched


async def test_vault_picker_rejects_bad_targets(client: httpx.AsyncClient) -> None:
    rid, item = await _resume_and_vault(client)
    doc = _doc(rid)
    assert (
        await client.get(f"/resumes/{rid}/vault-picker?target={doc.contact.id}")
    ).status_code == 404
    assert (
        await client.get(f"/resumes/{rid}/vault-picker?target={uuid.uuid4()}")
    ).status_code == 404
    resp = await client.post(
        f"/resumes/{rid}/nodes/{doc.sections[0].id}/from-vault", data={"item_id": str(item.id)}
    )
    assert resp.status_code == 400  # summary section can't take a vault item
    resp = await client.post(
        f"/resumes/{rid}/nodes/{doc.sections[1].entries[0].id}/from-vault",  # type: ignore[union-attr]
        data={"item_id": str(uuid.uuid4())},
    )
    assert resp.status_code == 404


async def test_cannot_insert_another_users_vault_item(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        rid, _ = await _resume_and_vault(alice)
        await signed_in(bob, "bob@example.com")
        await bob.post("/vault", data=form(title="BOB ONLY"))
        bobs_item = next(i for i in items() if i.title == "BOB ONLY")
        entry = _doc(rid).sections[1].entries[0]  # type: ignore[union-attr]
        resp = await alice.post(
            f"/resumes/{rid}/nodes/{entry.id}/from-vault", data={"item_id": str(bobs_item.id)}
        )
        assert resp.status_code == 404
        picker = (await alice.get(f"/resumes/{rid}/vault-picker?target={entry.id}")).text
        assert "BOB ONLY" not in picker
