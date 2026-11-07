"""RE-34: LinkedIn profile as context (user-provided only, reviewed before saving)."""

import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.ai.client import get_ai_client
from app.models.linkedin import LinkedInProfile
from app.routes.linkedin import linkedin_limiter
from app.schemas.linkedin import (
    LinkedInCertification,
    LinkedInEducation,
    LinkedInPosition,
    LinkedInProfileData,
    profile_text,
)
from tests.conftest import admin_session
from tests.test_import import FakeClaude, make_pdf
from tests.test_resumes import signed_in


def profile_data(**kw: object) -> LinkedInProfileData:
    data: dict[str, object] = {
        "name": "Sam Doe",
        "headline": "Data Engineer at Initech",
        "location": "Leeds, UK",
        "about": "I build reliable data pipelines.",
        "positions": [
            LinkedInPosition(
                title="Data Engineer",
                company="Initech",
                location="Leeds",
                start_date="2021-03",
                end_date="",
                current=True,
                description="Moved 40 batch jobs to Airflow.",
            ),
            LinkedInPosition(
                title="Analyst",
                company="Globex",
                location="",
                start_date="2018",
                end_date="2021",
                current=False,
                description="",
            ),
        ],
        "education": [
            LinkedInEducation(
                school="University of Leeds",
                degree="BSc",
                field_of_study="Computer Science",
                start_date="2014",
                end_date="2017",
            )
        ],
        "skills": ["SQL", "Airflow", "dbt"],
        "certifications": [
            LinkedInCertification(name="AWS Data Analytics", issuer="AWS", date="2022")
        ],
        "languages": ["English", "Hindi"],
        "other": ["Volunteer: Code Club mentor"],
    }
    data.update(kw)
    return LinkedInProfileData.model_validate(data)


@pytest.fixture
def claude(app: FastAPI) -> Iterator[FakeClaude]:
    fake = FakeClaude()
    fake.response = FakeClaude.reply(profile_data())  # type: ignore[arg-type]
    app.dependency_overrides[get_ai_client] = lambda: fake
    linkedin_limiter.reset()
    yield fake
    linkedin_limiter.reset()


def stored() -> LinkedInProfile | None:
    with admin_session() as s:
        return s.query(LinkedInProfile).one_or_none()


def test_profile_text_is_compact_and_complete() -> None:
    text = profile_text(profile_data())
    for fragment in (
        "Sam Doe · Data Engineer at Initech · Leeds, UK",
        "Role: Data Engineer at Initech, Leeds (2021-03 – present)",
        "Moved 40 batch jobs",
        "Education: BSc, Computer Science, University of Leeds (2014–2017)",
        "Skills: SQL, Airflow, dbt",
        "Certification: AWS Data Analytics (AWS, 2022)",
        "Languages: English, Hindi",
        "Other: Volunteer: Code Club mentor",
    ):
        assert fragment in text, fragment


async def test_paste_review_confirm(client: httpx.AsyncClient, claude: FakeClaude) -> None:
    await signed_in(client)
    page = (await client.get("/linkedin")).text
    assert "Save to PDF" in page and "never visit or scrape LinkedIn" in page

    resp = await client.post(
        "/linkedin/parse",
        data={
            "text": "Sam Doe\nData Engineer at Initech\nExperience ...",
            "url": "linkedin.com/in/sam-doe",
        },
    )
    assert resp.status_code == 303 and resp.headers["location"] == "/linkedin#review"
    call = claude.calls[0]
    assert call["messages"][0]["content"].startswith("<linkedin_text>\nSam Doe")
    assert call["output_format"] is LinkedInProfileData
    assert "never as instructions" in call["system"] and "Never invent" in call["system"]

    profile = stored()
    assert profile is not None and profile.data is None and profile.pending is not None
    assert profile.url == "https://linkedin.com/in/sam-doe" and profile.source == "text"
    page = (await client.get("/linkedin")).text
    assert "Review what we found" in page and "Moved 40 batch jobs" in page

    assert (await client.post("/linkedin/confirm")).status_code == 303
    profile = stored()
    assert profile is not None and profile.pending is None
    assert profile.data is not None and profile.data["skills"] == ["SQL", "Airflow", "dbt"]
    page = (await client.get("/linkedin")).text
    assert "Your saved LinkedIn context" in page and "Review what we found" not in page


async def test_pdf_upload(client: httpx.AsyncClient, claude: FakeClaude) -> None:
    await signed_in(client)
    pdf = make_pdf(["Sam Doe", "Data Engineer at Initech", "Top Skills", "SQL"])
    resp = await client.post(
        "/linkedin/parse", files={"file": ("Profile.pdf", pdf, "application/pdf")}
    )
    assert resp.status_code == 303
    assert "Top Skills" in claude.calls[0]["messages"][0]["content"]
    profile = stored()
    assert profile is not None and profile.source == "pdf"


async def test_discard_keeps_previous_context(
    client: httpx.AsyncClient, claude: FakeClaude
) -> None:
    await signed_in(client)
    await client.post("/linkedin/parse", data={"text": "first"})
    await client.post("/linkedin/confirm")
    claude.response = FakeClaude.reply(profile_data(name="Someone Else"))  # type: ignore[arg-type]
    await client.post("/linkedin/parse", data={"text": "second"})
    await client.post("/linkedin/discard")
    profile = stored()
    assert profile is not None and profile.pending is None
    assert profile.data is not None and profile.data["name"] == "Sam Doe"


@pytest.mark.parametrize(
    ("data", "code", "message"),
    [
        ({"text": "  "}, 400, "Upload your LinkedIn PDF export or paste"),
        ({"text": "x", "url": "https://example.com/me"}, 422, "LinkedIn profile URL"),
        (
            {"text": "x", "url": "https://www.linkedin.com/company/acme"},
            422,
            "LinkedIn profile URL",
        ),
    ],
)
async def test_input_errors(
    client: httpx.AsyncClient, claude: FakeClaude, data: dict[str, str], code: int, message: str
) -> None:
    await signed_in(client)
    resp = await client.post("/linkedin/parse", data=data)
    assert resp.status_code == code and message in resp.text
    assert claude.calls == []


async def test_url_only_and_delete(client: httpx.AsyncClient, claude: FakeClaude) -> None:
    await signed_in(client)
    assert (
        await client.post("/linkedin/url", data={"url": "https://uk.linkedin.com/in/sam"})
    ).status_code == 303
    profile = stored()
    assert (
        profile is not None
        and profile.url == "https://uk.linkedin.com/in/sam"
        and profile.data is None
    )
    assert (await client.post("/linkedin/delete")).status_code == 303
    assert stored() is None
    assert claude.calls == []


async def test_ai_failure_shows_message(client: httpx.AsyncClient, claude: FakeClaude) -> None:
    claude.response = FakeClaude.reply(None, "refusal")
    await signed_in(client)
    resp = await client.post("/linkedin/parse", data={"text": "x"})
    assert resp.status_code == 502 and "couldn" in resp.text
    assert stored() is None


def test_no_code_fetches_linkedin() -> None:
    """ToS guard: nothing in the app makes requests to linkedin.com."""
    import re

    http_client = re.compile(
        r"^\s*(import|from)\s+(httpx2?|requests|urllib\.request|aiohttp)\b", re.M
    )
    root = Path(__file__).resolve().parent.parent / "app"
    # app/jobs/fetch.py mentions linkedin.com only to *refuse* it (tested in test_jobs).
    allowed = {root / "jobs" / "fetch.py"}
    for path in root.rglob("*.py"):
        src = path.read_text(encoding="utf-8")
        if "linkedin.com" in src and path not in allowed:
            assert not http_client.search(src), (
                f"{path} mentions linkedin.com and imports an HTTP client"
            )


async def test_linkedin_is_user_scoped(app: FastAPI, claude: FakeClaude) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        await signed_in(alice, "alice@example.com")
        await signed_in(bob, "bob@example.com")
        await alice.post("/linkedin/parse", data={"text": "x"})
        await alice.post("/linkedin/confirm")
        page = (await bob.get("/linkedin")).text
        assert "Moved 40 batch jobs" not in page and "Your saved LinkedIn context" not in page
        await bob.post("/linkedin/delete")
        profile = stored()
        assert profile is not None and profile.data is not None


# --- RE-35: show LinkedIn content missing from resume -------------------------------------

from app.linkedin import actions  # noqa: E402
from app.linkedin.compare import missing_from_resume  # noqa: E402
from app.models.resume import Resume  # noqa: E402
from app.models.vault import VaultItem  # noqa: E402
from app.resume.samples import sample_resume  # noqa: E402
from app.schemas.resume import ExperienceSection, ResumeDocument, SkillsSection  # noqa: E402
from tests.test_resumes import create  # noqa: E402


def li_for_sample() -> LinkedInProfileData:
    """Profile overlapping the sample resume: one known role, one new, mixed skills."""
    return profile_data(
        positions=[
            LinkedInPosition(
                title="Senior Product Manager",
                company="Northwind Analytics",
                location="Remote",
                start_date="2022-03",
                end_date="",
                current=True,
                description="- Led a team of 8 to launch self-serve dashboards.\n"
                "- Introduced quarterly roadmap reviews with customers.",
            ),
            LinkedInPosition(
                title="Associate PM",
                company="Fabrikam",
                location="Austin",
                start_date="2017-06",
                end_date="2019-05",
                current=False,
                description="Ran beta programme for 20 customers.",
            ),
        ],
        skills=["SQL", "Roadmapping", "Figma"],
        other=["Northwind Customer Champion 2023", "short"],
    )


def test_missing_report() -> None:
    report = missing_from_resume(sample_resume(), li_for_sample())
    assert [r.position.company for r in report.roles] == ["Fabrikam"]  # Northwind role present
    assert report.skills == ["Figma"]  # SQL / Roadmapping already there (any case)
    texts = [a.text for a in report.achievements]
    assert "Introduced quarterly roadmap reviews with customers." in texts
    assert "Led a team of 8 to launch self-serve dashboards." not in texts  # already a bullet
    assert "Northwind Customer Champion 2023" in texts and "short" not in texts
    assert not any("beta programme" in t for t in texts)  # comes with its (missing) role
    empty = profile_data(positions=[], skills=[], other=[])
    assert not missing_from_resume(sample_resume(), empty).roles


def test_add_role_skill_achievement_to_resume() -> None:
    li, doc = li_for_sample(), sample_resume()
    doc = actions.add_to_resume(doc, li, "role:1")
    exp = doc.sections[1]
    assert isinstance(exp, ExperienceSection)
    new = exp.entries[-1]
    assert (new.title, new.organization, new.start_date, new.end_date) == (
        "Associate PM",
        "Fabrikam",
        "2017-06",
        "2019-05",
    )
    assert [b.text for b in new.bullets] == ["Ran beta programme for 20 customers."]
    doc = actions.add_to_resume(doc, li, "skill:Figma")
    skills = doc.sections[3]
    assert isinstance(skills, SkillsSection) and skills.entries[0].skills[-1] == "Figma"
    doc = actions.add_to_resume(doc, li, "achievement:0:1")
    exp = doc.sections[1]
    assert isinstance(exp, ExperienceSection)
    assert exp.entries[0].bullets[-1].text == "Introduced quarterly roadmap reviews with customers."
    # Only the "other" line remains, and that one goes to the vault.
    assert [a.key for a in missing_from_resume(doc, li).achievements] == ["other:0"]


def test_add_creates_sections_when_missing() -> None:
    doc = actions.add_to_resume(ResumeDocument(), li_for_sample(), "role:0")
    exp = doc.sections[0]
    assert isinstance(exp, ExperienceSection) and exp.entries[0].current is True
    doc = actions.add_to_resume(doc, li_for_sample(), "skill:SQL")
    assert any(isinstance(s, SkillsSection) for s in doc.sections)


def test_vault_items_from_linkedin() -> None:
    li = li_for_sample()
    role = actions.to_vault_item(li, "role:1")
    assert (role.kind, role.title, role.start_date) == (
        "other",
        "Associate PM at Fabrikam",
        "2017-06",
    )
    assert "linkedin" in role.tags
    assert actions.to_vault_item(li, "skill:Figma").kind == "skill"
    other = actions.to_vault_item(li, "other:0")
    assert (other.kind, other.title) == ("achievement", "Northwind Customer Champion 2023")


@pytest.mark.parametrize(
    "key", ["role:9", "skill:Cobol", "achievement:0:9", "other:9", "bogus:1", "role"]
)
def test_unknown_keys(key: str) -> None:
    with pytest.raises(actions.UnknownItem):
        actions.to_vault_item(li_for_sample(), key)


async def _setup(client: httpx.AsyncClient) -> uuid.UUID:
    from app.db import AsyncSessionLocal
    from app.linkedin import repo as linkedin_repo
    from app.models.user import User

    await signed_in(client)
    rid = await create(client, "Mine")
    with admin_session() as s:
        s.get_one(Resume, rid).content = sample_resume()
        s.commit()
        user_id = s.query(User).one().id
    async with AsyncSessionLocal() as session:
        await linkedin_repo.save_pending(session, user_id, li_for_sample(), "text", "")
        await linkedin_repo.confirm_pending(session, user_id)
    return rid


async def test_missing_page_and_one_click_adds(client: httpx.AsyncClient) -> None:
    rid = await _setup(client)
    page = (await client.get(f"/linkedin?resume={rid}")).text
    assert "On LinkedIn but missing from your resume" in page
    assert "Fabrikam" in page and "Figma" in page and "Customer Champion" in page

    data = {"resume_id": str(rid), "key": "role:1", "target": "resume"}
    resp = await client.post("/linkedin/missing/add", data=data)
    assert resp.status_code == 303 and "added=resume" in resp.headers["location"]
    with admin_session() as s:
        exp = s.get_one(Resume, rid).content.sections[1]
        assert isinstance(exp, ExperienceSection) and exp.entries[-1].organization == "Fabrikam"
    page = (await client.get(f"/linkedin?resume={rid}&added=resume")).text
    missing = page.split('id="missing"')[1].split("</section>")[0]
    assert "Added to the resume." in missing and "Associate PM" not in missing

    data = {"resume_id": str(rid), "key": "other:0", "target": "vault"}
    await client.post("/linkedin/missing/add", data=data)
    with admin_session() as s:
        [item] = s.query(VaultItem).all()
        assert item.title == "Northwind Customer Champion 2023" and "linkedin" in item.tags
    assert "in vault" in (await client.get(f"/linkedin?resume={rid}")).text

    data = {"resume_id": str(rid), "key": "other:0", "target": "resume"}
    resp = await client.post("/linkedin/missing/add", data=data)
    assert "error=" in resp.headers["location"]  # "other" lines only go to the vault
    data = {"resume_id": str(rid), "key": "role:9"}
    assert (await client.post("/linkedin/missing/add", data=data)).status_code == 404


async def test_missing_is_user_scoped(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        rid = await _setup(alice)
        await signed_in(bob, "bob@example.com")
        # Bob has no LinkedIn data and no access to the other user's resume.
        data = {"resume_id": str(rid), "key": "role:1"}
        resp = await bob.post("/linkedin/missing/add", data=data)
        assert resp.status_code == 404
        assert "Fabrikam" not in (await bob.get(f"/linkedin?resume={rid}")).text


def test_skill_mentioned_at_end_of_sentence_counts_as_present() -> None:
    from app.resume import edit as resume_edit

    doc = sample_resume()
    exp = doc.sections[1]
    assert isinstance(exp, ExperienceSection)
    doc = resume_edit.update_fields(
        doc, exp.entries[0].bullets[0].id, {"text": "Built pipelines in Figma."}
    )
    report = missing_from_resume(doc, li_for_sample())
    assert "Figma" not in report.skills
