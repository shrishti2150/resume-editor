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
