"""Keep PII and secrets out of logs (RE-38), as a safety net behind "log IDs only".

App code already logs IDs only. This catches what slips through, including from
libraries: email addresses, and ``token=`` query values (verification / password-reset
links appear in uvicorn's access log as ``GET /verify?token=...``).

Installed as a log-record factory, so it covers every logger and handler, including
ones configured before the app was imported.
"""

import logging
import re
from collections.abc import Callable
from typing import Any

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_TOKEN = re.compile(r"((?:^|[?&\s\"'])(?:token|code|state|password)=)[^&\s\"']+", re.IGNORECASE)
_installed = False


def redact(text: str) -> str:
    text = _EMAIL.sub("[email]", text)
    return _TOKEN.sub(r"\1[redacted]", text)


def install_log_redaction() -> None:
    """Idempotent. Rewrites a record's message only if it actually contains PII."""
    global _installed
    if _installed:
        return
    previous: Callable[..., logging.LogRecord] = logging.getLogRecordFactory()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:  # Any: LogRecord's signature
        record = previous(*args, **kwargs)
        try:
            message = record.getMessage()
        except Exception:  # a malformed log call: leave it for logging to report
            return record
        if redact(message) == message:
            return record
        # Redact in place, keeping the args' shape: some formatters (uvicorn's access
        # log) unpack record.args themselves.
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(redact(a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {
                k: redact(v) if isinstance(v, str) else v for k, v in record.args.items()
            }
        try:
            message = record.getMessage()
        except Exception:
            return record
        if redact(message) != message:  # PII inside a non-string arg: flatten
            record.msg, record.args = redact(message), None
        return record

    logging.setLogRecordFactory(factory)
    _installed = True
