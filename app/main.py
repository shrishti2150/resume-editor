"""FastAPI application factory."""

from fastapi import FastAPI

from app.config import get_settings
from app.log_privacy import install_log_redaction
from app.routes import (
    account,
    chat,
    editor,
    export,
    health,
    imports,
    jobs,
    linkedin,
    pages,
    resumes,
    tailor,
    vault,
    versions,
)
from app.routes.auth import build_auth_router


def create_app() -> FastAPI:
    install_log_redaction()
    settings = get_settings()
    app = FastAPI(title=settings.app_name, debug=settings.debug)
    app.include_router(health.router)
    app.include_router(build_auth_router())
    app.include_router(resumes.router)
    app.include_router(editor.router)
    app.include_router(export.router)
    app.include_router(chat.router)
    app.include_router(versions.router)
    app.include_router(vault.router)
    app.include_router(linkedin.router)
    app.include_router(jobs.router)
    app.include_router(tailor.router)
    app.include_router(imports.router)
    app.include_router(account.router)
    app.include_router(pages.router)
    return app


app = create_app()
