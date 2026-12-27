<!-- mcp-name: io.github.raitoxlol/teresis -->

<p align="center">
  <img src="docs/img/hero.png" alt="Teresis: memory for Hermes Agent" width="820">
</p>

<p align="center">
  <b>Local memory for Hermes Agent.</b><br>
  Also works with Claude Code, Codex, Cursor and other MCP clients.
</p>

<p align="center">
  <a href="https://github.com/raitoxlol/teresis/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/raitoxlol/teresis?color=123a2a&label=release"></a>
  <a href="LICENSE"><img alt="Apache 2.0" src="https://img.shields.io/badge/license-Apache%202.0-123a2a"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-123a2a">
  <img alt="No dependencies" src="https://img.shields.io/badge/dependencies-none-d9af5b">
  <a href="https://www.raitox.tech/teresis"><img alt="Website" src="https://img.shields.io/badge/site-raitox.tech%2Fteresis-d9af5b"></a>
</p>

[Teresis](https://www.raitox.tech/teresis) is a free, open-source memory provider for Hermes Agent
and an MCP server for coding assistants. By default, it saves facts in **one SQLite file on your machine**.
Give a changing fact a key and Teresis recalls the latest value while keeping its history.
No API key, cloud account or model download is required. Saving a memory never calls an LLM.

[Quickstart](#quickstart) · [Python](#python) · [Try the demo](#try-the-demo) · [How it works](#how-it-works) · [Memory Studio](#see-what-your-agents-remember) ·
[Benchmarks](#benchmarks) · [Guide](docs/guide.md) · [Compare](https://www.raitox.tech/teresis/compare)

**[What’s new in Teresis 0.9.0](CHANGELOG.md)** · Faster searches across long histories, cited decisions and a [private C++ journal for Hermes and Studio](docs/agent-engine.md#use-one-journal-in-hermes-and-studio). Existing SQLite workspaces stay in place.

## Quickstart

Install [Teresis from PyPI](https://pypi.org/project/teresis/) in a Python virtual environment:

```bash
pip install teresis
teresis --version
```

For an isolated CLI install, use `uv tool install teresis` and make sure the uv tools directory is on your PATH.
See [GitHub releases](https://github.com/raitoxlol/teresis/releases) for release notes.
Homebrew and the Hermes catalog ship independently.

**Hermes Agent** can recall relevant facts before it replies. For private facts without SQLite, follow the [native setup](docs/agent-engine.md#use-one-journal-in-hermes-and-studio). On a fresh CLI install, the SQLite setup below copies
existing `MEMORY.md` and `USER.md` notes into Teresis and saves subsequent turns locally. The originals
stay in place. Add `--no-capture-turns` to skip recording conversations in Teresis.

```bash
teresis hermes install --activate --profile default
hermes --profile default memory status   # look for "Provider: teresis"
```

Start a new Hermes session. [See the profile settings](docs/guide.md#hermes-agent).

**Claude Code, Codex and Cursor** can share one local file through MCP. Run setup for the
installed clients and restart them. The proof checks the saved launchers and reports how long
it takes to save and recall a test fact. The probe rolls back without
leaving a memory or a deletion record.

```bash
teresis setup --only claude-code,codex,cursor
teresis doctor --proof
```

Hermes uses its own file by default. To share with MCP clients, give both setup and first
activation the same absolute `--db` path. Only facts in scopes both clients read are shared.
[Check the result across two clients](https://www.raitox.tech/teresis/claude-code-codex-shared-memory).

**Try the CLI with [uv](https://docs.astral.sh/uv/)** without a permanent install.

```bash
uvx teresis --help
```

The [5-minute tester guide](docs/tester-guide.md) walks through a first session.

## Python

Use Python 3.10 or later. Install from PyPI in the virtual environment your code uses:

```bash
python -m pip install teresis
```

```python
from teresis import MemoryStore

store = MemoryStore("atlas.db", embedder=None)
store.remember("Atlas uses port 4400", scope="project/atlas", key="atlas.port")
store.remember("Atlas uses port 6600", scope="project/atlas", key="atlas.port")
hits = store.recall("Atlas port", scope="project/atlas")
print([hit.content for hit in hits])  # ['Atlas uses port 6600']
store.close()
```

The [Python guide](docs/guide.md#python) shows how to reopen the file and inspect both versions.

<a id="try-08"></a>

## Try the demo

**Catch a change of plan in the terminal.** From a source checkout, run
`PYTHONPATH=src python -m teresis demo` (or `teresis demo` with this checkout installed).
The meeting moves from Friday to Saturday. Teresis checks the two notes behind a draft
reminder and shows that North Pier is still the meeting place. With the optional C++
engine, it also blocks the old reminder and saves the corrected one. The demo runs
offline, discards its practice data and leaves your database closed.

[Watch the 33-second Studio walkthrough](https://www.raitox.tech/teresis#release) or open the same practice project with the installed CLI.

```bash
teresis ui --demo
```

In **Resume**, compare `before-fieldwork` to see the new Saturday meeting time.
Ask **“When does the last ferry leave?”** and open the citation. Ask **“What color is the
ticket booth?”** to see the two records that disagree. Try **Copy brief**, edit the
meeting, then paste the brief into **Check citations** to find the replacement.
Open **Blocks** to pin a travel note and add a line. Changes disappear when you stop Studio. Your own database stays closed.

For a real project, [save a checkpoint and compare changes](docs/guide.md#return-to-a-project),
[review a draft from another agent](docs/guide.md#handing-a-task-to-another-client) or
[check which decisions depend on a source](docs/guide.md#rechecking-decisions-after-a-source-changes).

**Switch agents mid-task.** Run
`teresis sessions sync` to index local Hermes, Claude Code and Codex conversations.
Then use `teresis sessions recall --project "$PWD"` for recent requests and replies,
or add a question to [follow the exchange across agents](docs/past-sessions.md#pick-up-work-in-another-agent).
Each quote links back to the original message.

For recurring work, [persistent goals](docs/persistent-goals.md) can also carry progress and
checks across restarts. Try the [offline example](examples/persistent_goals.py). Learning is opt-in and experimental.

## How it works

<p align="center">
  <img src="docs/img/architecture.svg" alt="Hermes, Claude Code, Codex, Cursor and your own scripts reach one memory.db through the Hermes provider, MCP server, HTTP API, CLI or Python API" width="860">
</p>

An agent can recall a fact another saved in the same file and scope. A fact
saved with a `key` is a slot: a new value replaces the old one, and the old one stays in history.

```console
$ teresis remember "Atlas uses PostgreSQL 14" -s project/atlas --key atlas.database
created e4bd5ee483734d19
$ teresis remember "Atlas moved to PostgreSQL 16" -s project/atlas --key atlas.database
superseded 6e5409fc90ce43e9 (replaced e4bd5ee483734d19)

$ teresis recall "what db does atlas use" -s project/atlas
6e5409fc90ce43e9  [fact · project/atlas · key=atlas.database · 1.000]
    Atlas moved to PostgreSQL 16

$ teresis recall "postgress" -s project/kestrel     # other projects can't see it
(no memories)
```

What you get:

| Feature | What it does |
| --- | --- |
| **Updates, not duplicates** | Repeats reinforce one memory. Changed facts supersede the old value; `history` and `--as-of` show the timeline. |
| **Scopes** | `project/atlas` includes `project` and `global`. Use `--no-inherit` to search just that project. |
| **Search that forgives** | BM25 with stemming, plus trigram matching for typos (`postgress` finds PostgreSQL). |
| **Optional meaning search** | Set `TERESIS_EMBED` to Ollama or any OpenAI-compatible server to match paraphrases. |
| **Saved dates** | Use `recall --since 2026-03-01 --until 2026-04-01` to find versions saved in March. |
| **Core blocks** | [Edit shared notes](docs/guide.md#edit-a-shared-block) in Studio or from your agent. Check the character budget and keep another writer’s changes intact. |
| **Prompt budgets** | `context --budget 800 --json` reports the included IDs and revisions. Pins get first priority. |
| **Entities and relations** | Facts that name the same thing link up, so multi-hop questions work. |
| **Safe by default** | API keys, tokens and passwords are redacted before storage. Recalled memory is marked as records, not instructions. |
| **Many agents at once** | WAL mode and short write transactions. The tests run four processes writing together. |

Read [how retrieval works](docs/how-it-works.md) or
[what ten memory projects taught us about agent switches](docs/research/memory-core/README.md).

## See what your agents remember

`teresis ui` opens **Teresis Studio** on `127.0.0.1`. With a native wheel and no existing workspace, Studio starts a private journal. Use `teresis ui --db project.agent` to choose one. In a SQLite workspace, save a checkpoint, copy a project
brief with cited previews, [check a saved brief](docs/guide.md#check-a-saved-brief) or
restore an earlier value as a new version. Use **Review** for
auto-captured memories and **Conflicts** to compare possible contradictions.

<p align="center">
  <img src="docs/img/memory-studio.png" alt="Teresis Studio showing Atlas meeting details, recent notes and the before-fieldwork checkpoint" width="860">
</p>

## Benchmarks

Every number below comes from a script in [`bench/`](bench) that you can rerun. The full tables,
methods and caveats are in **[docs/benchmarks.md](docs/benchmarks.md)**.

**Calibrated hybrid on `main`.** SQLite search with local BGE-small found an exact gold turn
in the top five for **75.52%** of LoCoMo10 questions (1,160/1,536), up from 73.24% in
the paired run. [Method and results](bench/locomo_hybrid_gap.md).

**Opt-in C++ mmap v1.** In the original Linux benchmark, the `.teresis` engine measured
**24.5 ms median recall** and **23.9 MiB on disk** at 50,000 synthetic records. In separate
retrieval runs, native hybrid scored **99/100 and 66/100** on RULER QA1 and QA2, and
**72.9%** on LoCoMo10 (1,120/1,536). SQLite remains the default.
[Benchmark and trade-offs](bench/mmap_engine.md).

**Retrieval, like for like.** On LoCoMo's 1,536 questions, Teresis with no model at all finds the
evidence more often than every other system in `bench/results/fair-eval.json`: 0.693 top-5 recall
vs 0.564 for mem0 OSS hybrid (`infer=False`), at 14 ms vs 221 ms p50. Retrieval only, not answer accuracy.

<p align="center">
  <img src="docs/img/locomo-retrieval.svg" alt="LoCoMo recall_any@5 from bench/results/fair-eval.json: Teresis no model 0.693, mem0 OSS hybrid 0.564, ChromaDB 0.448" width="860">
</p>

**Integrity.** [`bench/integrity.py`](bench/integrity.py) checks whether memory stays honest. No LLM
judge; reruns are byte-identical.

| Check | Teresis 0.5.1 | holographic | mem0 2.2.1 |
| --- | --- | --- | --- |
| Current value shown first | **6/6** | 3/6 | 3/6 |
| Forgotten facts stay forgotten | **4/4** | 3/3 | 3/3 |
| Injected instructions reach the agent unmarked | **0/3** | 3/3 | 3/3 |
| Says nothing rather than a look-alike wrong fact | **4/4** | 1/4 | 0/4 |
| Model calls per write | **0** | 0 | 1.005 |

More: [LongMemEval](docs/benchmarks.md#head-to-head-longmemeval),
[LoCoMo answer accuracy](docs/benchmarks.md#locomo-answer-accuracy-mem0-paper-method),
[corrections](docs/benchmarks.md#corrections),
[200-fact end to end](docs/benchmarks.md#head-to-head-200-fact-e2e-including-llm-backed-mem0-infertrue),
[BEIR](docs/benchmarks.md#objective-public-ir-benchmark-beir--zero-overlap-paraphrase-benchobjective_benchpy)
and the [fair multi-provider run](docs/benchmarks.md#fair-multi-provider-benchmark).

## Use it from anywhere

| Interface | Start here |
| --- | --- |
| Hermes Agent | [`teresis hermes install`](docs/guide.md#hermes-agent), profiles, storage and [what prefetch injects](docs/guide.md#prefetch-what-gets-injected) |
| MCP (Claude Code, Codex, Cursor, OMP, …) | [`teresis serve`](docs/guide.md#mcp-claude-code-codex-cursor-omp-) or `teresis setup` |
| HTTP | [`teresis http`](docs/guide.md#http-anything-else) |
| Python | [`from teresis import MemoryStore`](docs/guide.md#python) |
| CLI | [`teresis remember / recall / context / history`](docs/guide.md#using-teresis) |
| Several machines | [`teresis sync`](docs/guide.md#sync-between-machines-teresis-sync) |

Teresis packages the [C++20 mmap v1 engine](docs/mmap-engine.md) in compatible
Linux and Apple Silicon wheels. On an install with the extension, use `teresis mmap remember "Atlas uses port 6600" --db atlas.teresis`
or Python's `MmapStore` to opt in. SQLite remains the default even with the extension installed;
the separate episodic v2 engine is experimental and Python-only.
With v1, an agent can [resume a goal after a correction](docs/mmap-engine.md#resume-a-goal-after-its-inputs-change)
and rerun only affected local tools, even after a restart.

The standalone CLI uses `$TERESIS_DB` or the user data directory, usually
`~/.local/share/teresis/memory.db`. The [guide](docs/guide.md) covers every command,
embeddings, the reranker, auto-capture review and cleanup.

Claude Code, Codex and Hermes can stage writes independently in
[memory branches](docs/memory-branches.md) and merge them back into the same SQLite store.

For Python hosts, [experimental idle consolidation and ranking feedback](bench/locomo_consolidation.md)
can use locally staged embeddings, without changing the default SQLite recall path.

## Common questions

**Which memory MCP server can Claude Code and Codex share?** Teresis is one option. Both read and
write one SQLite file on your machine, set up with `teresis setup --only claude-code,codex`.
[Check it across two clients](https://www.raitox.tech/teresis/claude-code-codex-shared-memory).

**Is there an alternative to claude-mem?** It depends on what you want.
[claude-mem](https://github.com/thedotmack/claude-mem) records sessions on its own and has a model
write observations from them. With Teresis, MCP clients such as Claude Code choose what to save, and
saving calls no model. Choose claude-mem if you want capture without asking. Choose Teresis if you
want exact facts you can correct.
[More on the difference](https://www.raitox.tech/teresis/claude-mem-alternative).

**Is there free agent memory with no account or API key?** Yes. Teresis is Apache 2.0, has no hosted
tier, and its default search needs no key or model download. Your agent's own model still costs what
it costs.

**Is it really one SQLite file?** The default store is one SQLite database (SQLite may keep its
`-wal` and `-shm` files beside it). The native `.teresis` engine is opt-in.

**What happens when a fact changes?** Save it under the same key and scope. Recall returns the new
value and `teresis history --key atlas.port -s project/atlas` shows the old one.

**Can I use it on two machines without a cloud service?** Yes. [`teresis sync`](docs/guide.md#sync-between-machines-teresis-sync)
moves encrypted bundles over SSH or as files you copy yourself.

**How does it compare with Mem0, Zep, Letta and Basic Memory?** See the
[side-by-side comparison](https://www.raitox.tech/teresis/compare) and
[the benchmarks](#benchmarks), including what they don't measure.

## Limits

- Corrections need a shared `key` or a cue. "Actually, the port is 6600" replaces the old value; a
  plain restatement ("Atlas uses Postgres", later "Atlas uses SQLite") keeps both and ranks the newer
  one first. Use keys for facts that change.
- Vector search compares every matching vector. Teresis caches up to four indexes with
  a combined 256 MiB of vector data. Larger searches run in batches. Install the optional
  `fast` extra for NumPy acceleration. Only vector searches load NumPy.
- No LLM in the loop, so no automatic summarization. The agent decides what is worth keeping, which
  keeps writes deterministic and fast.

## Listing

[![Teresis on Glama](https://glama.ai/mcp/servers/raitoxlol/teresis/badges/score.svg)](https://glama.ai/mcp/servers/raitoxlol/teresis)

Browse the server's tools and checks on [its Glama page](https://glama.ai/mcp/servers/raitoxlol/teresis).

## Development

Maintainers: see the [PyPI release checklist](https://github.com/raitoxlol/teresis/blob/main/docs/pypi-release.md).

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m teresis bench
PYTHONPATH=src python3 bench/local_workloads.py
PYTHONPATH=src python3 bench/local_workloads.py --case project --rows 50000
PYTHONPATH=src python3 bench/local_workloads.py --case vectors --rows 30000
python3 docs/img/charts.py   # redraw the README charts
```

## License

Apache 2.0. See [LICENSE](LICENSE).

The name Teresis comes from *τήρησις* (“faithful keeping”).
