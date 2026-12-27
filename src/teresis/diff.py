"""Word-level changes between consecutive memory versions."""

from __future__ import annotations

from collections.abc import Iterator
from difflib import SequenceMatcher
from html import escape


def _changes(old: str, new: str) -> Iterator[tuple[str, list[str]]]:
    before, after = old.split(), new.split()
    # With no popular-word filtering, a shared prefix covering the
    # shorter side is a longest match and wins every tie. The same holds
    # when only the last word differs on equal-length sides.
    size = min(len(before), len(after))
    if size and len(after) < 200:
        if len(before) == len(after) and before[-1] != after[-1]:
            size -= 1
        if size and before[:size] == after[:size]:
            yield "", after[:size]
            if len(before) > size:
                yield "del", before[size:]
            if len(after) > size:
                yield "ins", after[size:]
            return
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
