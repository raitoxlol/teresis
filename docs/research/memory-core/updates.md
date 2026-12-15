# When a user changes their mind

An agent remembers whole milk. The user corrects the order to oat milk. A new session should see one current answer, and a history request should explain the change. The user already supplied everything needed for that correction.

## A real Teresis failure

At `ac8df02`, I reopened Hermes on the same disposable database for each turn. Both preferences appeared in the third session's prompt as ordinary current records. Both rows had an empty `superseded_by`. Direct unkeyed `MemoryStore.remember` calls with kind `preference` also returned `created` twice. A separate run with “Actually, use oat milk.” kept only whole milk. The short sentence yielded no extraction candidate. These are two distinct problems.

Run from the checkout root. This explicitly enables extraction, which [defaults to off](../../../src/teresis/hermes.py#L80-L102). No saved transcript, goal, task or model is needed.

```sh
PYTHONPATH=src python3 - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from teresis.hermes import TeresisMemoryProvider

with TemporaryDirectory() as home:
    for i, message in enumerate(("I prefer whole milk in my tea.",
                                 "Actually, I prefer oat milk in my tea.", None)):
        p = TeresisMemoryProvider(dict(db_path=str(Path(home) / "probe.db"),
                                       auto_extract=True, capture_turns=False))
        p.initialize(str(i), platform="cli", hermes_home=home)
        try:
            if message:
                p.sync_turn(message, "OK")
            else:
                print(p.prefetch("Which milk should I put in my tea?"))
        finally:
            p.shutdown()
PY
```

Hermes [routes explicit human preferences to the user scope](../../../src/teresis/hermes.py#L950-L978). At the baseline it [checked near duplicates first](../../../src/teresis/hermes.py#L743-L789). The store [already considers corrections before approximate duplicates](../../../src/teresis/store.py#L722-L738). The general [claim matcher](../../../src/teresis/claims.py#L233-L272) handles polarity, named attributes and value changes in particular sentence structures. A first-person preference with a changed object can slip through. Increasing retrieval depth can surface both versions more reliably while leaving the mistake intact.

**After the change.** The snippet prints only the oat preference. The [Hermes write path](../../../src/teresis/hermes.py#L865-L892) now checks for a [narrow correction](../../../src/teresis/hermes_preferences.py) before falling back to the general matcher. Unkeyed direct store writes and the abbreviated reply still have the limitations above. See the [switch and ambiguity tests](../../../tests/test_preference_switch.py) for the implemented cases.

## Mem0 separates adding, updating and deleting

I read the open-source Python implementation at [50d6f44](https://github.com/mem0ai/mem0/commit/50d6f4435b39a94fcc410fc25b45e237849d3bc5). The hosted service may differ. These observations come from source and test inspection. I ran the Teresis probe above, without running upstream model calls.

- **Adding.** The [inferred write](https://github.com/mem0ai/mem0/blob/50d6f4435b39a94fcc410fc25b45e237849d3bc5/mem0/memory/main.py#L881-L991) uses ten recent messages, up to ten matching memories filtered by identity and one extraction call. Disabling inference takes a direct message-write path.
- **Merging.** The [prompt requests links for corrections](https://github.com/mem0ai/mem0/blob/50d6f4435b39a94fcc410fc25b45e237849d3bc5/mem0/configs/prompts.py#L692-L701). The [record builder](https://github.com/mem0ai/mem0/blob/50d6f4435b39a94fcc410fc25b45e237849d3bc5/mem0/memory/main.py#L993-L1046) checks exact text hashes against the returned neighbors and current batch, then issues new IDs. A proposed link alone never marks the old preference obsolete in this path. [Entity links](https://github.com/mem0ai/mem0/blob/50d6f4435b39a94fcc410fc25b45e237849d3bc5/mem0/memory/main.py#L1100-L1189) group records by shared entities.
- **Corrections.** An [explicit update](https://github.com/mem0ai/mem0/blob/50d6f4435b39a94fcc410fc25b45e237849d3bc5/mem0/memory/main.py#L2052-L2114) addresses a stored ID, preserves identity fields and creation time, records the previous text and refreshes entity associations for changed text. The [Qdrant race test](https://github.com/mem0ai/mem0/blob/50d6f4435b39a94fcc410fc25b45e237849d3bc5/tests/memory/test_main.py#L1338-L1368) deletes the target between read and update. It checks for a missing record and no successful update event.
- **Deletion.** [Deleting a vector](https://github.com/mem0ai/mem0/blob/50d6f4435b39a94fcc410fc25b45e237849d3bc5/mem0/memory/main.py#L2116-L2142) writes its previous text into a deletion record. The [SQLite history reader](https://github.com/mem0ai/mem0/blob/50d6f4435b39a94fcc410fc25b45e237849d3bc5/mem0/memory/storage.py#L227-L255) exposes old and new values. A failed search alone cannot establish erasure.
- **Partial failure.** [The batch fallback](https://github.com/mem0ai/mem0/blob/50d6f4435b39a94fcc410fc25b45e237849d3bc5/mem0/memory/main.py#L1047-L1099) retries individual records. [Failure tests](https://github.com/mem0ai/mem0/blob/50d6f4435b39a94fcc410fc25b45e237849d3bc5/tests/memory/test_main.py#L1215-L1263) require rejected writes to stay out of successful results and history. History failures after successful vector persistence can still be logged independently.

**Adapt** those failure tests. **Avoid** using a top-k result set as proof of uniqueness or an extraction prompt as proof of a successful replacement. Teresis can commit related local changes together.

## LangMem separates candidate edits from stored records

I read [fe6d15e](https://github.com/langchain-ai/langmem/commit/fe6d15e70d8bb0747683be4ac251f7841d8fafad). The implementation offers a direct tool and a separate consolidation path.

- [The direct tool](https://github.com/langchain-ai/langmem/blob/fe6d15e70d8bb0747683be4ac251f7841d8fafad/src/langmem/knowledge/tools.py#L305-L337) requires an ID for changes and deletes. A [profile example](https://github.com/langchain-ai/langmem/blob/fe6d15e70d8bb0747683be4ac251f7841d8fafad/docs/docs/guides/manage_user_profile.md#L24-L58) illustrates updating fields on a single structured object while retaining unrelated attributes.
- [The memory manager](https://github.com/langchain-ai/langmem/blob/fe6d15e70d8bb0747683be4ac251f7841d8fafad/src/langmem/knowledge/extraction.py#L341-L399) combines extracted edits by document ID and preserves untouched documents. [Its output filter](https://github.com/langchain-ai/langmem/blob/fe6d15e70d8bb0747683be4ac251f7841d8fafad/src/langmem/knowledge/extraction.py#L510-L533) drops removals of proposals created within the same run.
- [The store manager](https://github.com/langchain-ai/langmem/blob/fe6d15e70d8bb0747683be4ac251f7841d8fafad/src/langmem/knowledge/extraction.py#L936-L1004) derives stable IDs from namespace and key. It tracks persisted and provisional items separately. [The factory](https://github.com/langchain-ai/langmem/blob/fe6d15e70d8bb0747683be4ac251f7841d8fafad/src/langmem/knowledge/extraction.py#L1666-L1681) defaults to five retrieved items and disables deletions. Each optional phase has its own settings, including a default of enabled deletion when building the phase manager.
- [Final edits](https://github.com/langchain-ai/langmem/blob/fe6d15e70d8bb0747683be4ac251f7841d8fafad/src/langmem/knowledge/extraction.py#L1216-L1280) skip unchanged records. Only removed IDs from the retrieved store map become delete requests. The synchronous path submits separate writes and returns planned puts without checking individual future results. The [async path](https://github.com/langchain-ai/langmem/blob/fe6d15e70d8bb0747683be4ac251f7841d8fafad/src/langmem/knowledge/extraction.py#L1126-L1137) awaits the operations together. Neither code path establishes a single transaction across all mutations.
- [The search test](https://github.com/langchain-ai/langmem/blob/fe6d15e70d8bb0747683be4ac251f7841d8fafad/tests/test_search_memory_tool.py#L11-L32) exercises synchronous and asynchronous serialization. The [example harness](https://github.com/langchain-ai/langmem/blob/fe6d15e70d8bb0747683be4ac251f7841d8fafad/tests/test_docstring_examples.py#L235-L277) executes documented examples. Neither establishes that an interrupted correction preserves the last good answer.

**Adapt** the distinction between changing a stored fact and withdrawing a proposed edit. **Avoid** paying for a general model-driven consolidation pass on every correction. Use an explicit local claim match where the evidence supports it.

## What to change inside Teresis

1. **Keep the existing version chain.** [The store](../../../src/teresis/store.py#L754-L779) already supports scoped replacement and inherits an existing expiry. [Hard deletion](../../../src/teresis/store.py#L1178-L1216) covers the target and authorized older versions. Independently captured episodes and external backups have separate lifetimes.
2. **Resolve one narrow correction.** Start with trusted, explicit first-person replacements that name the same property and context. In the example, whole and oat describe the milk in my tea. A coffee order, a guest's tea or a single meal can coexist. Scope, speaker and qualifiers must agree. The [existing shortlist](../../../src/teresis/store.py#L809-L851) is bounded. If uniqueness matters, verify all eligible records for the exact property or abstain when the search is incomplete.
3. **Preserve uncertainty.** A terse reply such as “Actually, use oat milk” needs an identifiable antecedent. If the host cannot provide one, keep the reply local to that conversation. Avoid guessing from whatever ranked highest. [Untrusted observations](../../../src/teresis/hermes.py#L891-L935) already have a candidate path.
4. **Keep both write routes consistent.** Test the direct store and Hermes separately. If a pre-write duplicate shortcut discards the correction, the store never sees it. For any deferred correction, compare the current revision inside the write transaction. Deletion or a newer correction wins over stale work.

## Acceptance cases

These are proposed checks beyond the measured probe. Run each in a fresh profile, reopen the database and inspect both the injected text and stored history.

| Input after the original tea preference | Expected behavior |
| --- | --- |
| “Actually, I prefer oat milk in my tea.” repeated twice | One active oat preference. Preserve whole milk in history only. |
| “I also prefer oat milk in coffee.” | Keep both drinks distinct. |
| “Today only, use oat milk for my tea.” | Leave the standing preference alone. |
| An assistant quotes “I prefer oat milk in my tea.” | No change to the user's preference. |
| An editor and a second profile have the same sentence | Alter only the originating profile's eligible version. |
| More than ten plausible tea orders precede an ambiguous correction | No arbitrary winner from the first page. |
| A delayed update arrives after a hard delete | No recreated row, search hit or successful edit entry. |
| Delete the current corrected preference with transcript capture off | Both linked versions disappear from this store. Verify retrieval, history and a reopen. |

Measure wrong replacements alongside successful corrections. A resolver that simply chooses the newest sentence can look excellent on the first row and fail the next five.
