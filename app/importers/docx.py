"""DOCX text extraction: paragraphs and tables, in document order."""

import io

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph


def extract_docx_text(data: bytes) -> str:
    document = Document(io.BytesIO(data))
    lines: list[str] = []
    for block in document.iter_inner_content():
        if isinstance(block, Paragraph):
            text = block.text.strip()
            if text:
                bullet = block.style is not None and "List" in (block.style.name or "")
                lines.append(f"- {text}" if bullet else text)
        elif isinstance(block, Table):
            for row in block.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    lines.append(" | ".join(dict.fromkeys(cells)))  # merged cells repeat
    return "\n".join(lines)
