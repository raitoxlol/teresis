"""A disposable field guide project for trying Studio without opening a real store."""

import time

from . import provenance
from .store import MemoryStore

_SCOPE = "project/atlas"


def open_demo() -> MemoryStore:
    now = time.time()
    store = MemoryStore(":memory:", embedder=None, reranker=None)

    def save(text, days_ago, *, conflicts_with=None, **options):
        store.clock = lambda: now - days_ago * 86400
        meta = {"origin": provenance.USER_TOOL, "trust": "human"}
        if conflicts_with:
            meta["conflicts_with"] = [conflicts_with]
        return store.remember(text, scope=_SCOPE, meta=meta, **options).id

    try:
        save("Use sentence case for headings in the field guide.", 5, kind="preference", key="headings", pinned=True)
        save("We meet at North Pier at 9 am on Friday.", 5, kind="event", key="meeting")
        booth = save("The ferry terminal has a blue ticket booth by the entrance.", 4.5)
        save("The trail map needs an offline edition for the ferry.", 4, kind="decision", key="offline")
        save("The ferry terminal has a green ticket booth by the entrance.", 3, conflicts_with=booth)
        store.project(_SCOPE).checkpoint("before-fieldwork")
        save("We meet at North Pier at 10 am on Saturday.", 0.5, kind="event", key="meeting", pinned=True)
        save("Mika will bring printed maps for the walking tour.", 0.4)
        save("The last ferry back to the mainland leaves at 6 pm.", 0.3)
        store.clock = time.time
        store.remember("Mika prefers the upper deck on the ferry.", scope=_SCOPE, kind="candidate", ttl_days=10,
                       source="hermes:auto-extract", meta={"origin": "auto-candidate", "trust": "untrusted",
                                                           "candidate_kind": "preference"})
        store.remember("The bike route runs along Westlake.", scope="project/westlake")
        store.set_block("style", "Use short sentences and metric distances.", scope="user")
        return store
    except BaseException:
        store.close()
        raise
