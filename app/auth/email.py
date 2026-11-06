"""Outbound email. Only a console backend exists for now; real delivery is a later story."""

import uuid
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class EmailMessage:
    user_id: uuid.UUID
    to: str
    subject: str
    body: str


class EmailSender(Protocol):
    async def send(self, message: EmailMessage) -> None: ...


class ConsoleEmailSender:
    """Dev-only: prints the message to stdout so links can be clicked locally.

    Prints the user ID rather than the address, to keep PII out of output.
    """

    async def send(self, message: EmailMessage) -> None:
        print(
            f"\n--- email to user {message.user_id} ---\n"
            f"Subject: {message.subject}\n\n{message.body}\n--- end email ---\n",
            flush=True,
        )


_console_sender = ConsoleEmailSender()


def get_email_sender() -> EmailSender:
    """FastAPI dependency; override in tests to capture messages."""
    return _console_sender
