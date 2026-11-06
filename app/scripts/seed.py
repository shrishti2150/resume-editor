"""Seed the dev database with a demo user and a sample resume. Safe to re-run.

uv run python -m app.scripts.seed
"""

import asyncio

from fastapi_users.password import PasswordHelper
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.models.user import User
from app.resume import repo
from app.resume.samples import sample_resume

DEMO_EMAIL = "demo@example.com"
DEMO_PASSWORD = "demo-password-123"  # dev only


async def seed() -> None:
    async with AsyncSessionLocal() as session:
        existing = await session.scalar(select(User).where(User.email == DEMO_EMAIL))  # type: ignore[arg-type]
        if existing is not None:
            print(f"Demo user already exists ({DEMO_EMAIL}); nothing to do.")
            return
        user = User(
            email=DEMO_EMAIL,
            hashed_password=PasswordHelper().hash(DEMO_PASSWORD),
            is_active=True,
            is_verified=True,
        )
        session.add(user)
        await session.commit()
        await repo.create_resume(session, user.id, "Sample resume", content=sample_resume())
    print(f"Seeded demo user {DEMO_EMAIL} / {DEMO_PASSWORD} with a sample resume.")


def main() -> None:
    asyncio.run(seed())


if __name__ == "__main__":
    main()
