"""Seed the dev database.

Test users and a sample resume are added once those models exist (RE-13, RE-16).
"""

from sqlalchemy import text

from app.db import SessionLocal


def main() -> None:
    with SessionLocal() as session:
        session.execute(text("SELECT 1"))
    print("Seed complete (no models to seed yet).")


if __name__ == "__main__":
    main()
