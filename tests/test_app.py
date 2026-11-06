import httpx
from sqlalchemy import text

from app.config import get_settings
from app.db import engine


async def test_healthz(client: httpx.AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


async def test_index_renders(client: httpx.AsyncClient) -> None:
    resp = await client.get("/")
    assert resp.status_code == 200
    assert "Resume Editor" in resp.text


def test_tests_do_not_use_dev_db() -> None:
    assert "data/app.db" not in get_settings().database_url


def test_sqlite_pragmas_enabled() -> None:
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert conn.execute(text("PRAGMA busy_timeout")).scalar() == 5000


def test_tests_ignore_local_env_file() -> None:
    # A developer's .env (real API keys, gateway URL, limits) must never leak into tests.
    settings = get_settings()
    assert settings.anthropic_auth_token is None
    assert settings.anthropic_base_url is None
    assert settings.ai_server_fallback is True
    assert settings.ai_import_max_tokens == 16000
