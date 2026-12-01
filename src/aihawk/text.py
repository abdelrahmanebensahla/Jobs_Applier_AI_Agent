"""Text written for the person, in their own style: no em dash or en dash, whatever the model wrote."""

from __future__ import annotations

import re
from typing import Any

# A dash between two numbers is a range: 2019–2023, 10—20 people.
_RANGE = re.compile(r"(?<=\d)\s*[–—]\s*(?=\d)")
# A dash that ends a sentence or a line adds nothing: "Python —." or "Python —".
_TRAILING = re.compile(r"\s*[–—]+\s*(?=[.!?;:,)]|$)", re.MULTILINE)
# A dash at the start of a line is a list mark.
_LEADING = re.compile(r"^(\s*)[–—]\s*", re.MULTILINE)
# Any other is a pause in a sentence, which a comma says.
_PAUSE = re.compile(r"\s*[–—]+\s*")
_COMMA_RUN = re.compile(r",\s*,")


def plain_dashes(text: str) -> str:
    """The text with every em dash (—) and en dash (–) replaced: a range gets a hyphen, a list mark a hyphen, a dash before a
    period or at the end goes, and any other becomes a comma."""
    if "–" not in text and "—" not in text:
        return text
    text = _RANGE.sub("-", text)
    text = _LEADING.sub(r"\1- ", text)
    text = _TRAILING.sub("", text)
    text = _PAUSE.sub(", ", text)
    return _COMMA_RUN.sub(",", text)


def plain_everywhere(value: Any) -> Any:
    """`plain_dashes` on every string inside lists and mappings, the rest as it was."""
    if isinstance(value, str):
        return plain_dashes(value)
    if isinstance(value, list):
        return [plain_everywhere(item) for item in value]
    if isinstance(value, dict):
        return {key: plain_everywhere(item) for key, item in value.items()}
    return value
