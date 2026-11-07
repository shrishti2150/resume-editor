"""RE-14: per-user data isolation.

Three layers, each tested here:
1. Schema: every table holding user data is ``UserOwned`` (indexed, cascading
   ``user_id`` FK), and a new table can't slip in without being classified.
2. Query guard: any ORM query on a user-owned table without a ``user_id`` filter
   raises before SQL runs.
3. Behaviour: one user can't read or change another user's data (404), and the DB
   rejects a version linked to another user's resume.
"""

import uuid

import pytest
from sqlalchemy import ForeignKey, Table, delete, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, aliased

from app.db import AsyncSessionLocal, Base, engine
from app.models import Resume, User, Version
from app.models.ownership import (
    SKIP_USER_SCOPE,
    UnscopedQueryError,
    find_unscoped_tables,
    owned_table_names,
)
from app.resume import repo
from app.resume.samples import sample_resume
from tests.conftest import admin_session

# Tables that intentionally aren't UserOwned, and why.
NOT_USER_OWNED = {
    "user": "the owner itself",
    # Managed by FastAPI Users and looked up by token / provider account id. Each row
    # still has a cascading user_id FK (checked below).
    "accesstoken": "auth session token",
    "oauth_account": "linked OAuth login",
}

# Every user-owned table must name the test proving cross-user access is blocked.
# Adding a UserOwned model without an entry here fails test_every_owned_table_has_coverage.
CROSS_USER_COVERAGE = {
    "resume": "test_repo_blocks_cross_user_resume_access",
    "version": "test_repo_blocks_cross_user_version_access",
    "resume_import": "test_repo_blocks_cross_user_import_access",
    "chat_message": "test_repo_blocks_cross_user_chat_access",
    "chat_edit": "test_repo_blocks_cross_user_chat_access",
    "vault_item": "test_repo_blocks_cross_user_vault_access",
    "linkedin_profile": "test_repo_blocks_cross_user_linkedin_access",
    "job_description": "test_repo_blocks_cross_user_job_access",
    "tailoring": "test_repo_blocks_cross_user_tailoring_access",
}


# --- 1. schema ---------------------------------------------------------------------


def _user_fk(table: Table) -> ForeignKey | None:
    column = table.columns.get("user_id")
    if column is None:
        return None
    return next((fk for fk in column.foreign_keys if fk.column.table.name == "user"), None)


def test_every_table_is_classified() -> None:
    owned = owned_table_names()
    for name in Base.metadata.tables:
        if name in NOT_USER_OWNED:
            continue
        assert name in owned, (
            f"table {name!r} is neither UserOwned nor listed in NOT_USER_OWNED. "
            "If it stores user data, inherit UserOwned."
        )


@pytest.mark.parametrize("name", sorted(set(Base.metadata.tables) - {"user"}))
def test_user_data_tables_have_cascading_indexed_user_fk(name: str) -> None:
    table = Base.metadata.tables[name]
    fk = _user_fk(table)
    assert fk is not None, f"{name}.user_id must reference user.id"
    assert fk.ondelete and fk.ondelete.upper() == "CASCADE", f"{name}: deleting a user must cascade"
    assert table.columns["user_id"].nullable is False
    if name in owned_table_names():
        assert table.columns["user_id"].index, f"{name}.user_id must be indexed"


def test_every_owned_table_has_coverage() -> None:
    assert set(CROSS_USER_COVERAGE) == owned_table_names()
    for test_name in CROSS_USER_COVERAGE.values():
        assert callable(globals().get(test_name)), f"missing coverage test {test_name}"


# --- 2. query guard -----------------------------------------------------------------

UID = uuid.uuid4()
OWNED = {"resume", "version"}


@pytest.mark.parametrize(
    ("statement", "missing"),
    [
        (select(Resume).where(Resume.user_id == UID), []),
        (select(Resume).where(Resume.user_id.in_([UID])), []),
        (select(Resume), ["resume"]),
        (select(Resume).where(Resume.id == UID), ["resume"]),
        # Comparing to another column isn't a filter.
        (select(Resume).where(Resume.user_id == Resume.id), ["resume"]),
        # A join needs each owned table filtered.
        (
            select(Resume)
            .join(Version, Version.resume_id == Resume.id)
            .where(Resume.user_id == UID),
            ["version"],
        ),
        (
            select(Resume)
            .join(Version, Version.resume_id == Resume.id)
            .where(Resume.user_id == UID, Version.user_id == UID),
            [],
        ),
        (update(Resume).where(Resume.id == UID).values(name="x"), ["resume"]),
        (delete(Version).where(Version.resume_id == UID), ["version"]),
        (delete(Version).where(Version.user_id == UID), []),
        # Users aren't user-owned data.
        (select(User), []),
    ],
    ids=[
        "scoped",
        "scoped-in",
        "bare",
        "by-id-only",
        "column-compare",
        "join-half-scoped",
        "join-scoped",
        "update",
        "delete",
        "delete-scoped",
        "user-table",
    ],
)
def test_guard_detects_missing_filters(statement: object, missing: list[str]) -> None:
    assert find_unscoped_tables(statement, OWNED) == missing


def test_guard_checks_aliases_and_subqueries() -> None:
    latest = aliased(Version)
    unscoped_sub = (
        select(latest.name).where(latest.resume_id == Resume.id).limit(1).scalar_subquery()
    )
    stmt = select(Resume.id, unscoped_sub).where(Resume.user_id == UID)
    assert find_unscoped_tables(stmt, OWNED) == ["version"]

    scoped_sub = (
        select(latest.name)
        .where(latest.resume_id == Resume.id, latest.user_id == UID)
        .limit(1)
        .scalar_subquery()
    )
    assert (
        find_unscoped_tables(select(Resume.id, scoped_sub).where(Resume.user_id == UID), OWNED)
        == []
    )


async def test_guard_blocks_unscoped_queries_at_runtime() -> None:
    async with AsyncSessionLocal() as session:
        with pytest.raises(UnscopedQueryError, match=r"\['resume'\]"):
            await session.execute(select(Resume))
        with pytest.raises(UnscopedQueryError):
            await session.execute(delete(Version))
        # Scoped queries run normally.
        result = await session.execute(select(Resume).where(Resume.user_id == UID))
        assert result.all() == []


def test_guard_can_be_bypassed_explicitly() -> None:
    with admin_session() as s:
        assert s.scalars(select(Resume)).all() == []
    with Session(engine) as s:
        stmt = select(Resume).execution_options(**{SKIP_USER_SCOPE: True})
        assert s.scalars(stmt).all() == []
        with pytest.raises(UnscopedQueryError):
            s.scalars(select(Resume)).all()


# --- 3. behaviour --------------------------------------------------------------------


async def _two_users(session: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    alice = User(email="alice@example.com", hashed_password="x", is_active=True)
    bob = User(email="bob@example.com", hashed_password="x", is_active=True)
    session.add_all([alice, bob])
    await session.commit()
    return alice.id, bob.id


async def test_repo_blocks_cross_user_resume_access() -> None:
    async with AsyncSessionLocal() as session:
        alice, bob = await _two_users(session)
        resume = await repo.create_resume(session, alice, "Alice's", content=sample_resume())

        assert await repo.get_resume(session, bob, resume.id) is None
        assert await repo.rename_resume(session, bob, resume.id, "pwned") is None
        assert await repo.duplicate_resume(session, bob, resume.id, "stolen") is None
        assert await repo.delete_resume(session, bob, resume.id) is False
        assert await repo.list_resumes(session, bob) == []

        mine = await repo.list_resumes(session, alice)
        assert [r.name for r in mine] == ["Alice's"]


async def test_repo_blocks_cross_user_version_access() -> None:
    async with AsyncSessionLocal() as session:
        alice, bob = await _two_users(session)
        await repo.create_resume(session, alice, "Alice's")
        bobs = await repo.create_resume(session, bob, "Bob's")
        # Bob's listing only reports versions he owns.
        [summary] = await repo.list_resumes(session, bob)
        assert summary.id == bobs.id
        assert summary.latest_version_name == "Original"
        found = await session.execute(select(Version.resume_id).where(Version.user_id == bob))
        assert found.scalars().all() == [bobs.id]


def test_db_rejects_version_linked_to_another_users_resume() -> None:
    with admin_session() as s:
        alice = User(email="alice@example.com", hashed_password="x", is_active=True)
        bob = User(email="bob@example.com", hashed_password="x", is_active=True)
        s.add_all([alice, bob])
        s.flush()
        resume = Resume(user_id=alice.id, name="Alice's", content=sample_resume(), settings={})
        s.add(resume)
        s.commit()

        with pytest.raises(IntegrityError):
            s.execute(
                insert(Version).values(
                    id=uuid.uuid4(),
                    user_id=bob.id,  # Bob...
                    resume_id=resume.id,  # ...attaching a version to Alice's resume
                    name="sneaky",
                    note="",
                    content=sample_resume(),
                    settings={},
                    created_at=resume.created_at,
                )
            )
        s.rollback()


def test_deleting_a_user_deletes_their_data() -> None:
    with admin_session() as s:
        user = User(email="gone@example.com", hashed_password="x", is_active=True)
        s.add(user)
        s.flush()
        s.add(Resume(user_id=user.id, name="r", content=sample_resume(), settings={}))
        s.commit()
        s.execute(delete(User).where(User.id == user.id))  # type: ignore[arg-type]
        s.commit()
        assert s.scalars(select(Resume)).all() == []


async def test_repo_blocks_cross_user_import_access() -> None:
    from app.importers import repo as imports

    async with AsyncSessionLocal() as session:
        alice, bob = await _two_users(session)
        item = await imports.create_import(session, alice, "cv", sample_resume(), None)
        assert await imports.get_import(session, bob, item.id) is None
        assert await imports.save_import(session, bob, item.id, "stolen", set()) is None
        assert await imports.discard_import(session, bob, item.id) is False
        assert await imports.get_import(session, alice, item.id) is not None


async def test_repo_blocks_cross_user_chat_access() -> None:
    from app.chat import repo as chats
    from app.resume.patch import EditPatch

    async with AsyncSessionLocal() as session:
        alice, bob = await _two_users(session)
        resume = await repo.create_resume(session, alice, "Alice's", content=sample_resume())
        msg = await chats.add_message(session, alice, resume.id, "user", "private")
        [edit] = await chats.add_edits(
            session,
            alice,
            resume,
            msg.id,
            [EditPatch(op="delete", target_id=resume.content.sections[0].id, reason="r")],
        )
        assert await chats.list_messages(session, bob, resume.id) == []
        assert await chats.edits_by_message(session, bob, resume.id) == {}
        assert await chats.get_edit(session, bob, resume.id, edit.id) is None
        assert await chats.apply_edit(session, bob, resume.id, edit.id) is None
        assert await chats.reject_edit(session, bob, resume.id, edit.id) is None
        assert await chats.undo_edit(session, bob, resume.id, edit.id) is None
        assert len(await chats.list_messages(session, alice, resume.id)) == 1


def test_db_rejects_chat_rows_for_another_users_resume() -> None:
    from app.models.chat import ChatMessage

    with admin_session() as s:
        alice = User(email="alice@example.com", hashed_password="x", is_active=True)
        bob = User(email="bob@example.com", hashed_password="x", is_active=True)
        s.add_all([alice, bob])
        s.flush()
        resume = Resume(user_id=alice.id, name="r", content=sample_resume(), settings={})
        s.add(resume)
        s.commit()
        s.add(ChatMessage(user_id=bob.id, resume_id=resume.id, role="user", content="x"))
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()


async def test_repo_blocks_cross_user_vault_access() -> None:
    from app.schemas.vault import VaultItemIn
    from app.vault import repo as vault

    async with AsyncSessionLocal() as session:
        alice, bob = await _two_users(session)
        item = await vault.create_item(
            session, alice, VaultItemIn(kind="achievement", title="Secret win", tags="private")
        )
        assert await vault.all_items(session, bob) == []
        assert await vault.search(session, bob, q="secret") == []
        assert await vault.get_item(session, bob, item.id) is None
        data = VaultItemIn(kind="other", title="pwned")
        assert await vault.update_item(session, bob, item.id, data) is None
        assert await vault.delete_item(session, bob, item.id) is False
        [mine] = await vault.all_items(session, alice)
        assert mine.title == "Secret win"


async def test_repo_blocks_cross_user_linkedin_access() -> None:
    from app.linkedin import repo as linkedin
    from tests.test_linkedin import profile_data

    async with AsyncSessionLocal() as session:
        alice, bob = await _two_users(session)
        await linkedin.save_pending(session, alice, profile_data(), "text", "")
        await linkedin.confirm_pending(session, alice)
        assert await linkedin.get_profile(session, bob) is None
        assert await linkedin.confirm_pending(session, bob) is None
        assert await linkedin.discard_pending(session, bob) is False
        assert await linkedin.delete_profile(session, bob) is False
        assert linkedin.confirmed(await linkedin.get_profile(session, alice)) is not None


async def test_repo_blocks_cross_user_job_access() -> None:
    from app.jobs import repo as jobs
    from tests.test_jobs import analysis

    async with AsyncSessionLocal() as session:
        alice, bob = await _two_users(session)
        job = await jobs.create_job(session, alice, text="JD text", analysis=analysis())
        assert await jobs.list_jobs(session, bob) == []
        assert await jobs.get_job(session, bob, job.id) is None
        assert await jobs.delete_job(session, bob, job.id) is False
        assert [j.id for j in await jobs.list_jobs(session, alice)] == [job.id]


async def test_repo_blocks_cross_user_tailoring_access() -> None:
    from app.models.tailoring import Tailoring
    from app.tailor import service

    async with AsyncSessionLocal() as session:
        alice, bob = await _two_users(session)
        resume = await repo.create_resume(session, alice, "Alice's", content=sample_resume())
        t = Tailoring(user_id=alice, resume_id=resume.id, job_title="x")
        session.add(t)
        await session.commit()
        assert await service.get_tailoring(session, bob, resume.id, t.id) is None
        assert await service.tailoring_edits(session, bob, t.id) == []
        assert await service.accept_all(session, bob, resume.id, t.id) == (0, 0)
        assert await service.get_tailoring(session, alice, resume.id, t.id) is not None
