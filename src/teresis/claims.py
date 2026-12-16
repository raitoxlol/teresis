"""Rule-based single-valued claim recognition."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from . import text as T

CUE = re.compile(
    r"^\s*(?:no|nope|actually|correction|update)\b[\s,:!-]*|\b(?:now|anymore|any more|instead|these days|moved to|changed to|switched to|migrated to)\b",
    re.I,
)


# An explicit correction: a correction word plus the thing it rejects ("..., not Vim").
_CORRECTION_MARK = re.compile(
    r"\b(?:actually|correction|corrected|update[ds]?|now|no longer|instead|switched|changed|moved|migrated)\b",
    re.I)
_REJECTS = re.compile(r"\b(?:not|instead of|rather than|no longer(?: uses?| on| in)?)\s+((?:[\w.+#-]+\s?){1,2})",
                      re.I)

# "We moved the deploy from Fly to Hetzner": a move verb, then the old value after "from".
_MOVED_FROM = re.compile(
    r"\b(?:moved|migrated|switched|changed|swapped|replaced|went)\b[^.;]{0,60}?\bfrom\s+((?:[\w.:+#-]+\s?){1,2}?)\s*"
    r"(?:to|for|with)\b", re.I)

_CITY_WORD = r"[A-ZÀ-ÖØ-Þ][\w-]*"
_CITY_VALUE = rf"{_CITY_WORD}(?:\s+{_CITY_WORD})*"

SLOTS = [
    ("port", re.compile(r"\bport\s+(\d+)", re.I)),
    ("editor", re.compile(r"\beditor\s+is\s+(?:now\s+)?([\w.+-]+)", re.I)),
    ("city", re.compile(rf"(?i:\bliv(?:e|es|ing)\s+in\s+)({_CITY_VALUE})")),
    ("city", re.compile(rf"(?i:\bmoved\s+to\s+)({_CITY_VALUE})")),
    ("python", re.compile(r"\bpython\s+(\d+\.\d+(?:\.\d+)?)", re.I)),
    ("deploy_day", re.compile(r"\bdeploy\s+on\s+(\w+days?)\b", re.I)),
    ("database", re.compile(r"\buses\s+(postgres(?:ql)?|sqlite|mysql|mariadb|mongodb|redis|duckdb)\b", re.I)),
    ("interval", re.compile(r"\bevery\s+(\d+)\s+(?:days?|weeks?|months?|hours?)", re.I)),
    ("floor", re.compile(r"\bfloor\s+(\d+)", re.I)),
    ("time", re.compile(r"\b(?:at|is at)\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)|noon|midnight)\b", re.I)),
    ("host", re.compile(r"\bon\s+(github|gitlab|bitbucket|codeberg)\b", re.I)),
]

_POLARITY_SPAN = re.compile(
    r"\b(?:no\s+longer|anymore|any\s+more|never|always|not|no|stop|avoid|without)\b"
    r"|\b[\w']+n't\b|\bdon't\b",
    re.I,
)
_NEGATIVE_WORDS = frozenset({"never", "not", "no", "stop", "avoid", "without"})
_ADDITIVE_SLOTS = frozenset({"database", "host"})
_TRAILING_VALUE_PUNCT = re.compile(r"[.,;:!?]+$")


@dataclass(frozen=True)
class Claim:
    attribute: str
    value: str
    frame: frozenset[str]
    polarity: frozenset[str]
    subject: frozenset[str]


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
    blanked = _blank_spans(text, spans)
    frame = frozenset(T.term_set(blanked))
    value = _TRAILING_VALUE_PUNCT.sub("", match.group(1)).casefold()
    before = T.term_seq(blanked[: match.start()])
    verb = before[-1] if before else None
    subject = frame - {verb} if verb in frame else frame
    return Claim(attribute, value, frame, review.polarity(text), subject)


@lru_cache(maxsize=1024)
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


def parse_single_slot(text: str) -> Claim | None:
    new = parse(text)
    # A statement carrying several values for the slot ("A on port 80, B on port 443") is not a
    # single-slot correction: one slot branch would compare only the first value. Repeating the
    # same value ("moved to Lisbon, I live in Lisbon") stays a correction.
    new_single_slot = new is not None and len(
        {_TRAILING_VALUE_PUNCT.sub("", m.group(1)).casefold()
         for m in _matches_for_attribute(text, new.attribute)}) <= 1
    return new if new_single_slot else None


def _frames_compatible(old: Claim, new: Claim, new_text: str, *, allow_cue_relaxation: bool = True) -> bool:
    if (old.subject - new.subject) and (new.subject - old.subject):
        return False  # each names something the other does not: different subjects, not a correction
    compatible = (
        old.frame <= new.frame
        or new.frame <= old.frame
        or T.jaccard(set(old.frame), set(new.frame)) >= 0.5
    )
    if allow_cue_relaxation and CUE.search(new_text):
        compatible = compatible or bool(old.frame & new.frame) or not new.frame
    return compatible


def _without_cues(text: str) -> str:
    return _blank_spans(text, [m.span() for m in CUE.finditer(text) if m.end() > m.start()])


@lru_cache(maxsize=1024)
def _negative(text: str) -> bool:
    from . import review

    plain = _without_cues(text)
    return bool(review.polarity(plain) & _NEGATIVE_WORDS)


@lru_cache(maxsize=1024)
def _comparison_terms_cached(text: str) -> frozenset[str]:
    spans = [m.span() for m in _POLARITY_SPAN.finditer(text)]
    spans.extend(m.span() for m in CUE.finditer(text) if m.end() > m.start())
    return frozenset(T.term_set(_blank_spans(text, spans)))


def _comparison_terms(text: str) -> set[str]:
    return set(_comparison_terms_cached(text))


def _copula_parts(text: str) -> tuple[str, str] | None:
    plain = _without_cues(text)
    match = re.search(r"\b(?:is|are|was)\b", plain, re.I)
    if match is None:
        return None
    return plain[:match.start()], plain[match.end():]


def _terms_without_polarity(text: str) -> set[str]:
    return T.term_set(_blank_spans(text, [m.span() for m in _POLARITY_SPAN.finditer(text)]))


@lru_cache(maxsize=1024)
def _copula_terms_cached(text: str) -> tuple[frozenset[str], frozenset[str]] | None:
    parts = _copula_parts(text)
    if parts is None:
        return None
    return (frozenset(_terms_without_polarity(parts[0])),
            frozenset(_terms_without_polarity(parts[1])))


def _copula_terms(text: str) -> tuple[set[str], set[str]] | None:
    parts = _copula_terms_cached(text)
    if parts is None:
        return None
    return set(parts[0]), set(parts[1])


@lru_cache(maxsize=1024)
def _digit_split_cached(text: str) -> tuple[frozenset[str], frozenset[str]]:
    terms = frozenset(T.term_set(text))
    digits = frozenset(term for term in terms if any(ch.isdigit() for ch in term))
    return terms - digits, digits


def _digit_split(text: str) -> tuple[set[str], set[str]]:
    base, digits = _digit_split_cached(text)
    return set(base), set(digits)


def _terminal_version_number(text: str) -> str | None:
    match = re.search(r"\b[A-Z][\w.+-]*\s+(\d+(?:\.\d+)*)\s*[.!?]?\s*$", text)
    return match.group(1) if match else None


def _number_swap(old_text: str, new_text: str) -> bool:
    if _negative(old_text) != _negative(new_text):
        return False
    # A trailing cue ("runs Postgres 17 now") is not part of the claim; compare without it.
    old_text, new_text = _without_cues(old_text).rstrip(), _without_cues(new_text).rstrip()
    old_base, old_digits = _digit_split(old_text)
    new_base, new_digits = _digit_split(new_text)
    if len(old_base) < 2 or old_base != new_base or old_digits == new_digits:
        return False
    if len(old_digits) != 1 or len(new_digits) != 1:
        return False
    return (
        next(iter(old_digits)) == _terminal_version_number(old_text)
        and next(iter(new_digits)) == _terminal_version_number(new_text)
    )


def _slot_change_correct(old: Claim, new: Claim, old_text: str, new_text: str,
                         *, allow_cue_relaxation: bool = True) -> bool:
    if old.attribute != new.attribute or old.value == new.value:
        return False
    if _negative(old_text) != _negative(new_text):
        return False
    if old.attribute in _ADDITIVE_SLOTS and not CUE.search(new_text):
        return False
    return _frames_compatible(old, new, new_text, allow_cue_relaxation=allow_cue_relaxation)


def relation(old_text: str, new_text: str, *, allow_cue_relaxation: bool = True,
             symmetric_qualifiers: bool = False) -> str | None:
    old_negative = _negative(old_text)
    new_negative = _negative(new_text)
    old_terms, new_terms = _comparison_terms(old_text), _comparison_terms(new_text)
    # A negation that adds a qualifying phrase ("... not ... on staging") narrows the old claim
    # instead of reversing it, so both stay true unless the user marks it as a correction. An added
    # filler word ("doesn't support pagination yet") does not narrow it.
    if old_negative != new_negative and T.jaccard(old_terms, new_terms) >= 0.75:
        narrows = bool((new_terms - old_terms) & _qualifier_terms(new_text)) and not CUE.search(new_text)
        if symmetric_qualifiers and not narrows:
            narrows = bool((old_terms - new_terms) & _qualifier_terms(old_text)) and not CUE.search(old_text)
        if not narrows:
            return "correct"

    old_copula = _copula_terms(old_text)
    new_copula = _copula_terms(new_text)
    if old_copula and new_copula and CUE.search(new_text):
        old_subject, old_predicate = old_copula
        new_subject, new_predicate = new_copula
        if old_subject and old_subject == new_subject:
            if old_negative == new_negative and old_predicate != new_predicate:
                return "correct"
            if old_negative != new_negative and old_predicate == new_predicate:
                return "correct"

    if _number_swap(old_text, new_text):
        return "correct"

    old = parse(old_text)
    new = parse_single_slot(new_text)
    if (new is not None and old is not None
            and _slot_change_correct(old, new, old_text, new_text,
                                     allow_cue_relaxation=allow_cue_relaxation)):
        return "correct"

    if new is not None and CUE.search(new_text):
        for old_match in _matches_for_attribute(old_text, new.attribute):
            old_slot = _claim_from_match(old_text, new.attribute, old_match)
            if _slot_change_correct(old_slot, new, old_text, new_text,
                                    allow_cue_relaxation=allow_cue_relaxation):
                return "correct"
    return None


_QUALIFIER = re.compile(
    r"\b(?:on|in|at|for|with|within|during|except|outside|inside|under|from|when|while|unless|until|before|after)"
    r"\s+(?:the\s+|a\s+|an\s+|our\s+|my\s+|their\s+)?([\w.-]+)", re.I)


def _qualifier_terms(text: str) -> set[str]:
    """Terms that open a qualifying phrase: the head word after a preposition or condition."""
    return {t for m in _QUALIFIER.finditer(text) for t in T.term_set(m.group(1))}


def describe(old_text: str, new_text: str) -> str:
    """One-line confirmation of a correction, e.g. ``port 4400 → 6600``."""
    old, new = parse(old_text), parse(new_text)
    if old and new and old.attribute == new.attribute and old.value != new.value:
        return f"{old.attribute} {old.value} → {new.value}"
    return f"{old_text.strip()!r} → {new_text.strip()!r}"
