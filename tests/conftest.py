import os
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

# Configure the app for tests before any app module is imported — never the dev DB.
_tmpdir = tempfile.mkdtemp(prefix="resume-editor-test-")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmpdir) / 'test.db'}"
os.environ["SECRET_KEY"] = "test-secret-key-not-for-production-use"
os.environ["COOKIE_SECURE"] = "false"  # the test client talks plain http
os.environ["GOOGLE_CLIENT_ID"] = "test-google-client-id"
os.environ["GOOGLE_CLIENT_SECRET"] = "test-google-client-secret"
# Real AI credentials in the shell must never reach tests (they'd make live calls).
for _var in (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_PROFILE",
):
    os.environ.pop(_var, None)

from app.config import Settings  # noqa: E402

# Tests must not depend on a developer's local .env (API keys, gateway URLs, limits).
Settings.model_config["env_file"] = None

import httpx  # noqa: E402
import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.auth.email import EmailMessage, get_email_sender  # noqa: E402
from app.db import Base, engine  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models.ownership import unscoped_session_info  # noqa: E402


class CapturingEmailSender:
    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []

    async def send(self, message: EmailMessage) -> None:
        self.sent.append(message)


@pytest.fixture(scope="session", autouse=True)
def _migrated_db() -> None:
    # Build the schema through Alembic so the migrations themselves are exercised.
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture(autouse=True)
def _clean_tables() -> Iterator[None]:
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture
def outbox() -> CapturingEmailSender:
    return CapturingEmailSender()


@pytest.fixture
def app(outbox: CapturingEmailSender) -> FastAPI:
    application = create_app()
    application.dependency_overrides[get_email_sender] = lambda: outbox
    return application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def admin_session() -> Session:
    """Sync session that bypasses the user-scope guard, for test assertions only."""
    return Session(engine, info=unscoped_session_info())
