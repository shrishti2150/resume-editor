import re
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.auth.users import SESSION_COOKIE
from app.db import engine
from app.models.user import AccessToken, User
from tests.conftest import CapturingEmailSender

PASSWORD = "correct-horse-battery"


async def register(client: httpx.AsyncClient, email: str, password: str = PASSWORD) -> str:
    resp = await client.post("/auth/register", json={"email": email, "password": password})
    assert resp.status_code == 201, resp.text
    user_id: str = resp.json()["id"]
    return user_id


async def login(client: httpx.AsyncClient, email: str, password: str = PASSWORD) -> httpx.Response:
    return await client.post("/auth/login", data={"username": email, "password": password})


def token_from(outbox: CapturingEmailSender, path: str) -> str:
    message = outbox.sent[-1]
    match = re.search(rf"{path}\?token=(\S+)", message.body)
    assert match, message.body
    return match.group(1)


# --- sign up / log in -------------------------------------------------------


async def test_register_hashes_password(client: httpx.AsyncClient) -> None:
    await register(client, "ada@example.com")
    with Session(engine) as s:
        query = select(User).where(User.__table__.c.email == "ada@example.com")
        user = s.scalars(query).unique().one()
    assert user.hashed_password != PASSWORD
    assert user.hashed_password.startswith("$argon2")
    assert user.is_verified is False


async def test_register_duplicate_email_rejected(client: httpx.AsyncClient) -> None:
    await register(client, "ada@example.com")
    resp = await client.post(
        "/auth/register", json={"email": "ada@example.com", "password": PASSWORD}
    )
    assert resp.status_code == 400
    assert resp.json()["detail"] == "REGISTER_USER_ALREADY_EXISTS"


async def test_login_wrong_password(client: httpx.AsyncClient) -> None:
    await register(client, "ada@example.com")
    resp = await login(client, "ada@example.com", "wrong-password")
    assert resp.status_code == 400
    assert SESSION_COOKIE not in resp.cookies


async def test_login_sets_httponly_expiring_cookie(client: httpx.AsyncClient) -> None:
    await register(client, "ada@example.com")
    resp = await login(client, "ada@example.com")
    assert resp.status_code == 204
    set_cookie = resp.headers["set-cookie"]
    assert set_cookie.startswith(f"{SESSION_COOKIE}=")
    assert "HttpOnly" in set_cookie
    assert "Max-Age=604800" in set_cookie
    assert "SameSite=lax" in set_cookie

    me = await client.get("/users/me")
    assert me.status_code == 200
    assert me.json()["email"] == "ada@example.com"


async def test_me_requires_login(client: httpx.AsyncClient) -> None:
    assert (await client.get("/users/me")).status_code == 401


# --- sessions: logout and expiry -------------------------------------------


async def test_logout_revokes_session(client: httpx.AsyncClient) -> None:
    await register(client, "ada@example.com")
    await login(client, "ada@example.com")
    stolen = client.cookies[SESSION_COOKIE]

    resp = await client.post("/auth/logout")
    assert resp.status_code == 204
    assert (await client.get("/users/me")).status_code == 401

    # Replaying the old cookie must not work: the token was deleted server-side.
    client.cookies.set(SESSION_COOKIE, stolen)
    assert (await client.get("/users/me")).status_code == 401
    with Session(engine) as s:
        assert s.scalars(select(AccessToken)).all() == []


async def test_expired_session_rejected(client: httpx.AsyncClient) -> None:
    await register(client, "ada@example.com")
    await login(client, "ada@example.com")
    assert (await client.get("/users/me")).status_code == 200

    with Session(engine) as s:
        s.execute(update(AccessToken).values(created_at=datetime(2000, 1, 1, tzinfo=UTC)))
        s.commit()
    assert (await client.get("/users/me")).status_code == 401


# --- email verification ------------------------------------------------------


async def test_email_verification_flow(
    client: httpx.AsyncClient, outbox: CapturingEmailSender
) -> None:
    user_id = await register(client, "ada@example.com")
    assert len(outbox.sent) == 1
    assert str(outbox.sent[0].user_id) == user_id
    token = token_from(outbox, "/verify")

    resp = await client.post("/auth/verify", json={"token": token})
    assert resp.status_code == 200
    assert resp.json()["is_verified"] is True


async def test_verify_bad_token(client: httpx.AsyncClient) -> None:
    resp = await client.post("/auth/verify", json={"token": "not-a-token"})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "VERIFY_USER_BAD_TOKEN"


async def test_resend_verification(client: httpx.AsyncClient, outbox: CapturingEmailSender) -> None:
    await register(client, "ada@example.com")
    resp = await client.post("/auth/request-verify-token", json={"email": "ada@example.com"})
    assert resp.status_code == 202
    assert len(outbox.sent) == 2


# --- password reset -----------------------------------------------------------


async def test_password_reset_flow(client: httpx.AsyncClient, outbox: CapturingEmailSender) -> None:
    await register(client, "ada@example.com")
    resp = await client.post("/auth/forgot-password", json={"email": "ada@example.com"})
    assert resp.status_code == 202
    token = token_from(outbox, "/reset-password")

    new_password = "a-brand-new-password"
    resp = await client.post(
        "/auth/reset-password", json={"token": token, "password": new_password}
    )
    assert resp.status_code == 200

    assert (await login(client, "ada@example.com")).status_code == 400
    assert (await login(client, "ada@example.com", new_password)).status_code == 204


async def test_forgot_password_unknown_email_does_not_leak(
    client: httpx.AsyncClient, outbox: CapturingEmailSender
) -> None:
    resp = await client.post("/auth/forgot-password", json={"email": "nobody@example.com"})
    assert resp.status_code == 202  # same response as for a real account
    assert outbox.sent == []


async def test_reset_bad_token(client: httpx.AsyncClient) -> None:
    resp = await client.post("/auth/reset-password", json={"token": "bad", "password": PASSWORD})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "RESET_PASSWORD_BAD_TOKEN"


# --- Google OAuth -------------------------------------------------------------


async def test_google_authorize_url(client: httpx.AsyncClient) -> None:
    resp = await client.get("/auth/google/authorize")
    assert resp.status_code == 200
    url = urlparse(resp.json()["authorization_url"])
    assert url.netloc == "accounts.google.com"
    query = parse_qs(url.query)
    assert query["client_id"] == ["test-google-client-id"]
    assert query["redirect_uri"] == ["http://localhost:8000/auth/google/callback"]
    assert "state" in query


def test_google_routes_absent_without_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.routes.auth as auth_routes

    monkeypatch.setattr(auth_routes, "google_oauth_client", lambda: None)
    probe = FastAPI()
    probe.include_router(auth_routes.build_auth_router())
    paths = probe.openapi()["paths"]
    assert "/auth/google/authorize" not in paths
    assert "/auth/login" in paths


# --- per-user isolation -------------------------------------------------------


async def test_users_only_see_themselves(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        await register(alice, "alice@example.com")
        bob_id = await register(bob, "bob@example.com")
        await login(alice, "alice@example.com")
        await login(bob, "bob@example.com")

        assert (await alice.get("/users/me")).json()["email"] == "alice@example.com"
        assert (await bob.get("/users/me")).json()["email"] == "bob@example.com"
        # Non-superusers cannot read or modify another user's record.
        assert (await alice.get(f"/users/{bob_id}")).status_code == 403
        assert (await alice.patch(f"/users/{bob_id}", json={"email": "x@x.com"})).status_code == 403


async def test_user_cannot_escalate_to_superuser(client: httpx.AsyncClient) -> None:
    await register(client, "ada@example.com")
    await login(client, "ada@example.com")
    resp = await client.patch("/users/me", json={"is_superuser": True, "is_verified": True})
    assert resp.status_code == 200
    assert resp.json()["is_superuser"] is False
    assert resp.json()["is_verified"] is False


# --- pages --------------------------------------------------------------------


async def test_auth_pages_render(client: httpx.AsyncClient) -> None:
    for path in ("/login", "/register", "/forgot-password", "/reset-password?token=x"):
        resp = await client.get(path)
        assert resp.status_code == 200, path
    login_page = (await client.get("/login")).text
    assert "Continue with Google" in login_page


async def test_login_page_redirects_when_logged_in(client: httpx.AsyncClient) -> None:
    await register(client, "ada@example.com")
    await login(client, "ada@example.com")
    resp = await client.get("/login")
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    home = await client.get("/")
    assert "ada@example.com" in home.text
    assert "Log out" in home.text
