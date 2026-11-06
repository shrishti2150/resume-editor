import os
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

# Point the app at a throwaway DB before any app module is imported — never the dev DB.
_tmpdir = tempfile.mkdtemp(prefix="resume-editor-test-")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmpdir) / 'test.db'}"

import httpx  # noqa: E402
import pytest  # noqa: E402

from app.main import create_app  # noqa: E402


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
