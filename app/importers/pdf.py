"""PDF text extraction (pdfplumber keeps reading order better on multi-column layouts)."""

import io

import pdfplumber

MAX_PAGES = 10


def extract_pdf_text(data: bytes) -> str:
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        if len(pdf.pages) > MAX_PAGES:
            raise ValueError(f"PDF has more than {MAX_PAGES} pages")
        pages = [page.extract_text(layout=False) or "" for page in pdf.pages]
    return "\n\n".join(pages)
