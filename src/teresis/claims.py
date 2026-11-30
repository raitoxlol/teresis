"""Rule-based single-valued claim recognition."""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import text as T

CUE = re.compile(
    r"^\s*(?:no|nope|actually|correction|update)\b[\s,:!-]*|\b(?:now|anymore|any more|instead|these days|moved to|changed to|switched to)\b",
    re.I,
)

SLOTS = [
    ("port", re.compile(r"\bport\s+(\d+)", re.I)),
    ("editor", re.compile(r"\beditor\s+is\s+(?:now\s+)?([\w.+-]+)", re.I)),
    ("city", re.compile(r"\blive\s+in\s+([A-Z][\w-]+)", re.I)),
    ("city", re.compile(r"\bmoved\s+to\s+([A-Z][\w-]+)", re.I)),
    ("python", re.compile(r"\bpython\s+(\d+\.\d+(?:\.\d+)?)", re.I)),
    ("deploy_day", re.compile(r"\bdeploy\s+on\s+(\w+days?)\b", re.I)),
    ("database", re.compile(r"\buses\s+(postgres(?:ql)?|sqlite|mysql|mariadb|mongodb|redis|duckdb)\b", re.I)),
    ("interval", re.compile(r"\bevery\s+(\d+)\s+(?:days?|weeks?|months?|hours?)", re.I)),
    ("floor", re.compile(r"\bfloor\s+(\d+)", re.I)),
    ("time", re.compile(r"\b(?:at|is at)\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)|noon|midnight)\b", re.I)),
    ("host", re.compile(r"\bon\s+(github|gitlab|bitbucket|codeberg)\b", re.I)),
]

_POLARITY_SPAN = re.compile(r"\b(?:never|always|not|no|stop|avoid|without)\b|\b[\w']+n't\b|\bdon't\b", re.I)


@dataclass(frozen=True)
class Claim:
    attribute: str
    value: str
    frame: frozenset[str]
    polarity: frozenset[str]


def _blank_spans(text: str, spans: list[tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in spans:
        for i in range(max(0, start), min(len(chars), end)):
            chars[i] = " "
    return "".join(chars)


def _slot_match(text: str):
    for attribute, pattern in SLOTS:
        match = pattern.search(text)
        if match and (attribute != "city" or match.group(1)[0].isupper()):
            return attribute, match
    return None, None


def _claim_from_match(text: str, attribute: str, match) -> Claim:
    from . import review

    spans = [match.span(0)]
    spans.extend(m.span() for m in _POLARITY_SPAN.finditer(text))
    spans.extend(m.span() for m in CUE.finditer(text) if m.end() > m.start())
    frame = frozenset(T.term_set(_blank_spans(text, spans)))
    return Claim(attribute, match.group(1).casefold(), frame, review.polarity(text))


def parse(text: str) -> Claim | None:
    attribute, match = _slot_match(text)
    if match is None:
        return None
    return _claim_from_match(text, attribute, match)


def _matches_for_attribute(text: str, attribute: str):
    for slot_attribute, pattern in SLOTS:
        if slot_attribute != attribute:
            continue
        for match in pattern.finditer(text):
            if attribute != "city" or match.group(1)[0].isupper():
                yield match


def _frames_compatible(old: Claim, new: Claim, new_text: str) -> bool:
    compatible = (
        old.frame <= new.frame
        or new.frame <= old.frame
        or T.jaccard(set(old.frame), set(new.frame)) >= 0.5
    )
    if CUE.search(new_text):
        compatible = compatible or bool(old.frame & new.frame) or not new.frame
    return compatible


def relation(old_text: str, new_text: str) -> str | None:
    from . import review

    old_polarity = review.polarity(old_text)
    new_polarity = review.polarity(new_text)
    if old_polarity != new_polarity and T.jaccard(T.term_set(old_text), T.term_set(new_text)) >= 0.75:
        return "correct"

    old = parse(old_text)
    new = parse(new_text)
    if (old is not None and new is not None and old.attribute == new.attribute
            and old.value != new.value and _frames_compatible(old, new, new_text)):
        return "correct"

    if new is not None and CUE.search(new_text):
        for old_match in _matches_for_attribute(old_text, new.attribute):
            old_slot = _claim_from_match(old_text, new.attribute, old_match)
            if old_slot.value != new.value and _frames_compatible(old_slot, new, new_text):
                return "correct"
    return None
