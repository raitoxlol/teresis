"""Text normalization, tokenization, and FTS5 query building."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable
from functools import lru_cache
from typing import NamedTuple

_WORD = re.compile(r"[\w][\w'’.-]*[\w]|[\w]", re.UNICODE)
_CONTRACTIONS = frozenset(
    """aren't can't couldn't didn't doesn't don't hadn't hasn't haven't he'd he'll he's
    i'd i'll i'm i've isn't it's let's mightn't mustn't shan't she'd she'll she's
    shouldn't that's there's they'd they'll they're they've wasn't we'd we'll we're
    we've weren't what's where's who's won't wouldn't you'd you'll you're you've""".split()
)

STOPWORDS = frozenset(
    """a an and are as at be been but by can could did do does doing for from had has have
    having he her here hers him his how i if in into is it its itself just me my of on or our
    ours she should so some such than that the their them then there these they this those
    to too us was we were what when where which while who whom why will with would you your
    yours about after again all also am any because before being below between both down
    during each few further more most no nor not now off once only other out over own same
    under until up very""".split()
)


def normalize(text: str) -> str:
    """Words for search and the stored index. Distinct claims can share this form."""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())


def content_hash(text: str) -> str:
    return hashlib.sha256(normalize(text).encode()).hexdigest()[:32]


def legacy_sync_hash(text: str) -> str:
    """Older peer imports indexed the text before removing punctuation."""
    return hashlib.sha256(" ".join(text.casefold().split()).encode()).hexdigest()[:32]


def _fact_form(text: str) -> str:
    """Ignore case, spacing and sentence endings, keeping symbols inside the statement."""
    folded = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
    return folded.rstrip(".!?") or folded


def same_fact(a: str, b: str) -> bool:
    return a == b or _fact_form(a) == _fact_form(b)


# Ordinary prose can be paraphrased. A comparison, sign, unit or decimal separator
# and its operand must survive even when full-text search discarded the punctuation.
_SYMBOLS = re.compile(r"""((?:[^\w\s.,:;?'’"()-]|(?<!\w)-|[.,:](?=\d))+)\s*(\w*)""")


_DIRECTIONS = {word: pair for pair in (("before", "after"), ("on", "off"), ("to", "from"),
                                       ("under", "over"), ("below", "above")) for word in pair}


class ClaimModifiers(NamedTuple):
    polarity: frozenset[str]
    symbols: list[tuple[str, str]]
    directions: dict[tuple[str, str], list[str]]
    qualified_order: list[str]

    def compatible_with(self, other: ClaimModifiers) -> bool:
        if self.polarity != other.polarity or self.symbols != other.symbols:
            return False
        # Added detail is fine ("turn on backups on Mondays"). Reversing a
        # direction or swapping the roles of "to" and "from" is not.
        for pair, words in self.directions.items():
            theirs = other.directions.get(pair)
            if theirs and words != theirs and len(set(words + theirs)) > 1:
                return False
        return not self.qualified_order or same_order(self.qualified_order, other.qualified_order)


def claim_modifiers(text: str) -> ClaimModifiers:
    folded = _fact_form(text)
    words = tokens(text, keep_stopwords=True)
    # Match whole terms so "sign-off" doesn't reverse an earlier "on".
    directions = {}
    for word in words:
        if word in _DIRECTIONS:
            directions.setdefault(_DIRECTIONS[word], []).append(word)
    flags = _polarity(words)
    if "only" in words:
        flags = flags | {"only"}
    # Search drops these words. Preserve what they qualify when comparing claims.
    order = []
    if flags & {"not", "no", "only"}:
        for word in words:
            if word.endswith("n't") or word == "dont":
                order.append("not")
            elif word in ("no", "not", "only") or word not in STOPWORDS:
                order.append(_stem(word))
    return ClaimModifiers(flags, _SYMBOLS.findall(folded), directions, order)


def numbered_terms(terms: Iterable[str]) -> frozenset[str]:
    """The versions, ports and other numbered terms two identical claims must share."""
    return frozenset(t for t in terms if any(ch.isdigit() for ch in t))


def tokens(text: str, *, keep_stopwords: bool = False) -> list[str]:
    out = []
    for raw in _WORD.findall(unicodedata.normalize("NFKC", text).casefold()):
        tok = raw.replace("’", "'").strip("'.-")
        if not tok:
            continue
        if not keep_stopwords and tok in _CONTRACTIONS:
            continue
        if tok.endswith("'s") and len(tok) > 2:
            tok = tok[:-2]
        if not tok or (not keep_stopwords and tok in STOPWORDS):
            continue
        out.append(tok)
    return out


def _stem(tok: str) -> str:
    # Light suffix stripping for similarity scoring only (FTS uses Porter).
    for suf in ("ingly", "edly", "ing", "ed", "es", "ly", "s"):
        if len(tok) > len(suf) + 2 and tok.endswith(suf):
            return tok[: -len(suf)]
    return tok


# Porter's 1980 stemming algorithm as SQLite FTS5's ``porter`` tokenizer runs it (which adds
# "bli" and "logi" to step 2, leaves words under 3 or over 64 bytes alone and never takes a word
# down to nothing). Python-side scoring must reduce words exactly as the index that matched them.
_STEP2 = (("ational", "ate"), ("tional", "tion"), ("enci", "ence"), ("anci", "ance"), ("izer", "ize"),
          ("logi", "log"), ("bli", "ble"), ("alli", "al"), ("entli", "ent"), ("eli", "e"), ("ousli", "ous"),
          ("ization", "ize"), ("ation", "ate"), ("ator", "ate"), ("alism", "al"), ("iveness", "ive"),
          ("fulness", "ful"), ("ousness", "ous"), ("aliti", "al"), ("iviti", "ive"), ("biliti", "ble"))
_STEP3 = (("icate", "ic"), ("ative", ""), ("alize", "al"), ("iciti", "ic"), ("ical", "ic"), ("ful", ""),
          ("ness", ""))
_STEP4 = ("al", "ance", "ence", "er", "ic", "able", "ible", "ant", "ement", "ment", "ent", "ion", "ou",
          "ism", "ate", "iti", "ous", "ive", "ize")


def _shape(word: str) -> str:
    """"c"/"v" per letter. "y" is a vowel only after a consonant."""
    out = ""
    for ch in word:
        out += "v" if ch in "aeiou" or (ch == "y" and out.endswith("c")) else "c"
    return out


def _measure(stem: str) -> int:
    """Porter's m: how many vowel run -> consonant run transitions the stem has."""
    return _shape(stem).count("vc")


def _ends_cvc(word: str) -> bool:
    return _shape(word).endswith("cvc") and word[-1] not in "wxy"


def _replace_suffix(word: str, rules: tuple[tuple[str, str], ...]) -> str:
    """Apply the longest matching suffix rule, if what is left has m > 0."""
    best = max((r for r in rules if len(word) > len(r[0]) and word.endswith(r[0])),
               key=lambda r: len(r[0]), default=None)
    if best is not None and _measure(word[: -len(best[0])]) > 0:
        return word[: -len(best[0])] + best[1]
    return word


@lru_cache(maxsize=65536)
def porter_stem(word: str) -> str:
    """Porter stem of one case-folded word."""
    if not 3 <= len(word.encode("utf-8", "surrogatepass")) <= 64 or word[-1].isdigit():
        return word
    w = word
    # 1a: plurals
    if (w.endswith("sses") and len(w) > 4) or (w.endswith("ies") and len(w) > 3):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    # 1b: -eed, -ed, -ing
    if w.endswith("eed") and len(w) > 3:
        if _measure(w[:-3]) > 0:
            w = w[:-1]
    else:
        for suffix in ("ed", "ing"):
            stem = w[: -len(suffix)]
            if w.endswith(suffix) and "v" in _shape(stem):
                w = stem
                if w.endswith(("at", "bl", "iz")):
                    w += "e"
                elif len(w) > 1 and w[-1] == w[-2] and w[-1] not in "aeioulsz":  # a doubled "y" counts too
                    w = w[:-1]
                elif _measure(w) == 1 and _ends_cvc(w):
                    w += "e"
                break
    # 1c
    if w.endswith("y") and "v" in _shape(w[:-1]):
        w = w[:-1] + "i"
    w = _replace_suffix(w, _STEP2)
    w = _replace_suffix(w, _STEP3)
    # 4: drop a residual suffix from a long enough stem
    suffix = max((s for s in _STEP4 if len(w) > len(s) and w.endswith(s)), key=len, default="")
    if suffix:
        stem = w[: -len(suffix)]
        if _measure(stem) > 1 and (suffix != "ion" or stem.endswith(("s", "t"))):
            w = stem
    # 5: final -e and -ll
    if w.endswith("e"):
        m = _measure(w[:-1])
        if m > 1 or (m == 1 and not _ends_cvc(w[:-1])):
            w = w[:-1]
    if w.endswith("ll") and _measure(w[:-1]) > 1:
        w = w[:-1]
    return w


_LATIN_MARKS = re.compile(r"(?<=[a-z])[\u0300-\u036f]+")


def fold_diacritics(text: str) -> str:
    """Drop accents from Latin letters of case-folded text, like FTS5's ``remove_diacritics 2``."""
    if text.isascii():
        return text
    return unicodedata.normalize("NFC", _LATIN_MARKS.sub("", unicodedata.normalize("NFD", text)))


def term_set(text: str) -> set[str]:
    return {_stem(t) for t in tokens(text)}


def term_seq(text: str) -> list[str]:
    """Stemmed terms in order, repeats kept — the ordered counterpart of ``term_set``."""
    return [_stem(t) for t in tokens(text)]


def same_order(a: list[str], b: list[str]) -> bool:
    """True when the terms shared by both sequences appear in the same order.

    Terms present on only one side are ignored, so a refinement that adds words
    still matches; a permutation of the same words does not.
    """
    shared = set(a) & set(b)
    return [t for t in a if t in shared] == [t for t in b if t in shared]


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def containment(a: set[str], b: set[str]) -> float:
    """Fraction of the smaller set contained in the larger."""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def _quote(tok: str) -> str:
    return '"' + tok.replace('"', '""') + '"'


def fts_query(text: str) -> str | None:
    """OR-query over meaningful terms; BM25 rewards documents matching more of them."""
    toks = tokens(text)
    if not toks:
        toks = tokens(text, keep_stopwords=True)
    # FTS5 indexes the original text. Keep literal forms it doesn't fold like
    # Python does (e.g. ＡＰＩ → api, Straße → strasse) alongside normalized ones.
    if not text.isascii():
        for word in _WORD.findall(text.lower()):
            if not word.isascii() and unicodedata.normalize("NFKC", word).casefold() != word:
                toks.append(word)
    toks = list(dict.fromkeys(toks))
    if not toks:
        return None
    return " OR ".join(_quote(t) for t in toks)


def trigram_query(text: str, max_grams: int = 48) -> str | None:
    """OR over character trigrams so misspellings and partial words still match."""
    grams: list[str] = []
    for tok in dict.fromkeys(tokens(text)):
        if len(tok) < 4:
            continue
        for i in range(len(tok) - 2):
            grams.append(tok[i : i + 3])
    grams = list(dict.fromkeys(grams))[:max_grams]
    if not grams:
        return None
    return " OR ".join(_quote(g) for g in grams)


def estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def error_text(exc: BaseException) -> str:
    """Message text fit to show a user: a KeyError's arg is the missing name, not a repr."""
    if isinstance(exc, KeyError) and exc.args:
        return str(exc.args[0])
    return str(exc)


_BETWEEN = re.compile(r"\bbetween\s+(.+?)\s+and\s+(.+?)(?:\?|$)", re.I)
_FIRST_OR = re.compile(r"(?:first|earlier|before|longer|more recently)[,:]\s+(.+?)\s+or\s+(.+?)(?:\?|$)", re.I)
_SINCE_WHEN = re.compile(r"\bsince\s+(.+?)\s+when\s+(.+?)(?:\?|$)", re.I)
_COMPARE = re.compile(r"\bcompare\s+(.+?)\s+(?:and|with|to|vs\.?)\s+(.+?)(?:\?|$)", re.I)
_QUOTED = re.compile(r"['\"]([^'\"]{2,60})['\"]")


def sub_queries(query: str) -> list[str]:
    """Split short comparison / multi-entity queries into clauses so neither side drowns the other."""
    q = (query or "").strip()
    if len(q) > 240:
        return []
    for pat in (_BETWEEN, _FIRST_OR, _SINCE_WHEN, _COMPARE):
        if m := pat.search(q):
            a, b = m.group(1).strip(" ,.?!"), m.group(2).strip(" ,.?!")
            if len(a) <= 100 and len(b) <= 100 and tokens(a) and tokens(b):
                return [a, b]
    quoted = [m.group(1).strip() for m in _QUOTED.finditer(q) if tokens(m.group(1))]
    quoted = list(dict.fromkeys(quoted))
    if 2 <= len(quoted) <= 3:
        return quoted
    return []


# Words that flip a statement. Read from the raw words: term_set drops "not", "no" and
# contractions as stopwords and stems "always", so it cannot see them. Explicit verb forms
# handle "avoiding"/"stopped" without misclassifying nouns like "tab stops".
_POLARITY = frozenset({"never", "always", "not", "no", "stop", "avoid", "without"})
_POLARITY_FORMS = {
    "avoids": "avoid",
    "avoided": "avoid",
    "avoiding": "avoid",
    "stopped": "stop",
    "stopping": "stop",
}


def polarity(text: str) -> frozenset[str]:
    """The polarity words in ``text``; every "n't" contraction counts as "not"."""
    return _polarity(tokens(text, keep_stopwords=True))


def _polarity(words: list[str]) -> frozenset[str]:
    out = set()
    for tok in words:
        if tok.endswith("n't") or tok == "dont":
            out.add("not")
        elif tok in _POLARITY:
            out.add(tok)
        elif tok in _POLARITY_FORMS:
            out.add(_POLARITY_FORMS[tok])
    return frozenset(out)
