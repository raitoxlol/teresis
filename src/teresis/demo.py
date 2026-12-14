"""A disposable field guide project for trying Studio without opening a real store."""

import time

from . import provenance, sessions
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
        _seed_sessions(store, now)
        return store
    except BaseException:
        store.close()
        raise


def _seed_sessions(store: MemoryStore, now: float) -> None:
    """Three invented conversations about the practice project (no real transcripts are read)."""
    def thread(harness, session_id, days_ago, turns, project="/work/field-guide"):
        base = now - days_ago * 86400
        messages = [{"role": role, "at": base + i * 60, "text": text}
                    for i, (role, text) in enumerate(turns)]
        sessions.record(store, harness=harness, session_id=session_id,
                        path=f"demo/{session_id}", messages=messages, project=project,
                        mtime=base + len(turns) * 60)

    thread("claude-code", "demo-meeting", 6, [
        ("user", "The Friday 9 am ferry meetup clashes with the harbour survey. Can we move it?"),
        ("assistant", "Saturday works. The tide tables give us a calm crossing mid-morning."),
        ("user", "Let's meet at North Pier at 10 am on Saturday then."),
        ("assistant", "Done — the field guide checklist now says Saturday 10 am at North Pier."),
        ("user", "Also remind everyone to bring printed maps for the walking tour."),
        ("assistant", "Added a note: Mika brings the printed maps."),
    ])
    thread("claude-code", "demo-offline-map", 4, [
        ("user", "Phones lose signal on the crossing. What do we do about the trail map?"),
        ("assistant", "An offline edition is safest — one PDF per page size, no network needed."),
        ("user", "Good. Decide it: the trail map needs an offline edition for the ferry."),
        ("assistant", "Recorded the decision: offline edition, letter and A5, ready before fieldwork."),
        ("user", "Use sentence case for the headings while you're in there."),
        ("assistant", "Headings set to sentence case throughout the guide."),
        ("user", "And keep the blue ticket booth in the landmark list."),
        ("assistant", "Kept: ferry terminal, blue ticket booth by the entrance."),
    ])
    thread("codex", "demo-timetable", 2, [
        ("user", "The ferry timetable import dropped the last sailing again."),
        ("assistant", "The CSV lists 6 pm as 18.00 with a dot — the parser skips it."),
        ("user", "Fix the parser to accept both 18.00 and 18:00."),
        ("assistant", "Patched. All sailings import now, including the 6 pm back to the mainland."),
        ("user", "Confirm the last ferry really leaves at 6 pm."),
        ("assistant", "Confirmed — the imported timetable ends with the 6 pm sailing."),
        ("user", "While you're in there, the Sunday service has a gap at noon."),
        ("assistant", "The CSV marks it seasonal — the parser skips rows flagged 'S'."),
        ("user", "The noon sailing runs all summer, so flag handling is wrong."),
        ("assistant", "Fixed: seasonal rows import when today's date is inside the season."),
        ("user", "Re-run the import and count the Sunday sailings."),
        ("assistant", "Nine Sunday sailings now, noon included."),
        ("user", "And the tide glyphs legend at the bottom of the timetable page?"),
        ("assistant", "Rendered: a crescent for the ebb crossings and a full moon for the flood."),
        ("user", "Ship it before the next fieldwork day."),
    ])
