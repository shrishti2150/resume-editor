"""Render the schema's inline markup (``**bold**``, ``*italic*``, ``[label](url)``) safely.

Everything is HTML-escaped first; only the three constructs above become tags, so
user text can never inject markup. Shared by the preview and (later) PDF export.
"""

import re

from markupsafe import Markup, escape

# Operate on already-escaped text: none of * [ ] ( ) are touched by escaping.
_LINK = re.compile(r"\[([^\[\]]+)\]\((https?://[^\s()]+)\)")
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_ITALIC = re.compile(r"(?<!\*)\*(?=\S)(.+?)(?<=\S)\*(?!\*)")
_MARKUP = re.compile(r"\*\*|\*|\[([^\[\]]+)\]\((https?://[^\s()]+)\)")


def render_inline(text: str) -> Markup:
    html = str(escape(text))
    html = _LINK.sub(r'<a href="\2" rel="noopener noreferrer">\1</a>', html)
    html = _BOLD.sub(r"<strong>\1</strong>", html)
    html = _ITALIC.sub(r"<em>\1</em>", html)
    return Markup(html)  # noqa: S704 - built from escaped input above


def to_plain(text: str) -> str:
    """Strip markup, keeping link labels (for DOCX/plain-text uses)."""
    return _MARKUP.sub(lambda m: m.group(1) or "", text)
