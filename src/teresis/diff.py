"""Word-level changes between consecutive memory versions."""

from __future__ import annotations

from collections.abc import Iterator
from difflib import SequenceMatcher
from html import escape


def _changes(old: str, new: str) -> Iterator[tuple[str, list[str]]]:
    before, after = old.split(), new.split()
    for tag, i, end_i, j, end_j in SequenceMatcher(None, before, after).get_opcodes():
        if tag in ("delete", "replace"):
            yield "del", before[i:end_i]
        if tag in ("insert", "replace"):
            yield "ins", after[j:end_j]
        if tag == "equal":
            yield "", after[j:end_j]


def word_diff(old: str, new: str) -> str:
    """Return only changed words, marked with - and +."""
    return " ".join(
        ("-" if tag == "del" else "+") + word
        for tag, words in _changes(old, new) if tag
        for word in words
    )


def word_diff_html(old: str, new: str) -> str:
    """Return escaped words with insertion and deletion markup."""
    parts = []
    for tag, words in _changes(old, new):
        text = escape(" ".join(words))
        parts.append(f"<{tag}>{text}</{tag}>" if tag else text)
    return " ".join(parts)
