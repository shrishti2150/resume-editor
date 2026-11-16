"""RE-38: export all data, delete account (everything goes), PII-safe logs, privacy page."""

import json
import logging
import uuid

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.account.service import owned_models
from app.db import Base
from app.log_privacy import install_log_redaction, redact
from app.models.resume import Resume
from app.models.user import AccessToken, OAuthAccount, User
from app.resume.samples import sample_resume
from tests.conftest import admin_session
from tests.test_auth import PASSWORD
from tests.test_resumes import create, signed_in

EMAIL = "ada@example.com"


async def populate(client: httpx.AsyncClient, email: str = EMAIL) -> uuid.UUID:
    """A user with data in as many tables as the HTTP API reaches without AI."""
    await signed_in(client, email)
    rid = await create(client, "Ada's resume")
    with admin_session() as s:
        s.get_one(Resume, rid).content = sample_resume()
        s.commit()
    await client.post(f"/resumes/{rid}/versions", data={"name": "v1"})
    await client.post(
        "/vault",
        data={
            "kind": "achievement",
            "title": "Cut costs 20%",
            "notes": "",
            "tags": "",
            "start_date": "",
            "end_date": "",
        },
    )
    await client.post("/linkedin/url", data={"url": "https://www.linkedin.com/in/ada-example"})
    with admin_session() as s:
        return s.scalars(select(User.id).where(User.email == email)).one()


def rows_for(user_id: uuid.UUID) -> dict[str, int]:
    with admin_session() as s:
        counts = {
            m.__tablename__: s.scalar(
                select(func.count()).select_from(m).where(m.user_id == user_id)
            )
            or 0
            for m in owned_models()
        }
        for model in (AccessToken, OAuthAccount):
            counts[model.__tablename__] = (
                s.scalar(select(func.count()).select_from(model).where(model.user_id == user_id))
                or 0
            )
        counts["user"] = (
            s.scalar(select(func.count()).select_from(User).where(User.id == user_id)) or 0
        )
    return counts


# --- export ---------------------------------------------------------------------------


async def test_export_contains_every_owned_table_and_no_secrets(client: httpx.AsyncClient) -> None:
    user_id = await populate(client)
    resp = await client.get("/account/export.json")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")
    assert "attachment" in resp.headers["content-disposition"]
    assert resp.headers["cache-control"] == "no-store"
    data = resp.json()

    assert data["account"] == {
        "id": str(user_id),
        "email": EMAIL,
        "is_verified": False,
        "linked_logins": [],
    }
    # Every UserOwned table is present (new tables are exported automatically).
    assert set(data["data"]) == {m.__tablename__ for m in owned_models()}
    assert len(data["data"]["resume"]) == 1
    resume = data["data"]["resume"][0]
    assert resume["name"] == "Ada's resume"
    assert resume["content"]["contact"]["name"] == sample_resume().contact.name
    assert len(data["data"]["version"]) == 2  # "Original" + "v1"
    assert data["data"]["vault_item"][0]["title"] == "Cut costs 20%"
    assert all(r["user_id"] == str(user_id) for rows in data["data"].values() for r in rows)

    text = resp.text
    with admin_session() as s:
        user = s.get_one(User, user_id)
        token = s.scalars(select(AccessToken.token).where(AccessToken.user_id == user_id)).first()
    assert user.hashed_password not in text and "hashed_password" not in text
    assert token and token not in text


async def test_export_only_has_own_data(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        await populate(alice, "alice@example.com")
        await signed_in(bob, "bob@example.com")
        data = (await bob.get("/account/export.json")).json()
        assert data["account"]["email"] == "bob@example.com"
        assert all(rows == [] for rows in data["data"].values())
        assert "alice" not in json.dumps(data)


async def test_export_and_account_need_login(client: httpx.AsyncClient) -> None:
    assert (await client.get("/account/export.json")).status_code == 401
    assert (await client.get("/account")).status_code == 401
    resp = await client.post("/account/delete", data={"confirm_email": EMAIL})
    assert resp.status_code == 401


# --- delete -----------------------------------------------------------------------------


async def test_delete_account_removes_everything(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as ada,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        ada_id = await populate(ada)
        bob_id = await populate(bob, "bob@example.com")
        before = rows_for(ada_id)
        assert before["resume"] and before["version"] and before["vault_item"]
        assert before["linkedin_profile"] and before["accesstoken"] and before["user"]
        bob_before = rows_for(bob_id)

        resp = await ada.post(
            "/account/delete", data={"confirm_email": "ADA@example.com ", "password": PASSWORD}
        )
        assert resp.status_code == 303 and resp.headers["location"] == "/account-deleted"
        assert (
            're_session=""' in resp.headers["set-cookie"]
            or "Max-Age=0" in resp.headers["set-cookie"]
        )
        assert all(n == 0 for n in rows_for(ada_id).values()), rows_for(ada_id)
        assert rows_for(bob_id) == bob_before  # nobody else is touched

        # The old session no longer works, even if the cookie were replayed.
        assert (await ada.get("/account")).status_code == 401
        page = await ada.get("/account-deleted")
        assert page.status_code == 200 and "has been deleted" in page.text
        # The email can be registered again from scratch.
        await signed_in(ada, EMAIL)


@pytest.mark.parametrize(
    ("form", "message"),
    [
        ({"confirm_email": "someone@else.com", "password": PASSWORD}, "Type your email"),
        ({"confirm_email": "", "password": PASSWORD}, "Type your email"),
        ({"confirm_email": EMAIL, "password": "wrong-password"}, "password is wrong"),
        ({"confirm_email": EMAIL}, "password is wrong"),
    ],
)
async def test_delete_needs_confirmation(
    client: httpx.AsyncClient, form: dict[str, str], message: str
) -> None:
    user_id = await populate(client)
    resp = await client.post("/account/delete", data=form)
    assert resp.status_code == 400 and message in resp.text
    assert rows_for(user_id)["user"] == 1 and rows_for(user_id)["resume"] == 1


async def test_cascades_cover_every_user_table() -> None:
    """Deleting the user row must take every user-data row with it."""
    for name, table in Base.metadata.tables.items():
        if name == "user":
            continue
        fks = [fk for fk in table.foreign_keys if fk.column.table.name == "user"]
        assert fks and all((fk.ondelete or "").upper() == "CASCADE" for fk in fks), name


# --- account & privacy pages ---------------------------------------------------------------


async def test_account_and_privacy_pages(client: httpx.AsyncClient) -> None:
    privacy = await client.get("/privacy")  # public
    assert privacy.status_code == 200
    for phrase in ("Anthropic", "AI provider", "written to disk", "/account", "Delete"):
        assert phrase in privacy.text
    assert 'href="/privacy"' in (await client.get("/register")).text

    await signed_in(client)
    page = (await client.get("/account")).text
    assert "/account/export.json" in page and 'action="/account/delete"' in page
    assert 'name="password"' in page
    assert 'href="/account"' in (await client.get("/")).text
    assert 'href="/privacy"' in (await client.get("/")).text


# --- logs ---------------------------------------------------------------------------------


def test_redact() -> None:
    assert redact("user ada.l+x@example.co.uk signed in") == "user [email] signed in"
    assert (
        redact('"GET /verify?token=abc.DEF-123 HTTP/1.1" 200')
        == '"GET /verify?token=[redacted] HTTP/1.1" 200'
    )
    assert redact("GET /auth/google/callback?code=xyz&state=s1") == (
        "GET /auth/google/callback?code=[redacted]&state=[redacted]"
    )
    assert redact("resume=1b2c version=3") == "resume=1b2c version=3"
    # If htmx fails to load, a form can fall back to GET; credentials must not reach the log.
    assert redact("GET /login?username=a@b.co&password=hunter2 HTTP/1.1") == (
        "GET /login?username=[email]&password=[redacted] HTTP/1.1"
    )


def test_log_records_are_redacted(caplog: pytest.LogCaptureFixture) -> None:
    install_log_redaction()
    log = logging.getLogger("test.privacy")
    with caplog.at_level(logging.INFO):
        log.info("hello %s", "ada@example.com")
        # uvicorn's access logger keeps a 5-tuple of args; the shape must survive.
        log.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1", "GET", "/verify?token=secret", "1.1", 200)
        log.info("plain %s", uuid.UUID(int=1))
    first, access, plain = caplog.records[-3:]
    assert first.getMessage() == "hello [email]"
    assert isinstance(access.args, tuple) and len(access.args) == 5
    assert "secret" not in access.getMessage() and "token=[redacted]" in access.getMessage()
    assert plain.getMessage() == f"plain {uuid.UUID(int=1)}"


async def test_flows_do_not_log_pii(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        await populate(client)
        await client.get("/account/export.json")
        await client.post("/account/delete", data={"confirm_email": EMAIL, "password": PASSWORD})
    text = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (EMAIL, sample_resume().contact.name, "Cut costs 20%", "ada-example"):
        assert secret not in text
