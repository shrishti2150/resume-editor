"""Custom column types."""

from typing import Any

from sqlalchemy import JSON
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator

from app.schemas.resume import ResumeDocument, ResumeSettings, dump_resume, load_resume


class ResumeDocumentJSON(TypeDecorator[ResumeDocument]):
    """JSON column holding a ``ResumeDocument``, validated on every write and read."""

    impl = JSON
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> dict[str, Any] | None:
        if value is None:
            return None
        doc = value if isinstance(value, ResumeDocument) else load_resume(value)
        return dump_resume(doc)

    def process_result_value(self, value: Any, dialect: Dialect) -> ResumeDocument | None:
        return None if value is None else load_resume(value)


class ResumeSettingsJSON(TypeDecorator[ResumeSettings]):
    """JSON column holding ``ResumeSettings``, validated on every write and read."""

    impl = JSON
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> dict[str, Any] | None:
        if value is None:
            return None
        settings = value if isinstance(value, ResumeSettings) else ResumeSettings(**value)
        return settings.model_dump(mode="json")

    def process_result_value(self, value: Any, dialect: Dialect) -> ResumeSettings | None:
        return None if value is None else ResumeSettings.model_validate(value)
