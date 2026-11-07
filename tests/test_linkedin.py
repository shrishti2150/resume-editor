"""RE-34: LinkedIn profile as context (user-provided only, reviewed before saving)."""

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

    http_client = re.compile(r"^\s*(import|from)\s+(httpx2?|requests|urllib|aiohttp)\b", re.M)
    root = Path(__file__).resolve().parent.parent / "app"
    for path in root.rglob("*.py"):
        src = path.read_text(encoding="utf-8")
        if "linkedin.com" in src:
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
