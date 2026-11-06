"""Per-user data ownership: the ``UserOwned`` mixin and a query guard that enforces it.

CLAUDE.md: *every DB query filters by user_id, no exceptions.* This module turns that
rule into something the app checks at runtime, not just a convention:

* Models holding user data inherit ``UserOwned`` (adds an indexed ``user_id`` FK).
* ``install_user_scope_guard()`` hooks every ORM SELECT / UPDATE / DELETE. If it
  touches a ``UserOwned`` table (directly, via a join, alias or subquery) without a
  ``<table>.user_id == ...`` / ``IN (...)`` filter on that table, it raises
  ``UnscopedQueryError`` before any SQL runs.
* Relationship and column (lazy/refresh) loads are allowed: they start from a row
  that was itself loaded through a scoped query.
* Trusted maintenance code (tests, scripts, migrations) can opt out with a session
  created via ``unscoped_session_info()``; request handlers never should.
"""

import uuid
from typing import Any

from fastapi_users_db_sqlalchemy.generics import GUID
from sqlalchemy import ForeignKey, event
from sqlalchemy.orm import Mapped, ORMExecuteState, Session, declared_attr, mapped_column
from sqlalchemy.sql import operators, visitors
from sqlalchemy.sql import util as sql_util
from sqlalchemy.sql.elements import BinaryExpression, BindParameter
from sqlalchemy.sql.selectable import Alias, FromClause, TableClause

SKIP_USER_SCOPE = "skip_user_scope"


class UnscopedQueryError(RuntimeError):
    """A query on user-owned data was missing its user_id filter."""


class UserOwned:
    """Mixin for tables whose rows belong to exactly one user."""

    __user_owned__ = True

    @declared_attr
    def user_id(cls) -> Mapped[uuid.UUID]:
        return mapped_column(GUID, ForeignKey("user.id", ondelete="CASCADE"), index=True)


def owned_table_names() -> set[str]:
    from app.db import Base

    return {
        str(mapper.class_.__tablename__)
        for mapper in Base.registry.mappers
        if getattr(mapper.class_, "__user_owned__", False)
    }


def unscoped_session_info() -> dict[str, Any]:
    """``Session(..., info=unscoped_session_info())`` for trusted maintenance code only."""
    return {SKIP_USER_SCOPE: True}


def _base_name(table: FromClause) -> str | None:
    if isinstance(table, Alias):
        return _base_name(table.element)
    if isinstance(table, TableClause):
        return table.name
    return None


def _is_value(expr: Any) -> bool:
    """True if ``expr`` is a bound value (``== uid`` / ``IN (...)``), not another column.

    Comparing to another column (``user_id == other.user_id``) is not a filter.
    """
    return isinstance(expr, BindParameter)


def find_unscoped_tables(statement: Any, owned: set[str]) -> list[str]:
    """Names of user-owned tables in ``statement`` lacking a user_id filter."""
    tables = sql_util.find_tables(statement, include_aliases=True, include_crud=True)
    aliased_bases = {id(t.element) for t in tables if isinstance(t, Alias)}
    referenced = [
        t
        for t in tables
        if _base_name(t) in owned
        # An alias's underlying table is reported too; only the alias is queried.
        and not (isinstance(t, TableClause) and id(t) in aliased_bases)
    ]
    if not referenced:
        return []

    filtered: list[FromClause] = []

    def visit_binary(binary: BinaryExpression[Any]) -> None:
        left, right = binary.left, binary.right
        if (
            getattr(left, "name", None) == "user_id"
            and binary.operator in (operators.eq, operators.in_op)
            and _is_value(right)
        ):
            filtered.append(left.table)

    visitors.traverse(statement, {}, {"binary": visit_binary})
    missing = [t for t in referenced if t not in filtered]
    return sorted({_base_name(t) or "?" for t in missing})


def _guard(state: ORMExecuteState) -> None:
    if state.session.info.get(SKIP_USER_SCOPE) or state.execution_options.get(SKIP_USER_SCOPE):
        return
    if state.is_relationship_load or state.is_column_load:
        return
    if not (state.is_select or state.is_update or state.is_delete):
        return
    missing = find_unscoped_tables(state.statement, owned_table_names())
    if missing:
        raise UnscopedQueryError(f"query on user-owned table(s) {missing} has no user_id filter")


_installed = False


def install_user_scope_guard() -> None:
    """Register the guard on every Session (sync and the sessions behind AsyncSession)."""
    global _installed
    if not _installed:
        event.listen(Session, "do_orm_execute", _guard)
        _installed = True
