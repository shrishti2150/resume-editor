"""FastAPI application factory."""

from fastapi import FastAPI

from app.config import get_settings
from app.routes import health, pages


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, debug=settings.debug)
    app.include_router(health.router)
    app.include_router(pages.router)
    return app


app = create_app()
