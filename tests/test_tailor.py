"""RE-25 / RE-26 / RE-27: tailoring with a plan, ID-keyed patches, diff review, locks."""

import json
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.ai.client import get_ai_client
from app.models.chat import ChatEdit
from app.models.job import JobDescription
from app.models.resume import Resume, Version
from app.models.tailoring import Tailoring
from app.resume.samples import sample_resume
from app.routes.tailor import tailor_limiter
from app.schemas.resume import ExperienceSection, ResumeDocument, dump_resume
from app.schemas.tailor import TailorField, TailorOutput, TailorPatch, TailorPlanItem, to_patches
from tests.conftest import admin_session
from tests.test_import import FakeClaude
from tests.test_jobs import JD, analysis
from tests.test_resumes import create, signed_in


def tpatch(target: object, **kw: Any) -> TailorPatch:
    data: dict[str, Any] = {
        "op": "replace",
        "target_id": str(target),
        "fields": [],
        "bullets": [],
        "reason": "fits the job",
        "vault_item_id": "",
    }
    data.update(kw)
    return TailorPatch.model_validate(data)


def output(patches: list[TailorPatch], gaps: list[str] | None = None) -> TailorOutput:
    return TailorOutput(
        plan=[TailorPlanItem(target_id=p.target_id, summary=f"Change {p.reason}") for p in patches],
        patches=patches,
        gaps=gaps if gaps is not None else ["PCI DSS experience"],
    )


# --- conversion ----------------------------------------------------------------------------


def test_to_patches() -> None:
    target = uuid.uuid4()
    patches, notes = to_patches(
        output(
            [
                tpatch(
                    target,
                    fields=[TailorField(name="text", value="New")],
                    vault_item_id=str(target),
                ),
                tpatch("not-a-uuid"),
                tpatch(target, vault_item_id="bad"),
            ]
        )
    )
    assert [p.target_id for p in patches] == [target, target]
    assert patches[0].fields == {"text": "New"} and patches[0].vault_item_id == target
    assert patches[1].vault_item_id is None
    assert len(notes) == 1 and "unknown target" in notes[0]


# --- HTTP flow ---------------------------------------------------------------------------------


@pytest.fixture
def claude(app: FastAPI) -> Iterator[FakeClaude]:
    fake = FakeClaude()
    fake.response = FakeClaude.reply(analysis())  # type: ignore[arg-type]  # for /jobs
    app.dependency_overrides[get_ai_client] = lambda: fake
    tailor_limiter.reset()
    from app.routes.jobs import jd_limiter

    jd_limiter.reset()
    yield fake


def exp(doc: ResumeDocument) -> ExperienceSection:
    s = doc.sections[1]
    assert isinstance(s, ExperienceSection)
    return s


def draft(rid: uuid.UUID) -> ResumeDocument:
    with admin_session() as s:
        return s.get_one(Resume, rid).content


async def setup(client: httpx.AsyncClient) -> tuple[uuid.UUID, uuid.UUID]:
    await signed_in(client)
    rid = await create(client, "Mine")
    with admin_session() as s:
        s.get_one(Resume, rid).content = sample_resume()
        s.commit()
    await client.post("/jobs", data={"text": JD})
    with admin_session() as s:
        job_id = s.query(JobDescription).one().id
    return rid, job_id


async def tailor(
    client: httpx.AsyncClient,
    claude: FakeClaude,
    rid: uuid.UUID,
    job_id: uuid.UUID,
    out: TailorOutput,
    **form: str,
) -> httpx.Response:
    claude.response = FakeClaude.reply(out)  # type: ignore[arg-type]
    return await client.post(f"/resumes/{rid}/tailor", data={"job_id": str(job_id), **form})


async def test_tailoring_proposes_for_review_without_changing_draft(
    client: httpx.AsyncClient, claude: FakeClaude
) -> None:
    rid, job_id = await setup(client)
    before = draft(rid)
    b0 = exp(before).entries[0].bullets[0]
    summary = before.sections[0]
    out = output(
        [
            tpatch(
                b0.id,
                fields=[
                    TailorField(
                        name="text", value="Led 8 engineers shipping B2B payments dashboards"
                    )
                ],
            ),
            tpatch(
                summary.id,
                fields=[TailorField(name="content", value="PM with B2B SaaS and payments focus.")],
            ),
        ]
    )
    resp = await tailor(client, claude, rid, job_id, out)
    assert resp.status_code == 303
    review_url = resp.headers["location"]
    assert draft(rid) == before  # nothing applied yet

    call = claude.calls[-1]
    content = call["messages"][0]["content"]
    assert (
        content.index("<resume_json>")
        < content.index("<job_analysis>")
        < content.index("<job_description>")
    )
    assert "<vault>" not in content and call["output_format"] is TailorOutput
    assert "Never invent facts" in call["system"] and "`gaps`" in call["system"]

    with admin_session() as s:
        t = s.query(Tailoring).one()
        assert t.gaps == ["PCI DSS experience"] and len(t.plan) == 2
        snap = s.get_one(Version, t.snapshot_version_id)
        assert snap.name.startswith("Before tailoring to ") and snap.content == before
        edits = s.query(ChatEdit).filter(ChatEdit.tailoring_id == t.id).all()
        assert len(edits) == 2 and all(e.message_id is None for e in edits)

    page = (await client.get(review_url)).text
    assert "PCI DSS experience" in page and "were <strong>not</strong> written" in page
    assert "Accept all (2)" in page and "Save as new version" in page
    assert "Summary (Summary)" in page and "Experience (Experience)" in page  # grouped per section
    assert "<ins>" in page and "<del>" in page
    # Tailoring edits never show up in the chat panel.
    assert 'class="edit-card' not in (await client.get(f"/resumes/{rid}")).text


async def test_accept_all_then_save_new_version_untouched_sections_identical(
    client: httpx.AsyncClient, claude: FakeClaude
) -> None:
    rid, job_id = await setup(client)
    before = draft(rid)
    b0 = exp(before).entries[0].bullets[0]
    out = output(
        [
            tpatch(
                b0.id,
                fields=[TailorField(name="text", value="Led 8 engineers on payments dashboards")],
            ),
            tpatch(
                uuid.uuid4(), fields=[TailorField(name="text", value="x")]
            ),  # unknown -> invalid
        ]
    )
    review_url = (await tailor(client, claude, rid, job_id, out)).headers["location"]
    resp = await client.post(f"{review_url}/accept-all")
    assert resp.status_code == 303 and "applied=1" in resp.headers["location"]
    after = draft(rid)
    assert after.find(b0.id).text == "Led 8 engineers on payments dashboards"  # type: ignore[union-attr]

    # RE-26: every section the plan didn't touch is byte-identical.
    def section_json(doc: ResumeDocument, i: int) -> str:
        return json.dumps(dump_resume(doc)["sections"][i])

    for i in range(len(before.sections)):
        if i != 1:
            assert section_json(after, i) == section_json(before, i)
    assert json.dumps(exp(after).entries[1].model_dump(mode="json")) == json.dumps(
        exp(before).entries[1].model_dump(mode="json")
    )

    resp = await client.post(f"{review_url}/save", data={"name": "Contoso Payments PM"})
    assert resp.status_code == 303
    with admin_session() as s:
        t = s.query(Tailoring).one()
        saved = s.get_one(Version, t.saved_version_id)
        assert t.status == "saved" and saved.name == "Contoso Payments PM"
        assert saved.job_description_id == job_id and saved.content == after
        original = s.query(Version).filter(Version.name == "Original").one()
        # The original version (an empty resume) is never overwritten.
        assert original.content.sections == [] and original.content.contact.name == ""
    assert "Saved as a version" in (await client.get(review_url)).text


async def test_locked_sections_are_excluded(client: httpx.AsyncClient, claude: FakeClaude) -> None:
    rid, job_id = await setup(client)
    doc = draft(rid)
    summary_id = doc.sections[0].id
    resp = await client.post(
        f"/resumes/{rid}/sections/{summary_id}/lock", data={"back": "https://evil.example"}
    )
    assert (
        resp.status_code == 303 and resp.headers["location"] == f"/resumes/{rid}"
    )  # no open redirect
    assert "🔒 locked" in (await client.get(f"/resumes/{rid}")).text

    out = output([tpatch(summary_id, fields=[TailorField(name="content", value="Rewritten")])])
    await tailor(client, claude, rid, job_id, out)
    assert '"locked":true' in claude.calls[-1]["messages"][0]["content"]
    with admin_session() as s:
        [e] = s.query(ChatEdit).filter(ChatEdit.tailoring_id.isnot(None)).all()
        assert e.status == "invalid" and "locked" in e.error

    await client.post(f"/resumes/{rid}/sections/{summary_id}/lock")  # unlock
    assert "🔒 locked" not in (await client.get(f"/resumes/{rid}")).text
    assert (await client.post(f"/resumes/{rid}/sections/{uuid.uuid4()}/lock")).status_code == 404


async def test_vault_only_when_enabled(client: httpx.AsyncClient, claude: FakeClaude) -> None:
    rid, job_id = await setup(client)
    await client.post(
        "/vault",
        data={
            "kind": "achievement",
            "title": "Built PCI DSS audit tooling",
            "notes": "",
            "tags": "",
            "start_date": "",
            "end_date": "",
        },
    )
    await tailor(client, claude, rid, job_id, output([]))
    assert "<vault>" not in claude.calls[-1]["messages"][0]["content"]
    await tailor(client, claude, rid, job_id, output([]), include_vault="true")
    assert "Built PCI DSS audit tooling" in claude.calls[-1]["messages"][0]["content"]


async def test_ai_failure_keeps_resume_and_shows_message(
    client: httpx.AsyncClient, claude: FakeClaude
) -> None:
    rid, job_id = await setup(client)
    before = draft(rid)
    claude.response = FakeClaude.reply(None, "refusal")
    resp = await client.post(f"/resumes/{rid}/tailor", data={"job_id": str(job_id)})
    assert resp.status_code == 502 and "wasn" in resp.text
    assert draft(rid) == before
    with admin_session() as s:
        assert s.query(Tailoring).count() == 0


async def test_tailoring_is_user_scoped(app: FastAPI, claude: FakeClaude) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        rid, job_id = await setup(alice)
        review_url = (await tailor(alice, claude, rid, job_id, output([]))).headers["location"]
        await signed_in(bob, "bob@example.com")
        bobs = await create(bob, "Bob's")
        assert (await bob.get(review_url)).status_code == 404
        assert (await bob.post(f"{review_url}/accept-all")).status_code == 404
        assert (await bob.post(f"{review_url}/save", data={"name": "x"})).status_code == 404
        # Bob can't tailor Alice's resume, or his own to Alice's job description.
        assert (
            await bob.post(f"/resumes/{rid}/tailor", data={"job_id": str(job_id)})
        ).status_code == 404
        assert (
            await bob.post(f"/resumes/{bobs}/tailor", data={"job_id": str(job_id)})
        ).status_code == 404
        section = draft(rid).sections[0].id
        assert (await bob.post(f"/resumes/{rid}/sections/{section}/lock")).status_code == 404
