"""Turn an uploaded resume file into plain text. Blocking: call from a threadpool."""

from typing import Literal

from app.importers.docx import extract_docx_text
from app.importers.pdf import extract_pdf_text

FileKind = Literal["pdf", "docx"]


class ImportFileError(ValueError):
    """The upload can't be imported; the message is safe to show the user."""


def detect_kind(data: bytes) -> FileKind:
    """Identify the file by its content (never trust the filename or browser type)."""
    if data.startswith(b"%PDF-"):
        return "pdf"
    # DOCX is a ZIP container holding word/document.xml.
    if data.startswith(b"PK\x03\x04") and b"word/" in data[:4096] + data[-65536:]:
        return "docx"
    raise ImportFileError("Upload a PDF or Word (.docx) file.")


def extract_text(data: bytes) -> str:
    kind = detect_kind(data)
    try:
        text = extract_pdf_text(data) if kind == "pdf" else extract_docx_text(data)
    except Exception as exc:  # parser libraries raise many unrelated types
        raise ImportFileError(
            "We couldn't read that file. Is it damaged or password-protected?"
        ) from exc
    text = "\n".join(line.rstrip() for line in text.splitlines()).strip()
    if not text:
        raise ImportFileError(
            "We couldn't find any text in that file. If it's a scanned image, "
            "try exporting it as a text PDF or Word document."
        )
    return text


__all__ = ["FileKind", "ImportFileError", "detect_kind", "extract_text"]
