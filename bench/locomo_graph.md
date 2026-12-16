# Evidence graph and belief revision (offline)

Measured on top of `f42f234`. Writes stay model-free: `remember()` adds rows to a
SQLite `memory_edges` table (`derived` from `meta["derived_from"]`, `depends` from
cheap claim/term overlap with an active fact). At recall, `Weights.graph > 0` runs
a two-step Personalized PageRank from the top `graph_seeds` hits over episode
neighbours, shared low-degree entities and those edges, under a `graph_ms` deadline;
any SQLite error or a missed deadline leaves the ranking unchanged.
`Weights.revision` (default 0.6) down-ranks memories whose basis was superseded,
forgotten or corrected (halved per extra hop) and caps them below the current fact.

**Result:** revision fixes downstream staleness (7/15 → 15/15) with no change to the
existing Corrections suites. Propagation does **not** help LoCoMo10 on top of the
hybrid (−7 overall, −7 held-out), so `graph` stays `0.0` by default.

## LoCoMo10 recall_any@5 (setting tuned on conversations 0–4 only)

Selected: `graph=0.1, graph_seeds=10, graph_alpha=0.3` (the only grid points that
did not lose hybrid hits on 0–4; larger strengths lost up to 25).

| Category | Lexical → +graph | Hybrid → +graph | Held-out 5–9 lexical → +graph | Held-out 5–9 hybrid → +graph |
| --- | ---: | ---: | ---: | ---: |
| Multi-hop | 165 → 168 /282 | 187 → 187 /282 | 78 → 80 /140 | 92 → 92 /140 |
| Temporal | 233 → 232 /321 | 247 → 243 /321 | 104 → 105 /165 | 113 → 110 /165 |
| Open-domain | 34 → 34 /92 | 41 → 40 /92 | 17 → 17 /48 | 18 → 17 /48 |
| Single-hop | 646 → 654 /841 | 706 → 704 /841 | 333 → 336 /423 | 364 → 361 /423 |
| **Total** | **1,078 → 1,088 /1,536** | **1,181 → 1,174 /1,536** | **532 → 538 /776** | **587 → 580 /776** |

| Query latency p50 / p95 | Lexical | Lexical+graph | Hybrid | Hybrid+graph |
| --- | ---: | ---: | ---: | ---: |
| All 10 | 8.83 / 13.49 ms | 12.72 / 18.81 ms | 14.12 / 20.40 ms | 16.71 / 23.19 ms |
| Held-out 5–9 | 8.63 / 12.80 ms | 12.47 / 18.81 ms | 14.92 / 20.23 ms | 17.45 / 22.98 ms |

The hybrid deadline fallback fired 0 times. Hybrid latency here includes this
harness's re-scoring through `MemoryStore.propagate`, so compare columns within this
table rather than with `locomo_hybrid.md`. Write cost on 1,500 synthetic memories:
p50 4.40 → 4.40 ms, p95 13.3 → 11.9 ms (noise), 241 edges.

## Corrections

| Suite | Before | After |
| --- | ---: | ---: |
| `corrections_downstream.py` (new: stale dependents, two-hop, controls) | 7/15 | 15/15 |
| `corrections.py` | 29/30 | 29/30 |
| `corrections_holdout.py` | 17/20 | 17/20 |
| `corrections_holdout2.py` | 13/17 | 13/17 |

The remaining failures in the existing suites are unchanged value-correction cases.

## Reproduce offline

Stage the fixture and BGE-small snapshot as in `locomo_hybrid.md` and run
`locomo_hybrid.py encode dev` / `encode holdout`, then:

```sh
unshare -Urn env HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 sh
python bench/locomo_graph.py tune dev
python bench/locomo_graph.py serve all --selected '{"graph": 0.1, "graph_seeds": 10, "graph_alpha": 0.3}'
PYTHONPATH=src python bench/corrections_downstream.py              # after
PYTHONPATH=src python bench/corrections_downstream.py --revision 0 # before
```

Output goes to `.data/locomo-hybrid/<fixture-sha256>/graph-small-*.json`.
