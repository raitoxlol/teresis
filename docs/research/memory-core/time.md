# When an old message arrives after a correction

**A replay can undo a user's correction.** At Teresis revision `a9eb446`, I gave the Hermes provider two explicit preferences for the same Atlas line limit. The first said 70 characters and the second said 80. Replaying the first message brought 70 back as the active preference. Two episodes produced three versions of the preference. Reversing delivery order also made 70 current.

This is a memory problem a user can hit without ever creating a goal. It gives us a simple acceptance test. After reconnecting another agent to the same authorized project and profile, all three deliveries should yield the same current preference.

## What I ran

The local probe uses a fresh directory per order, a single named session, two stable host message IDs and times an hour apart. It enables capture and extraction explicitly. Both flags default to false in the [provider class](../../../src/teresis/hermes.py). This exercises the provider directly with synthetic host messages. It makes no inference requests and does not use a running Hermes server.

| Order seen by the adapter | Episode rows | Preference versions | Current preference in prefetch |
| --- | ---: | ---: | --- |
| Earlier, later | 2 | 2 | 80 |
| Later, earlier | 2 | 2 | 70 |
| Earlier, later, replay earlier | 2 | 3 | 70 |

These are **baseline** observations, recorded before subsequent fixes. In every order the other value also appeared as prior dialogue. A correct stored value alone cannot tell us whether the next model will follow it. Check the actual prompt.

**After the change.** All three orders yield only 80 in prefetch. Each retains two captured episodes. The late arrival in the second order creates no extra preference version. A retry in the third order creates no extra version either. The [automated cases](../../../tests/test_preference_switch.py) also cover restatement, deletion, interrupted extraction, a second database connection and revoked access.

Run this from the repository root with `PYTHONPATH=src python3`. For the original behavior, use a checkout of `a9eb446`.

```python
from tempfile import TemporaryDirectory
from teresis.hermes import TeresisMemoryProvider

for order in ((1, 2), (2, 1), (1, 2, 1)):
    with TemporaryDirectory() as home:
        p = TeresisMemoryProvider(dict(
            db_path=home + "/memory.db", scope="project/atlas",
            capture_turns=True, auto_extract=True,
        ))
        p.initialize("demo", hermes_home=home)
        try:
            for i in order:
                msg = f"Remember that I prefer a line limit of {60+i*10} characters for all Atlas documents."
                event = dict(role="user", content=msg, message_uid=f"u{i}",
                             timestamp=1700000000+i*3600)
                p.sync_turn(msg, "", messages=[event], turn_origin="human")
            print(order, dict(p._store._conn.execute(
                "SELECT kind, count(*) FROM memories GROUP BY kind")))
            print(p.prefetch("What is my preferred character line limit for Atlas documents?"))
        finally:
            p.shutdown()
```

At that revision, [Hermes capture and extraction](../../../src/teresis/hermes.py) followed different paths. `_capture_episode` kept a stable capture ID and an observation time. `sync_turn` allowed extraction after a duplicate delivery. `_store_explicit` passed session and trust metadata to `_write_or_skip` without the original observation time or capture identity. In this numeric example the new arrival revised the previous preference. The [store's version history](../../../src/teresis/store.py) correctly recorded that write. Sorting the resulting rows at read time would leave the underlying mistake intact.

## Graphiti keeps separate clocks and separate sources

I reviewed Zep's [Graphiti source at `2ea89a2`](https://github.com/getzep/graphiti/tree/2ea89a21dff706607abe6f35b64d4c6271c0af5b) and its tests. This describes the open-source repository. Hosted Zep deployments and their deletion guarantees were outside this review.

1. **Date the assertion.** An [entity edge](https://github.com/getzep/graphiti/blob/2ea89a21dff706607abe6f35b64d4c6271c0af5b/graphiti_core/edges.py#L76-L101) records the interval when a statement holds, the time the graph recorded it and the time the graph expired it. Consider a Monday message saying a review is scheduled for Friday. A Tuesday message can move the review to Thursday. Friday describes the plan. Monday tells us when the user made it. Graphiti includes [a rule for future plans and soft deadlines](https://github.com/getzep/graphiti/blob/2ea89a21dff706607abe6f35b64d4c6271c0af5b/graphiti_core/utils/maintenance/temporal_edge_utils.py#L39-L71) with [tests for scheduled and completed events](https://github.com/getzep/graphiti/blob/2ea89a21dff706607abe6f35b64d4c6271c0af5b/tests/utils/maintenance/test_temporal_edge_utils.py#L37-L95). The rule uses language patterns, so extending it to arbitrary phrasing would need more evidence.
2. **Identify what actually conflicts.** Graphiti [checks matching endpoints and normalized text first](https://github.com/getzep/graphiti/blob/2ea89a21dff706607abe6f35b64d4c6271c0af5b/graphiti_core/utils/maintenance/edge_operations.py#L929-L988). Other candidates can go to a model as two lists with different purposes. A fact may contradict an earlier fact even when its target changed. The [new-pair test](https://github.com/getzep/graphiti/blob/2ea89a21dff706607abe6f35b64d4c6271c0af5b/tests/utils/maintenance/test_edge_dedup_scenarios.py#L268-L275) catches loss of the old employer when a person changes jobs. For Teresis, finding a plausible earlier claim should remain separate from deciding whether the incoming evidence can replace it.
3. **Handle reverse arrival.** Given dated contradictory candidates, [the temporal comparison](https://github.com/getzep/graphiti/blob/2ea89a21dff706607abe6f35b64d4c6271c0af5b/graphiti_core/utils/maintenance/edge_operations.py#L771-L839) can close the incoming older edge at the first later start. It skips intervals that already ended by the other's start. Equal starts and missing starts do not establish strict precedence in these branches. This logic runs [after candidate selection](https://github.com/getzep/graphiti/blob/2ea89a21dff706607abe6f35b64d4c6271c0af5b/graphiti_core/utils/maintenance/edge_operations.py#L649-L661). It cannot repair a missed contradiction or a bad extracted date.
4. **Preserve independent evidence.** A duplicate can [add episode IDs to an existing fact](https://github.com/getzep/graphiti/blob/2ea89a21dff706607abe6f35b64d4c6271c0af5b/graphiti_core/utils/maintenance/edge_operations.py#L1101-L1135). [Removing an episode](https://github.com/getzep/graphiti/blob/2ea89a21dff706607abe6f35b64d4c6271c0af5b/graphiti_core/graphiti.py#L2353-L2408) strips its support and retains an edge backed by another episode. The [two-deletion test](https://github.com/getzep/graphiti/blob/2ea89a21dff706607abe6f35b64d4c6271c0af5b/tests/test_graphiti_mock.py#L576-L599) checks the surviving source, embedding and eventual removal.
5. **Decide how to fail.** Graphiti [rebuilds a surviving entity's summary in batches](https://github.com/getzep/graphiti/blob/2ea89a21dff706607abe6f35b64d4c6271c0af5b/graphiti_core/graphiti.py#L2410-L2446). A rebuild exception restores the old summary in this code path. [A test checks that outcome](https://github.com/getzep/graphiti/blob/2ea89a21dff706607abe6f35b64d4c6271c0af5b/tests/test_graphiti_mock.py#L991-L1003). In Teresis, a failed rebuild after erasure should leave the derived passage unavailable. A missing sentence is preferable to repeating withdrawn information.

## Hindsight orders statements and invalidates combined conclusions

The former `vectorize-io/hindsight` repository now [redirects to Hindsight](https://github.com/vectorize-io/hindsight). I reviewed [`hindsightai/hindsight` at `0f6f5c6`](https://github.com/hindsightai/hindsight/tree/0f6f5c64c610a8e04bb2248c53fc28e038eb5f15), focusing on the SQL-backed consolidation path. I read upstream test code, including tests that require a model. I did not run either provider's suite or measure hosted behavior.

1. **Compare dates in code.** Hindsight [sorts statements at full precision and computes pairwise recency flags](https://github.com/hindsightai/hindsight/blob/0f6f5c64c610a8e04bb2248c53fc28e038eb5f15/hindsight-api-slim/hindsight_api/engine/consolidation/consolidator.py#L4167-L4188). The flags use [statement times rounded to the displayed minute](https://github.com/hindsightai/hindsight/blob/0f6f5c64c610a8e04bb2248c53fc28e038eb5f15/hindsight-api-slim/hindsight_api/engine/consolidation/consolidator.py#L1708-L1723). This avoids treating an appointment date as the last time a user spoke. The [unit test](https://github.com/hindsightai/hindsight/blob/0f6f5c64c610a8e04bb2248c53fc28e038eb5f15/hindsight-api-slim/tests/test_consolidation_recency_prompt_5938.py#L21-L47) checks the marker and precision. A separate [model-backed test](https://github.com/hindsightai/hindsight/blob/0f6f5c64c610a8e04bb2248c53fc28e038eb5f15/hindsight-api-slim/tests/test_consolidation_same_day_amendment_5938.py#L41-L78) delivers an older billing rule after its amendment. These are distinct levels of evidence. Only the latter asks whether the combined text actually states the right rule.
2. **Constrain what a response may overwrite.** In the [batch response handler](https://github.com/hindsightai/hindsight/blob/0f6f5c64c610a8e04bb2248c53fc28e038eb5f15/hindsight-api-slim/hindsight_api/engine/consolidation/consolidator.py#L1109-L1145), a repeat preserves the existing text. When a matched observation is later than the incoming fact, the handler can preserve the current text and attach earlier history. The path that adds a history note also suppresses a separate creation for that fact. This still relies on the system having matched the right observation. A useful Teresis shortcut is to compare trusted times only once its ordinary correction logic has identified one precise target.
3. **Separate coverage from recency.** [Merging temporal bounds](https://github.com/hindsightai/hindsight/blob/0f6f5c64c610a8e04bb2248c53fc28e038eb5f15/hindsight-api-slim/hindsight_api/engine/consolidation/consolidator.py#L283-L289) takes the earlier start, later end and latest mention. The [bounds tests](https://github.com/hindsightai/hindsight/blob/0f6f5c64c610a8e04bb2248c53fc28e038eb5f15/hindsight-api-slim/tests/test_consolidation_temporal_merge.py#L406-L429) cover the aggregation. A range over several pieces of evidence does not establish uninterrupted truth between them. Keep corrections individually addressable when a value changes twice.
4. **Invalidate a sentence that combined sources.** The [PostgreSQL write path](https://github.com/hindsightai/hindsight/blob/0f6f5c64c610a8e04bb2248c53fc28e038eb5f15/hindsight-api-slim/hindsight_api/engine/memories/pg/writes.py#L297-L374) finds observations referring to removed source IDs, deletes the affected observations and their snapshots, and makes the remaining source facts eligible for another consolidation pass. The [deletion tests](https://github.com/hindsightai/hindsight/blob/0f6f5c64c610a8e04bb2248c53fc28e038eb5f15/hindsight-api-slim/tests/test_observation_invalidation.py#L175-L222) check removal and the reset of the surviving source separately. This is appropriate when the deleted source supplied even one detail in a summary.
5. **Check again before publishing.** Hindsight [distinguishes missing inputs from edits made during processing](https://github.com/hindsightai/hindsight/blob/0f6f5c64c610a8e04bb2248c53fc28e038eb5f15/hindsight-api-slim/hindsight_api/engine/consolidation/consolidator.py#L716-L761). A changed input can [discard a whole prepared response and its completion markers](https://github.com/hindsightai/hindsight/blob/0f6f5c64c610a8e04bb2248c53fc28e038eb5f15/hindsight-api-slim/hindsight_api/engine/consolidation/consolidator.py#L3305-L3319). The [retagging test](https://github.com/hindsightai/hindsight/blob/0f6f5c64c610a8e04bb2248c53fc28e038eb5f15/hindsight-api-slim/tests/test_observation_invalidation.py#L1545-L1588) checks the retry and new tags. It explicitly skips a different storage backend. Teresis can do a short final comparison of IDs and revisions inside a SQLite write transaction. The model or expensive computation can run outside it.

## The smallest useful Teresis change

Use the [existing source identifiers](../../../src/teresis/hermes_capture.py), [claim comparisons](../../../src/teresis/claims.py), [revision checks](../../../src/teresis/reference_check.py) and [ordinary version chain](../../../src/teresis/store.py). The user need only state the correction naturally. The following rules are recommendations.

| Input | Desired result |
| --- | --- |
| Retried delivery of the same source | Process each extracted claim once. Keep recovery possible if the process died between recording the episode and extracting the claim. A blanket skip on duplicate episodes could lose that work. |
| Earlier statement about the same unambiguous preference | Retain permitted historical evidence. Keep the later preference current. Compare validated host times. Never promote a date parsed from prose into an ordering authority. |
| Two independent messages restate the same fact | One current fact may cite both. A retry of either contributes zero new support. If one is removed, require the other to independently support the whole statement. |
| A rule includes an exception supplied by a separate source | Deleting or losing access to either contributing source withdraws the combined text immediately. Rebuild only from eligible evidence. |
| Equal or absent timestamps, multiple plausible targets, or clocks from unrelated hosts | Leave precedence unresolved unless an explicit correction targets a known version. Avoid replacing one value solely because it arrived later through an import. |
| A preference for the web guide plus a separate print preference | Keep both contexts distinct. A similar phrase or number alone does not make them the same claim. |
| A downstream summary finishes after a correction, expiry or grant change | Recheck the exact source revisions, visibility and current support before publication and at delivery. Suppress obsolete output on any failed check. |
| A historical query asks what the assistant knew last week | Use the existing storage-time `as_of` semantics. An older statement imported today should never appear in a snapshot taken before its arrival. |

Start with the three replay orders above. Then add deletion, crash recovery and independently stated exceptions. Measure active preference correctness, stale alternatives in the actual prompt, duplicate evidence counts, and warm p95 for the same inputs. Check the second agent under real grants and the profile's configured visibility. A private Hermes preference should stay private even if another client can read its project. The probe establishes a failure in one adapter configuration. It provides no cross-provider accuracy ranking.
