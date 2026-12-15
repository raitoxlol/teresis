"""The evidence packet: what Teresis puts in front of a model before a turn, and why.

``build_packet`` is the one function that decides what Hermes prefetch injects. It returns a
structured ``Packet``: the items it included, in order, each with a reason code, and the
candidates it looked at and left out, each with a reason code. ``Packet.render()`` turns the
items into the prompt text; ``Packet.text`` is the same string, kept up to date while the
packet is built so the budget check covers every header, citation and separator.

Building a packet never writes to the store: reads use ``touch=False`` and no entity
expansion, and the optional explain pass only reads.
"""

from __future__ import annotations

import re
import math
import time
from dataclasses import asdict, dataclass, field, replace
from functools import lru_cache
from typing import Any, Callable, Iterable, Optional, Sequence

from . import blocks as _blocks
from . import decisions as _decisions
from . import provenance as _prov
from . import relations as _relations
from . import rendering as _rendering
from . import threats as _threats
from . import secrets as _secrets
from . import stale as _stale
from . import strength as _strength
from .store import Memory, scope_chain
from .entities import _NOISE
from .rendering import INJECT_LEAD
from . import text as T
from .text import estimate_tokens, tokens

ITEM_CHARS = _rendering.CONTEXT_CHARS
MAX_ITEMS = 30     # hard cap on memories per packet, whatever the caller asks for
MAX_EPISODES = 6   # past-conversation excerpts per packet
EPISODE_SCAN = 16   # past-conversation candidates considered
MAX_CORE = 6       # standing rows per packet: pinned + keyed user facts present without a query match
CORE_SCAN = 24     # standing rows inspected per packet before the cap is applied
RELATION_SCAN = 24 # typed-relation evidence rows inspected per packet

SECTION_CORE = "Standing memory (pinned, user)"
SECTION_DIRECT = "Long-term memory (teresis)"
SECTION_LINKED = "Related facts (shared entity)"
SECTION_EPISODE = "Related past conversation"

# Roles, in packet order.
ROLE_CORE, ROLE_DIRECT, ROLE_LINKED, ROLE_EPISODE = "core", "direct", "linked", "episode"
ROLE_ORDER = (ROLE_CORE, ROLE_DIRECT, ROLE_LINKED, ROLE_EPISODE)

# Why an item is in the packet.
PINNED = "pinned"
USER_KEY = "user_key"
DIRECT_HIT = "direct_hit"
LINKED_PEER = "linked_peer"
LINKED_RELATION = "linked_relation"
EPISODE = "episode"
REPLY = "reply"
INCLUDED = frozenset({PINNED, USER_KEY, DIRECT_HIT, LINKED_PEER, LINKED_RELATION, EPISODE, REPLY})

# Why a candidate was left out. The trust gate's own reasons (provenance.injectable) are kept
# with '-' turned into '_': candidate, threat, system_turn, checkpoint, injected, unreviewed_auto.
BELOW_FLOOR = "below_floor"
NO_ANCHOR = "no_anchor"
OTHER_ENTITY = "other_entity"
DUPLICATE = "duplicate"
REPEATS_FACT = "repeats_fact"
OVER_BUDGET = "over_budget"
PACKET_FULL = "packet_full"
EPISODE_CAP = "episode_cap"
EPISODES_OFF = "episodes_off"
CORE_CAP = "core_cap"
CORE_OFF = "core_off"
# Only from the explain pass: rows the word index matches that recall never returned.
RANK_CUTOFF = "rank_cutoff"
OUT_OF_SCOPE = "out_of_scope"
CANDIDATE = "candidate"
SUPERSEDED = "superseded"
SHADOWED = "shadowed_by_profile"
FORGOTTEN = "forgotten"
EXPIRED = "expired"
# Past conversation whose only statement is a value a keyed fact has since replaced. A mixed excerpt
# is kept with the stale sentence replaced by ``stale.OMITTED``; the item's ``detail`` says why.
STALE = "stale"
NEEDS_RECHECK = "needs_recheck"
# Why a packet holds no memories (besides NO_ANCHOR, BELOW_FLOOR and the drop reasons above).
BUDGET_ZERO = "budget_zero"
LIMIT_ZERO = "limit_zero"
TRIVIAL = "trivial_query"
NO_MATCH = "no_match"

REASONS = {
    PINNED: "pinned, present on every non-trivial turn",
    USER_KEY: "a keyed fact in the user scope, present on every non-trivial turn",
    DIRECT_HIT: "matched the question",
    LINKED_PEER: "shares one unambiguous entity with an injected fact",
    LINKED_RELATION: "backs a typed relation matching the question's intent",
    EPISODE: "past conversation that matched the question",
    REPLY: "the turn after a past question that matched",
    BELOW_FLOOR: "score below prefetch_min_score",
    NO_ANCHOR: "shares no distinctive word with the question",
    OTHER_ENTITY: "about a different named thing than the question asks about",
    DUPLICATE: "already in the packet",
    REPEATS_FACT: "repeats a fact already in the packet",
    OVER_BUDGET: "would exceed the token budget",
    PACKET_FULL: "the packet already holds the maximum number of memories",
    EPISODE_CAP: f"{MAX_EPISODES} conversation excerpts already included",
    EPISODES_OFF: "past conversation is turned off",
    CORE_CAP: f"{MAX_CORE} standing rows already included",
    CORE_OFF: "standing memory is turned off",
    CANDIDATE: "unreviewed candidate (quarantined)",
    "threat": "instruction-shaped text",
    "system_turn": "written by an automated turn",
    "checkpoint": "compression checkpoint",
    "injected": "looks like injected or system text",
    "unreviewed_auto": "picked up automatically and not reviewed",
    RANK_CUTOFF: "matched, but ranked below the recall cutoff",
    OUT_OF_SCOPE: "outside the readable scopes",
    SUPERSEDED: "replaced by a newer version",
    SHADOWED: "the profile has its own value for this shared key",
    FORGOTTEN: "forgotten",
    EXPIRED: "expired",
    STALE: "states a value a keyed fact has since replaced",
    NEEDS_RECHECK: "the supporting evidence no longer holds",
    BUDGET_ZERO: "the token budget is 0",
    LIMIT_ZERO: "the memory limit is 0",
    TRIVIAL: "trivial message, nothing is looked up",
    NO_MATCH: "nothing in the readable scopes matched",
}


def describe(reason: str) -> str:
    return REASONS.get(reason, reason.replace("_", " "))


# -- rendering ------------------------------------------------------------------------------

def _trim(text: str, n: int) -> str:
    return _rendering.trim(text, n)


def render_content(memory: Memory) -> str:
    """The text injected for one memory: flattened, trimmed, plus the day it was saved when it says
    "tomorrow" or "next week" (detected on the full content, so a trimmed phrase still counts)."""
    return _rendering.memory_content(memory, max_chars=_rendering.context_limit(memory))


def render_line(memory: Memory, via: str | None = None) -> str:
    return _rendering.recorded_line(memory, max_chars=_rendering.context_limit(memory), via=via)


def _fragment(has_text: bool, prev_section: str, section: str, line: str) -> str:
    """What one memory line adds to the packet text: a separator, a section header when the
    section changes, and the line."""
    sep = "\n" if has_text else ""
    header = "" if prev_section == section else sep + "## " + section + "\n"
    return sep + header + line


def render(items: Iterable["PacketItem"]) -> str:
    """The prompt text for ``items``."""
    body, section = "", ""
    for it in items:
        body += _fragment(bool(body), section, it.section, it.text)
        section = it.section
    return INJECT_LEAD + "\n\n" + body if body else ""


# -- the relevance gate (prefetch only; tool recall does not use it) -------------------------

# Unstemmed tokens that are too common to justify injecting a memory on their own.
# Inflected forms are included so "likes" does not sneak past "like".
PREFETCH_WEAK = frozenset(
    t + suffix
    for t in """like want need order get make use have take give please help really just more some also
    thing things stuff good bad new one user call write read file run set put see look time day
    way work said first later check about would could should done yeah yes okay thanks something
    anything remotely table place can got let lot yet try say ask add
    ago hey big man guy bit put""".split()
    for suffix in ("", "s", "es", "ed", "ing")
)


INFLECTIONS = ("s", "es", "ed", "ing", "d")


def term_covers(query_tok: str, memory_tok: str) -> bool:
    """True when the memory token is the query token or a light inflection of it.

    Query "rolls" does not cover memory "roll". That direction is how lexical
    search pulled "roll back" into a tuna-rolls turn.
    """
    if query_tok == memory_tok:
        return True
    if len(query_tok) < 4 or not memory_tok.startswith(query_tok):
        return False
    return memory_tok[len(query_tok):] in INFLECTIONS


def distinctive_terms(query: str) -> list[str]:
    return [t for t in tokens(query) if len(t) >= 3 and t not in PREFETCH_WEAK]


@lru_cache(maxsize=64)
def _distinctive_terms_cached(query: str) -> tuple[str, ...]:
    return tuple(distinctive_terms(query))


def _relevance_with_terms(distinctive: tuple[str, ...], content: str, *, floor: float, score: float | None) -> str:
    if (score or 0) < floor:
        return BELOW_FLOOR
    if not distinctive:
        return NO_ANCHOR
    memory_toks = [t for t in tokens(content) if t not in PREFETCH_WEAK]
    if any(term_covers(q, m) for q in distinctive for m in memory_toks):
        return ""
    return NO_ANCHOR


_NAME_WORD = re.compile(r"[^\W\d_][\w'’-]*")
_SENTENCE_END = frozenset(".!?:;\n")


def _words(text: str) -> list[tuple[str, bool, bool]]:
    """(word, sentence_initial, possessive) for each word, with a trailing 's removed."""
    out = []
    for m in _NAME_WORD.finditer(text):
        w = m.group()
        bare = w.removesuffix("'s").removesuffix("’s")
        before = text[:m.start()].rstrip(" \t\"'“‘(*-")
        out.append((bare, not before or before[-1] in _SENTENCE_END, bare != w))
    return out


def _capitalized(word: str) -> bool:
    return len(word) >= 2 and word[0].isupper() and not word.isupper() and word.casefold() not in _NOISE


def named_terms(query: str, *, include_initial: bool) -> set[str]:
    """Include the leading subject when a partial lookup could miss 'Falcon' in 'Falcon worker port'."""
    return {word.casefold() for word, initial, possessive in _words(query)
            if (include_initial or not initial or possessive) and _capitalized(word)}


def _name_pairs(text: str) -> list[tuple[str, str, int]]:
    """(name, head, side) for each name directly next to a lowercase word.

    "the Kestrel worker" gives ("kestrel", "worker", +1); "Alice's birthday" gives
    ("alice", "birthday", +1)."""
    words = _words(text)
    # In prose, a sentence-initial capital alone does not identify a name.
    names = [_capitalized(w) and (possessive or not initial) for w, initial, possessive in words]
    out = []
    for i, (w, _, _) in enumerate(words):
        if not names[i]:
            continue
        for side in (1, -1):
            j = i + side
            if 0 <= j < len(words) and not names[j]:
                head = words[j][0]
                if head.islower() and head not in T.STOPWORDS:
                    out.append((w.casefold(), head, side))
    return out


def other_entity(query: str, content: str) -> bool:
    """True when the question names X and the memory says the same thing about a different Y.

    "Which port does the Falcon worker listen on?" must not be answered with "The Kestrel worker
    listens on port 6600.": both put a name next to "worker", the names differ, and the memory
    never mentions Falcon."""
    asked = _name_pairs(query)
    if not asked:
        return False
    content_words = {w.casefold() for w, _, _ in _words(content)}
    query_words = {w.casefold() for w, _, _ in _words(query)}
    stated = _name_pairs(content)
    for name, head, side in asked:
        if name in content_words:
            continue
        for other, mhead, mside in stated:
            if mside == side and other not in query_words and term_covers(head, mhead):
                return True
    return False


def relevance(query: str, content: str, *, floor: float, score: float | None) -> str:
    """'' when ``content`` may be injected for ``query``, else BELOW_FLOOR or NO_ANCHOR."""
    if (score or 0) < floor:
        return BELOW_FLOOR
    return _relevance_with_terms(_distinctive_terms_cached(query), content, floor=floor, score=score)


def standing_cuts(query: str, fact: Memory, standing: Sequence[Memory]) -> Iterable[int]:
    """Possible prefix lengths, longest first, when a direct fact needs room.

    Protect the first row and stop at any matching block, explicit pin or user fact.
    Callers check scope, provenance and fit before applying any cut.
    """
    meta = fact.meta or {}
    if (len(standing) < 2 or fact.kind != "fact" or fact.pinned or len(fact.content) > ITEM_CHARS
            or getattr(fact, "_context_of", None) or meta.get("corrected_by") or meta.get("capture_id")
            or _strength.count(meta.get("stale_count"))):
        return
    terms = _distinctive_terms_cached(query)
    if len(set(terms).intersection(tokens(fact.content))) < 2 or other_entity(query, fact.content):
        return
    for i in range(len(standing) - 1, 0, -1):
        pin = standing[i]
        if not _blocks.is_block(pin):
            return
        name = re.sub(r"[_.-]+", " ", (pin.key or "").removeprefix("block."))
        if _relevance_with_terms(terms, f"{name} {pin.content}", floor=0, score=0) != NO_ANCHOR:
            return
        yield i


def prefetch_relevant(query: str, content: str, *, floor: float, score: float | None) -> bool:
    """Prefetch injection gate. Tool recall does not use this."""
    return not relevance(query, content, floor=floor, score=score)


# Query intent classes keyed to the closed relation predicates. Several classes may match;
# no match means the relation stage abstains entirely.
_INTENT_RULES = (
    (re.compile(r"\b(?:when|schedule|scheduled|standup|deploy|deploys|deployment|meeting|every|time)\b", re.I),
     (_relations.SCHEDULED_AT,)),
    (re.compile(r"\b(?:prefer|prefers|preferred|preference|favou?rite|editor|style|like|likes|liked)\b", re.I),
     (_relations.PREFERS,)),
    (re.compile(r"\b(?:use|uses|using|used|stack|database|host|hosted|framework|run|runs|running)\b", re.I),
     (_relations.USES, _relations.LISTENS_ON)),
    (re.compile(r"\b(?:where|city|live|lives|living|based)\b", re.I),
     (_relations.LOCATED_IN,)),
)


@lru_cache(maxsize=256)
def intent_predicates(query: str) -> tuple[str, ...]:
    """Closed relation predicates admitted by the intent of ``query`` (empty: abstain)."""
    out: list[str] = []
    for pattern, predicates in _INTENT_RULES:
        if pattern.search(query or ""):
            for predicate in predicates:
                if predicate not in out:
                    out.append(predicate)
    return tuple(out)


def trust_gate(m: Memory) -> str:
    """'' when the row may stand in a prompt (provenance.injectable), else its reason code."""
    ok, why = _prov.injectable(m.kind, m.content, m.meta, m.source)
    return "" if ok else why.replace("-", "_")


_TRIVIAL = {"ok", "okay", "yes", "no", "thanks", "thank you", "hi", "hey", "continue", "go ahead",
            "do it", "done", "next", "lgtm", "k"}


def is_trivial(text: Optional[str]) -> bool:
    """Fallback for Hermes' ``is_trivial_prompt``: acknowledgements and slash commands."""
    t = (text or "").strip().lower().strip("!?. ")
    return not t or t.startswith("/") or t in _TRIVIAL


# -- the packet -----------------------------------------------------------------------------

@dataclass(frozen=True)
class PacketItem:
    """One included memory."""
    id: str
    kind: str
    key: Optional[str]
    scope: Optional[str]
    role: str            # direct | linked | episode
    reason: str          # one of INCLUDED
    section: str         # the "## ..." header it renders under
    text: str            # the rendered line
    tokens: int          # estimated tokens this item added, header and separators included
    via: Optional[str] = None
    score: Optional[float] = None
    origin: Optional[str] = None
    trust: Optional[str] = None
    created_at: Optional[float] = None
    expires_at: Optional[float] = None
    detail: str = ""     # e.g. which stale sentence was omitted, and the fact that replaced it


@dataclass(frozen=True)
class Dropped:
    """A candidate that was looked at and left out."""
    id: str
    kind: str
    scope: str
    stage: str           # direct | linked | episode | index (explain pass: found by the word index only)
    reason: str
    score: Optional[float] = None
    via: Optional[str] = None
    preview: str = ""    # empty for forgotten or out-of-scope rows
    detail: str = ""     # e.g. the keyed fact that made an excerpt stale


@dataclass(frozen=True)
class PacketOptions:
    min_score: float = 0.45   # prefetch_min_score; episodes use max(0.3, min_score)
    linked: bool = False      # prefetch_linked
    episodes: bool = True     # capture_turns
    core: bool = True         # prefetch_core: pinned + keyed user rows without a query match
    explain: bool = False     # also report rows recall never returned (read-only, extra queries)


@dataclass
class Packet:
    query: str                      # after secret redaction; '' when nothing was looked up
    scopes: tuple[str, ...]
    limit: int
    budget: int
    inherit: bool = True            # False: only ``scopes`` are read, not their parent chain
    items: list[PacketItem] = field(default_factory=list)
    dropped: list[Dropped] = field(default_factory=list)
    text: str = ""
    empty_reason: str = ""          # set when no memory is included; never rendered
    episode_scope: str | None = None
    _section: str = field(default="", repr=False)
    _ids: set = field(default_factory=set, repr=False)
    _now: float | None = field(default=None, repr=False)

    @property
    def memories(self) -> list[PacketItem]:
        return [it for it in self.items if it.id]

    @property
    def ids(self) -> list[str]:
        return [it.id for it in self.items if it.id]

    @property
    def full(self) -> bool:
        return len(self._ids) >= self.limit or self.budget <= 0

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.text) if self.text else 0

    def render(self) -> str:
        return render(self.items)

    def to_dict(self) -> dict[str, Any]:
        return {"query": self.query, "scopes": list(self.scopes), "inherit": self.inherit, "limit": self.limit,
                "budget": self.budget, "tokens": self.tokens, "empty_reason": self.empty_reason,
                "text": self.text, "items": [asdict(it) for it in self.items],
                "dropped": [asdict(d) for d in self.dropped]}

    # -- building (build_packet only) --
    def _add(self, m: Memory, section: str, role: str, reason: str, via: str | None = None,
             *, cite_via: bool = True, detail: str = "") -> str:
        """Append ``m`` if it fits; '' on success, else the reason it was left out."""
        if self.full:
            return PACKET_FULL
        if m.id in self._ids:
            return DUPLICATE
        line = render_line(m, via if cite_via else None)
        if _threats.first_threat(line, full=True):
            return "threat"
        meta = m.meta or {}
        confirmed = meta.get("last_confirmed_at")
        try:
            old_confirmation = (isinstance(confirmed, (int, float)) and not isinstance(confirmed, bool)
                                and math.isfinite(float(confirmed)) and float(confirmed) > 0
                                and ((self._now if self._now is not None else time.time()) - float(confirmed)) >= 90 * 86400)
        except (OverflowError, ValueError):
            old_confirmation = False  # a malformed timestamp counts as absent
        if _strength.count(meta.get("stale_count")) > 0 or old_confirmation:
            line += " (confirm?)"
        fragment = _fragment(bool(self.text), self._section, section, line)
        total = estimate_tokens(self.text + fragment)
        if total > self.budget:
            return OVER_BUDGET
        before = estimate_tokens(self.text) if self.items else 0
        origin = _prov.effective_origin(m.meta, m.source, m.kind)
        self.items.append(PacketItem(
            m.id, m.kind, m.key, m.scope, role, reason, section, line,
            total - before, via=via, score=m.score,
            origin=origin, trust=_prov.trust_of(origin), created_at=m.created_at, expires_at=m.expires_at,
            detail=detail))
        self.text += fragment
        self._ids.add(m.id)
        self._section = section
        return ""


def _preview(m: Memory) -> str:
    return _trim(" ".join((m.content or "").split()), 100)


def _drop(m: Memory, stage: str, reason: str, *, via: str | None = None, preview: bool = True,
          detail: str = "") -> Dropped:
    return Dropped(m.id, m.kind, m.scope, stage, reason, m.score, via,
                   _preview(m) if preview and reason != NEEDS_RECHECK else "", detail)


def build_packet(store, query: str, scopes: Sequence[str], *, limit: int, budget: int,
                 options: PacketOptions | None = None, inherit: bool = True, trivial: Callable[[str], bool] = is_trivial,
                 profile_user_scope: str | None = None, episode_scope: str | None = None) -> Packet:
    """What prefetch injects for ``query``: at most ``limit`` memories in at most ``budget``
    estimated tokens of rendered text.

    Past conversation comes only from the agent's readable episode scope (default ``scopes[0]``).
    Standing facts precede direct and linked facts, then at most ``MAX_EPISODES`` excerpts,
    with the turn after a past question directly behind its question.
    Every row passes the trust gate; recall supplies only active rows in readable scopes.
    With ``inherit=False`` only the listed scopes are read, not their parents: the caller passes
    the exact chain it is allowed to read (Hermes does, so a profile never reads ``hermes``).
    """
    opts = options or PacketOptions()
    scopes = tuple(scopes)
    p = Packet(query="", scopes=scopes, limit=min(MAX_ITEMS, int(limit)), budget=int(budget),
               inherit=bool(inherit))
    if not scopes:
        p.empty_reason = OUT_OF_SCOPE
        return p
    if episode_scope is None:
        episode_scope = scopes[0]
    if episode_scope in scopes:
        p.episode_scope = episode_scope
    if trivial(query):
        p.empty_reason = TRIVIAL
        return p
    if p.full:
        p.empty_reason = BUDGET_ZERO if p.budget <= 0 else LIMIT_ZERO
        return p
    p.text = INJECT_LEAD
    p.query = _secrets.redact_secrets(query)[0]
    with store._snapshot():
        p._now = store._read_time()
        return _populate(store, p, opts, profile_user_scope)


def _populate(store, p: Packet, opts: PacketOptions, profile_user_scope: str | None) -> Packet:
    q, scopes = p.query, p.scopes
    floor = opts.min_score
    query_terms = _distinctive_terms_cached(q)
    # Only the agent's exact, readable user scope may take precedence over opted-in legacy user memory.
    # Hermes passes the profile's USER scope; other callers keep the ``<agent scope>/user`` convention.
    if profile_user_scope is None:
        profile_user_scope = f"{scopes[0]}/user"
    if profile_user_scope not in scopes:
        profile_user_scope = None
    shadowed_user_keys = store.user_fallback_keys(scopes, profile_user_scope)

    support = _decisions.support_reader(store, p._now)

    def gate_reason(m: Memory) -> str:
        return NEEDS_RECHECK if support(m.id) is False else trust_gate(m)

    # Standing rows first: pinned curation and the keyed user model are present whether or not
    # they share a word with the question. They draw from the same budget and item cap as
    # query-matched rows, and a row the question also matches is reported here, not duplicated
    # in the direct stage.
    standing: list[Memory] = []
    if opts.core and not p.full:
        for m in store.standing(scopes, inherit=p.inherit, limit=CORE_SCAN, profile_user_scope=profile_user_scope,
                                shadowed_user_keys=shadowed_user_keys):
            reason = PINNED if m.pinned else USER_KEY
            why = (gate_reason(m)
                   or (CORE_CAP if len(standing) >= MAX_CORE else "")
                   or p._add(m, SECTION_CORE, ROLE_CORE, reason))
            if why:
                p.dropped.append(_drop(m, ROLE_CORE, why))
            else:
                standing.append(m)

    # Facts may not take every slot: a third of what is left is kept for past conversation.
    kept = max(0, p.limit - len(p._ids)) // 3 if opts.episodes and p.episode_scope else 0
    p.limit -= kept
    direct = store.recall(q, scope=list(scopes), inherit=p.inherit, k=min(60, max(12, 3 * (p.limit + kept))),
                          exclude_kinds=["episode", _prov.CANDIDATE_KIND], touch=False, expand_entities=False,
                          shadowed_user_keys=shadowed_user_keys)
    anchors: list[Memory] = []
    # The trust gate is reported before relevance (both are pure, so the order changes no
    # output, only which reason a row gets). Rows after the packet fills still get their gate
    # reason; only rows that pass it are reported as packet_full.
    for m in direct:
        why = (gate_reason(m) or _relevance_with_terms(query_terms, m.content, floor=floor, score=m.score)
               or (OTHER_ENTITY if other_entity(q, m.content) else "")
               or p._add(m, SECTION_DIRECT, ROLE_DIRECT, DIRECT_HIT))
        # Until a direct hit fits, try successively shorter standing prefixes. The usual
        # admission path checks the complete line, heading, citation and confirmation note.
        if why in (OVER_BUDGET, PACKET_FULL) and not anchors:
            for cut in standing_cuts(q, m, standing):
                prefix = p.items[:cut]
                trial = replace(p, items=prefix, text=render(prefix), _ids={it.id for it in prefix})
                if not trial._add(m, SECTION_DIRECT, ROLE_DIRECT, DIRECT_HIT):
                    trial.dropped.extend(_drop(pin, ROLE_CORE, why) for pin in standing[cut:])
                    p, why = trial, ""
                    break
        if why:
            p.dropped.append(_drop(m, ROLE_DIRECT, why))
        else:
            anchors.append(m)

    if not p.full and store.w.entity_hop > 0 and opts.linked:
        for anchor in anchors[:3]:
            linked = False
            for peer in store.unique_peers(anchor, shadowed_user_keys=shadowed_user_keys):
                why = gate_reason(peer) or p._add(peer, SECTION_LINKED, ROLE_LINKED, LINKED_PEER, via=anchor.id)
                if why:
                    p.dropped.append(_drop(peer, ROLE_LINKED, why, via=anchor.id))
                    continue
                anchors.append(peer)
                linked = True
                break
            if linked:
                break

    # Typed relations are a view over their evidence rows. An intent match admits the evidence
    # itself through the ordinary rendering path; no relation text is copied into the packet.
    predicates = intent_predicates(q)
    if not p.full and predicates:
        for peer, _relation in store.relation_evidence(scopes, predicates, inherit=p.inherit,
                                                       limit=RELATION_SCAN, shadowed_user_keys=shadowed_user_keys):
            why = gate_reason(peer) or p._add(peer, SECTION_LINKED, ROLE_LINKED, LINKED_RELATION)
            if why:
                p.dropped.append(_drop(peer, ROLE_LINKED, why))
            else:
                anchors.append(peer)

    p.limit += kept
    episode_stage = ""  # why the episode stage did not run, if it did not
    if p.full:
        episode_stage = PACKET_FULL
    elif not opts.episodes or not p.episode_scope:
        episode_stage = EPISODES_OFF
    else:
        episodes = store.recall(q, scope=[p.episode_scope], inherit=False, kinds=["episode"], k=EPISODE_SCAN,
                                touch=False, expand_entities=False)
        # A reply (recall's ``_context_of`` marker) is emitted right after its question; a reply
        # whose question is not in the results keeps its place and is judged on its own words.
        replies: dict[str, list[Memory]] = {}
        ordinary: list[Memory] = []
        ids_in_list = {m.id for m in episodes}
        for m in episodes:
            via = getattr(m, "_context_of", None)
            if via is not None and via in ids_in_list:
                replies.setdefault(via, []).append(m)
            else:
                ordinary.append(m)
        ordered = [e for m in ordinary for e in (m, *replies.get(m.id, ()))]
        # Deduplicate against all accepted facts, including a linked fact.
        known = [" ".join(m.content.casefold().split()).removeprefix("user: ") for m in anchors]
        from . import hermes_preferences
        hidden = hermes_preferences.historical(store, episodes)
        stale_check = _stale.Checker(store, scopes, inherit=p.inherit, shadowed_user_keys=shadowed_user_keys)
        accepted = 0
        for m in ordered:
            via = getattr(m, "_context_of", None)
            # A sentence stating a value a keyed fact has since replaced is never shown as
            # current: the excerpt is left out when nothing else in it matters, otherwise
            # rendered with that sentence omitted. The stored row is unchanged.
            gate = gate_reason(m)
            if not gate and hidden:
                excerpt = hermes_preferences.current_excerpt(m, hidden)
                if not excerpt:
                    p.dropped.append(_drop(m, ROLE_EPISODE, STALE, preview=False))
                    continue
                if excerpt != m.content:
                    m = replace(m, content=excerpt)
            verdict = None if gate else stale_check(m)
            detail = verdict.note() if verdict else ""
            if verdict and verdict.whole:
                p.dropped.append(_drop(m, ROLE_EPISODE, STALE, via=verdict.spans[0].fact_id, preview=False,
                                       detail=detail))
                continue
            shown = replace(m, content=verdict.redacted) if verdict else m
            body = " ".join(shown.content.casefold().split())
            if via is not None and via in p._ids:
                why = (gate
                       or (REPEATS_FACT if any(k and k in body for k in known) else "")
                       or (EPISODE_CAP if accepted >= MAX_EPISODES else "")
                       or p._add(shown, SECTION_EPISODE, ROLE_EPISODE, REPLY, via=via, cite_via=False,
                                 detail=detail))
                if why:
                    p.dropped.append(_drop(shown, ROLE_EPISODE, why, via=via, detail=detail))
                else:
                    accepted += 1
            else:
                why = (gate or _relevance_with_terms(query_terms, shown.content, floor=max(0.3, floor), score=m.score)
                       or (REPEATS_FACT if any(k and k in body for k in known) else "")
                       or (EPISODE_CAP if accepted >= MAX_EPISODES else "")
                       or p._add(shown, SECTION_EPISODE, ROLE_EPISODE, EPISODE, detail=detail))
                if why:
                    p.dropped.append(_drop(shown, ROLE_EPISODE, why, detail=detail))
                else:
                    accepted += 1

    if opts.explain:
        _explain_misses(store, p, episode_stage, shadowed_user_keys, support)
    if not p._ids:
        p.empty_reason = _empty_reason(p)
        p.text = ""
    return p


def _empty_reason(p: Packet) -> str:
    """Why a packet that was looked up holds no memories: no distinctive word in the question,
    else the first reason a direct fact or an episode was left out, else nothing matched."""
    if not distinctive_terms(p.query):
        return NO_ANCHOR
    stages = (ROLE_DIRECT, ROLE_EPISODE)
    first = next((d.reason for s in stages for d in p.dropped if d.stage == s), "")
    return first or NO_MATCH


def _explain_misses(store, p: Packet, episode_stage: str, shadowed_user_keys: Sequence[str],
                    support: Callable[[str], bool | None]) -> None:
    """Add the rows the word index matches that recall did not return, with the reason.
    Read-only. Content of forgotten or out-of-scope rows is never shown."""
    seen = set(p._ids) | {d.id for d in p.dropped}
    allowed = ({s for scope in p.scopes for s in scope_chain(scope)} if p.inherit else set(p.scopes))
    now = p._now
    for m in store.lexical_matches(p.query, limit=50):
        if m.id in seen:
            continue
        seen.add(m.id)
        episode = m.kind == "episode"
        if m.deleted_at is not None:
            reason = FORGOTTEN
        elif m.scope not in allowed or (episode and m.scope != p.episode_scope):
            reason = OUT_OF_SCOPE
        elif m.superseded_by:
            reason = SUPERSEDED
        elif m.expires_at is not None and m.expires_at <= now:
            reason = EXPIRED
        elif support(m.id) is False:
            reason = NEEDS_RECHECK
        elif _prov.is_candidate(m.kind):
            reason = CANDIDATE
        elif m.scope == "user" and m.key in shadowed_user_keys:
            reason = SHADOWED
        elif episode and episode_stage:
            reason = episode_stage
        else:
            reason = RANK_CUTOFF
        p.dropped.append(_drop(m, "index", reason, preview=reason not in (FORGOTTEN, OUT_OF_SCOPE)))


# -- explanation ----------------------------------------------------------------------------

def injected_note(item: PacketItem) -> str:
    """One line for a receipt: why this item was injected."""
    note = describe(item.reason)
    if item.via:
        note += f" (reply to {item.via})" if item.reason == REPLY else f" (linked from {item.via})"
    if item.detail:
        note += f"; {item.detail}"
    return note


def explain_text(p: Packet) -> str:
    """Human-readable account of a packet: what is in, what is out and why, then the text."""
    scopes = ", ".join(p.scopes) or "(none)"
    lines = [f"query: {p.query or '(not looked up)'}",
             f"scopes: {scopes} (past conversation only from {p.episode_scope or '-'})",
             f"memories: {len(p.memories)} of {p.limit} · estimated tokens: {p.tokens} of {p.budget}"]
    lines.append("")
    lines.append("included:" if p.items else "included: nothing")
    for n, it in enumerate(p.items, 1):
        bits = [f"{_rendering.prompt_label(it.kind)} · {_rendering.prompt_label(it.scope)}",
                f"{it.tokens} tok"]
        if it.score is not None:
            bits.append(f"score {it.score:.3f}")
        if it.via:
            bits.append(f"via {_rendering.prompt_label(it.via)}")
        lines.append(f"  {n}. {it.reason:<12} {_rendering.prompt_label(it.id)}  " + " · ".join(bits))
        if it.detail:
            lines.append(f"      {it.detail}")
    if p.dropped:
        lines.append("left out:")
        for d in p.dropped:
            bits = [f"{_rendering.prompt_label(d.kind)} · {_rendering.prompt_label(d.scope)}", d.stage]
            if d.score is not None:
                bits.append(f"score {d.score:.3f}")
            if d.via:
                bits.append(f"via {_rendering.prompt_label(d.via)}")
            lines.append(f"  - {d.reason:<12} {_rendering.prompt_label(d.id)}  " + " · ".join(bits))
            if d.preview:
                lines.append(f"      {d.preview}")
            if d.detail:
                lines.append(f"      {d.detail}")
    if p.empty_reason:
        lines.append(f"no memories: {p.empty_reason} ({describe(p.empty_reason)})")
    lines.append("")
    lines.append("injected text:" if p.text else "injected text: (empty)")
    if p.text:
        lines.append(p.text)
    return "\n".join(lines)
