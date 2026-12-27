"""Opt-in C++ journal for branching agent work. One trusted project per file."""
from __future__ import annotations

from collections.abc import Sequence
from operator import index as whole
from os import PathLike, fsdecode
from os.path import abspath
from typing import NamedTuple
from uuid import uuid4

from ._mmap_native import AgentEngine, AgentEntry as Entry, AgentModel, AgentRecord as Record
from ._mmap_native import AgentResult as Result, AgentStatus as Status, AgentSuggestion as Suggestion
from ._mmap_native import AgentPassage as Passage
from ._mmap_native import AgentTimeline as Timeline, AgentEvent as Event, AgentInterval as Interval
from ._mmap_native import AgentResolution as Resolution, AgentStep as Step, AgentReport as Report
from ._mmap_native import AgentRelationBatch as RelationBatch
from .embed import Embedder

__all__ = ["AgentStore", "Entry", "Excerpt", "Record", "Result", "Status", "Suggestion", "Passage", "Timeline", "Event", "Interval",
           "Resolution", "Step", "Report", "RelationBatch"]



class Excerpt(NamedTuple):
    key: str
    id: int
    text: str
    whole: bool  # False when the assistant's words were left out.


class AgentStore:
    """Request IDs are unique across this file. Retry with exactly the same arguments."""

    def __init__(self, path: str | PathLike[str], *, branch: str = "main", embedder: Embedder | None = None,
                 reader: AgentModel | None = None):
        path = fsdecode(path)
        if not path.endswith(".agent") or "\0" in path:
            raise ValueError("use a separate .agent journal")
        self._path = abspath(path)
        self._embedder = embedder
        self._model = embedder.name if embedder is not None else ""
        if embedder is not None and not self._model:
            raise ValueError("a named embedding model is required")
        if reader is not None and not reader.reads:
            raise ValueError("the reader must be a model that scores passages")
        self._reader = reader
        self.branch = branch
        self._engine = AgentEngine(self._path)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._engine = None

    def _open(self):
        if self._engine is None:
            raise RuntimeError("store closed")
        return self._engine

    def compact(self, *, keep_revisions: int) -> int:
        """Atomically replace this journal, expiring old revisions. Reopen other handles."""
        if type(keep_revisions) is not int or keep_revisions < 1:
            raise ValueError("retain at least one revision")
        cutoff = self._open().compact(keep_revisions)
        if cutoff:
            self._engine = AgentEngine(self._path)
        return cutoff

    def checkpoint(self) -> int:
        """Append index segments for new records only. Return the number indexed."""
        return self._open().checkpoint()

    def index(self) -> bool:
        """Write the derived open index now. Opening does this on its own when enough has changed.
        False means the folder refused the file, which costs open time and nothing else."""
        return self._open().index()

    def verify(self) -> None:
        """Replay and check every byte of the journal, ignoring the open index. Raises on damage."""
        self._open().verify()

    def get(self, key: str, *, at: int = 0) -> Record:
        """ID zero means absent, erased or invalidated. Revision zero selects the latest view."""
        return self._open().get(self.branch, key, at)

    def by_id(self, record_id: int) -> Record | None:
        """Look up a public ID only if it is currently live on this branch."""
        if type(record_id) is not int:
            raise ValueError("expected a record ID")
        if not 0 < record_id < 2**31:
            return None
        return self._open().by_id(self.branch, record_id)

    def find_exact(self, prefix: str, text: str) -> tuple[int, Record | None]:
        """Branch revision and newest live record with this key prefix and exact body."""
        return self._open().find_exact(self.branch, prefix, text)

    def browse(self, *, limit: int = 50, offset: int = 0) -> tuple[list[Record], int]:
        """Page through live records by descending ID. The total uses the same branch snapshot."""
        if any(type(n) is not int or not 0 <= n < 2**64 for n in (limit, offset)):
            raise ValueError("expected a nonnegative limit and offset")
        return self._open().browse(self.branch, limit, offset)

    def history(self, key: str, *, limit: int = 50) -> list[Record]:
        """Newest retained versions first, starting no earlier than this branch's initial view.

        Erased or invalidated keys retain their last history until reused.
        Reusing a key starts a new history, even when merged from a fork.
        For earlier lifetimes use get(key, at=revision) on retained revisions.
        """
        if type(limit) is not int or not 0 <= limit < 2**64:
            raise ValueError("expected a nonnegative limit")
        return self._open().history(self.branch, key, limit)

    def replace(self, key: str, text: str | None, *, expected_id: int,
                expected_head: int | None = None, match: tuple[str, str, int] | None = None) -> int:
        """Trusted edit or erase (None) if the visible ID still matches. Zero means absent.

        Pass a branch revision to also guard a prior lookup across multiple keys.
        For a find_exact lookup, pass its revision and (prefix, text, found ID
        or zero) to allow later commits only if the lookup result still holds.
        Returns the new record ID or zero after erasure. A conflict raises ValueError.
        """
        if type(expected_id) is not int or not 0 <= expected_id < 2**31:
            raise ValueError("expected a nonnegative record ID")
        if expected_head is not None and (type(expected_head) is not int or not 0 <= expected_head < 2**64):
            raise ValueError("expected a nonnegative branch revision")
        if text is not None and (not isinstance(text, str) or not text.strip()):
            raise ValueError("expected nonempty text or None")
        db = self._open()
        entry = Entry(key, text or "", erase=text is None)
        if self._embedder is not None:
            entry, = self._embed_entries([entry])
        return db.replace("replace/" + uuid4().hex, self.branch, self._model, entry, expected_id, expected_head, match)

    def resolve(self, scope: str, subject: str, relations: Sequence[str], *, at: int = 0) -> Resolution:
        """Follow declared relations at one revision. Every named source must agree.

        Create each declaration with Entry.relation(scope, subject, relation, source_keys).
        A missing or conflicting hop has no value or publishable inputs. A successful
        proof includes the declaration IDs so changes to membership invalidate its users.
        This preview does not observe keys or advance a session receipt.
        """
        if not isinstance(relations, Sequence) or isinstance(relations, (str, bytes)):
            raise TypeError("pass an ordered sequence of relations")
        return self._open().resolve(self.branch, scope, subject, relations, at)

    def resolve_many(self, scope: str, subjects: Sequence[str], relations: Sequence[str], *,
                     at: int = 0) -> RelationBatch:
        """Track a fixed list of subjects at one revision. Initially every answer is new.

        Both .answers and .changes return {subject: (status, value)}. These are
        previews. For proof IDs call resolve on the same path at batch.revision.
        """
        if any(not isinstance(items, Sequence) or isinstance(items, (str, bytes)) for items in (subjects, relations)):
            raise TypeError("pass ordered sequences of subjects and relations")
        return self._open().resolve_many(self.branch, scope, subjects, relations, at)

    def refresh(self, prior: RelationBatch, *, at: int = 0) -> RelationBatch:
        """Recheck changed evidence on the same open branch, leaving prior intact.

        Changes include equal answers with new evidence and newly available
        records. Only endpoints count. Rebuild after compaction or reopening.
        """
        return self._open().refresh(self.branch, prior, at)

    def interval(self, start_key: str, end_key: str, *, at: int = 0) -> Interval:
        """Signed calendar days from one live event key to another in the same view.

        Each record needs a YYYY-MM-DD first line. A negative result means
        the end happened before the start. Missing or invalid events raise.
        """
        return self._open().interval(self.branch, start_key, end_key, at)

    def timeline(self, scope: str, *, start: str = "", end: str = "", at: int = 0,
                 since: int | None = None) -> Timeline:
        """Count all live keys below scope/ with a YYYY-MM-DD first line.

        start is inclusive and end exclusive. days measures the span from
        first to last event. Pass a retained revision as since to compare
        membership and corrections. Lists above 20 are None, never partial.
        """
        if since is not None and (type(since) is not int or not 0 < since < 2**63):
            raise ValueError("expected a positive comparison revision")
        return self._open().timeline(self.branch, scope, start, end, at, since or 0)

    def conversation(self, query: str, *, k: int = 10, budget: int = 4096, at: int = 0,
                     speaker_first: bool = False) -> list[Passage]:
        """Preview related user and assistant turns, without an encoder or receipt.

        Use session/0, session/1, ... keys with user: and assistant: prefixes.
        speaker_first prioritizes the speaker inferred from English pronouns.
        It may hide a reply. The byte limit covers excerpt text. Read source
        keys before relying on them for a write.
        """
        if not isinstance(query, str) or not query.strip() or type(k) is not int or type(budget) is not int:
            raise ValueError("expected a question and integer limits")
        if not 1 <= k <= 20 or not 1 <= budget <= 4096:
            raise ValueError("use 1 to 20 results and 1 to 4096 bytes")
        if type(speaker_first) is not bool:
            raise ValueError("speaker_first must be a boolean")
        return self._open().conversation(self.branch, query, k, budget, at, speaker_first)

    def search(self, text: str = "", *, vector: Sequence[float] = (), k: int = 5, at: int = 0,
               expanded: bool = False, prefer_key: bool = False) -> list[Record]:
        """Optionally put a visible exact key first, with the remaining slots ranked by content."""
        return self._open().search(self.branch, text, vector, k, at, expanded, "", prefer_key)

    def passages(self, query: str, *, k: int = 5, budget: int = 4096, at: int = 0,
                 prefer_complete: bool = False) -> list[Passage]:
        """Verbatim excerpts. Budget, offset and source_bytes count UTF-8 bytes.

        prefer_complete keeps the top match and every record that fits. A
        clipped secondary match may yield to a whole record covering the same
        query stems. Leave this off when looking for keys to read in full.
        """
        if not query.strip() or type(k) is not int or type(budget) is not int or min(k, budget) < 0:
            raise ValueError("expected a query and nonnegative integer limits")
        if type(prefer_complete) is not bool:
            raise ValueError("prefer_complete must be a boolean")
        return self._open().passages(self.branch, query, k, budget, at, prefer_complete)

    def recall(self, query: str, *, k: int = 5, at: int = 0) -> list[Record]:
        """Rank by words, plus meaning with an embedder, plus a close read of the best 20 with a reader.
        Keys that differ only in a final number, such as chat/7:12 and chat/7:13, form a thread.
        Live neighbors in it inform each other."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("recall needs a non-empty text query")
        try:
            k, at = whole(k), whole(at)
        except TypeError:
            raise ValueError("k and at must be whole numbers") from None
        query.encode()  # A lone surrogate raises a ValueError here, not a TypeError in the binding.
        if not 0 <= k < 2**64 or not 0 <= at < 2**64:
            raise ValueError("k and at must not be negative or oversized")
        db = self._open()
        if self._embedder is None and self._reader is None:
            return self.search(query, k=k, at=at, expanded=True)
        # A model that cannot read the question would shuffle good word matches.
        understands = getattr(self._embedder, "understands", None)
        reader = self._reader if self._reader is not None and self._reader.understands(query) else None
        vector = ()
        if self._embedder is not None and (understands is None or understands(query)):
            encode = getattr(self._embedder, "embed_query", self._embedder.embed)
            vectors = encode([query])
            try:
                if len(vectors) != 1 or not len(vectors[0]):
                    raise ValueError("invalid query embedding")
                vector = [float(n) for n in vectors[0]]
            except (TypeError, OverflowError, LookupError):
                raise ValueError("invalid query embedding") from None
        return db.recall(self.branch, query, vector, k, at, self._model, reader)

    def context(self, query: str, *, full: int = 10, wide: int = 60, at: int = 0,
                limit: int | None = None) -> list[Excerpt]:
        """Text for a model to answer from, best first: the first `full` results whole, then only the
        user's words from the rest of the best `wide`. Chat records read "user: ...\\nassistant: ...".
        Later records that open with "assistant: " are left out. Text without those labels stays whole.
        It stops before the first piece that would take the total past `limit` UTF-8 bytes."""
        try:
            full, wide = whole(full), whole(wide)
            left = None if limit is None else whole(limit)
        except TypeError:
            raise ValueError("full, wide and limit must be whole numbers") from None
        if not 0 <= full <= wide:
            raise ValueError("full must be from 0 to wide")
        if left is not None and left < 0:
            raise ValueError("limit must not be negative")
        out = []
        # recall weighs more candidates when asked for more. The measured setting asks for 100.
        for rank, r in enumerate(self.recall(query, k=max(wide, 100) if wide else 0, at=at)[:wide]):
            text = r.text
            if rank >= full:
                if text.startswith("assistant: "):
                    continue
                if text.startswith("user: "):
                    text = text.split("\nassistant: ", 1)[0]
            if left is not None:
                left -= len(text.encode())
                if left < 0:
                    break
            out.append(Excerpt(r.key, r.id, text, text == r.text))
        return out

    def _save(self, op, request, session, receipt, entries):
        db = self._open()
        args = (op, request, self.branch, session, self._model, receipt)
        if self._embedder is None:
            return db.commit(*args, entries)
        entries = list(entries)
        if any(e.has_vector for e in entries):
            raise ValueError("use text entries with the configured encoder")
        prior = db.prior(*args, entries)
        if prior is not None:
            return prior
        return db.commit(*args, self._embed_entries(entries))

    def _embed_entries(self, entries):
        texts = [e.text for e in entries if not e.erase]
        batch = self._embedder.embed(texts) if texts else []
        if len(batch) != len(texts) or any(not len(v) for v in batch):
            raise ValueError("incomplete embedding response")
        vectors = iter(batch)
        return [e if e.erase else Entry(e.key, e.text, e.inputs, next(vectors)) for e in entries]

    def write(self, request: str, entries: Sequence[Entry]) -> Result:
        """Unconditional atomic import or trusted edit. Agents should use publish."""
        return self._save("write", request, "", 0, entries)

    def fork(self, request: str, child: str) -> Result:
        return self._open().commit("fork", request, self.branch, "", child, 0, [])

    def merge(self, request: str, child: str) -> Result:
        """Atomically publish a direct child's edits and seal that child."""
        return self._open().commit("merge", request, self.branch, "", child, 0, [])

    def sync(self, session: str) -> Status:
        """Unacknowledged corrections, including keys previously observed as absent."""
        return self._open().status(self.branch, session)

    def observe(self, request: str, session: str, keys: Sequence[str], *, version: int) -> Result:
        """Pass max(sync.head, sync.receipt). Read the keys at the returned revision."""
        return self._open().commit("observe", request, self.branch, session, "", version,
                                   [Entry(key) for key in keys])

    def work(self, request: str, session: str, keys: Sequence[str], *, version: int) -> Result:
        """Read distinct live keys together and remember this working set until compaction expires it."""
        if isinstance(keys, (str, bytes)):
            raise TypeError("pass a sequence of keys")
        return self._open().commit("work", request, self.branch, session, "", version,
                                   [Entry(key) for key in keys])

    def suggest(self, key: str, *, k: int = 5, at: int = 0) -> list[Suggestion]:
        """Predict companion keys from work history. Read them before using them as evidence."""
        return self._open().suggest(self.branch, key, k, at)

    def acknowledge(self, request: str, session: str, *, version: int) -> Result:
        """Accept the exact corrections shown by sync. Reconsider pending writes afterwards."""
        return self._open().commit("ack", request, self.branch, session, "", version, [])

    def publish(self, request: str, session: str, entries: Sequence[Entry], *, receipt: int) -> Result:
        """Write against a durable read receipt, including the observed destination."""
        return self._save("publish", request, session, receipt, entries)
