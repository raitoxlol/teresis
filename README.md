<!-- mcp-name: io.github.raitoxlol/teresis -->

<p align="center">
  <img src="https://raw.githubusercontent.com/raitoxlol/teresis/main/docs/img/hero.png" alt="Teresis: memory for Hermes Agent" width="820">
</p>

<p align="center">
  <b>Local memory for Hermes Agent.</b><br>
  Also works with Claude Code, Codex, Cursor and other MCP clients.
</p>

<p align="center">
  <a href="https://github.com/raitoxlol/teresis/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/raitoxlol/teresis?color=123a2a&label=release"></a>
  <a href="https://github.com/raitoxlol/teresis/blob/main/LICENSE"><img alt="Apache 2.0" src="https://img.shields.io/badge/license-Apache%202.0-123a2a"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-123a2a">
  <img alt="No dependencies" src="https://img.shields.io/badge/dependencies-none-d9af5b">
  <a href="https://www.raitox.tech/teresis"><img alt="Website" src="https://img.shields.io/badge/site-raitox.tech%2Fteresis-d9af5b"></a>
</p>

**Your agent drafts a reminder for Friday. The meeting moves to Saturday.**
Teresis can catch the change before the agent saves the wrong reminder.

[Teresis](https://www.raitox.tech/teresis) saves facts and their history in a local
SQLite file. In **0.8**, agents can find related notes together and check which
ones changed. With the [optional C++ engine](https://github.com/raitoxlol/teresis/blob/main/docs/agent-engine.md),
an agent can ask Teresis to block a save until it reviews the change.
Both checks work without a model or API key.

[Try 0.8](#try-08) · [Quickstart](#quickstart) · [Upgrade](#upgrading-to-08) · [Python](#python) · [How it works](#how-it-works) · [Benchmarks](#benchmarks) · [Guide](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md) · [Release notes](https://github.com/raitoxlol/teresis/blob/main/CHANGELOG.md)

## Try 0.8

Run this with [uv](https://docs.astral.sh/uv/) or use `teresis demo` if you already
have the 0.8 CLI. It uses temporary data and leaves your notes and chats alone.

```bash
uvx teresis@0.8.0 demo
```

The demo finds two notes, one for the place and one for the time. The meeting
moves to Saturday. Teresis checks both notes and flags only the old time.
With the C++ extension, it also reopens the file, rejects the Friday reminder
and saves the corrected one after the planner reviews the change.

### See why the meeting moved

Open the same example in Studio with `uvx teresis@0.8.0 ui --demo` or run
`teresis ui --demo` with the [installed CLI](#quickstart).

1. In **Ask**, choose **Where do we meet?** The saved plan says Saturday at 10 am at North Pier.
2. In **Sessions**, choose **Search for “Friday”**. Open the result to see the clash
   with the harbour survey and the conversation that moved the meeting.
3. In **Resume**, compare `before-fieldwork` to see which saved fact changed.

Stop Studio to discard the demo. [Try more examples](https://github.com/raitoxlol/teresis/blob/main/docs/tester-guide.md) or
[watch the 0.7 Studio walkthrough](https://www.raitox.tech/teresis#release).

## Quickstart

Install [Teresis from PyPI](https://pypi.org/project/teresis/) in a Python 3.10+ virtual environment.

```bash
python -m pip install teresis
teresis --version
```

For a standalone command, use `uv tool install teresis`. Homebrew and the Hermes
catalog can ship different versions.

### Hermes Agent

Activate Teresis for an existing profile, then start a new Hermes session. On a fresh
install, activation copies `MEMORY.md` and `USER.md` entries and saves future turns
locally. The original notes stay in place. Add `--no-capture-turns` to the first
command to skip saving future conversations in Teresis.

```bash
teresis hermes install --activate --profile default
hermes --profile default memory status   # look for "Provider: teresis"
```

[Hermes profile settings](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#hermes-agent) cover the database path, capture and note import.

### Claude Code, Codex and Cursor

Connect the installed clients through MCP and restart them. The second command
checks the setup by saving and recalling a test fact, then rolls it back.

```bash
teresis setup --only claude-code,codex,cursor
teresis doctor --proof
```

Hermes uses a separate file by default. To share saved facts, give both setup and
first activation the same absolute `--db` path and use a scope both clients can read.
[Check sharing across clients](https://www.raitox.tech/teresis/claude-code-codex-shared-memory).

### Use your own conversations

Indexing is optional. The first command copies messages and replies from
**all standard Hermes profiles and projects** into the CLI database. The second
limits the results to sessions that recorded this exact directory.

```bash
teresis sessions sync --only hermes
teresis sessions recall --project "$PWD"
```

To use your Hermes profile's database instead, pass its `--db` path to both commands.
Studio and the `memory_sessions` tool can refresh sources you indexed. Re-run sync
for fresh CLI results. [Choose apps, control access or remove indexed chats](https://github.com/raitoxlol/teresis/blob/main/docs/past-sessions.md).

## Upgrading to 0.8

**Keep your SQLite file.** Upgrade with `python -m pip install --upgrade teresis`
in your existing environment or `uv tool upgrade teresis` for a uv tool install.
Check `teresis --version`. If you installed the Hermes plugin with the CLI, repeat
the [activation command](#hermes-agent) for the same profile to refresh its copy.
Restart your clients. Upgrading alone does not index past conversations.
Previously indexed apps can still refresh in Studio and through `memory_sessions`.

**For agents using MCP**, `memory_recall_evidence` can now find related notes in
one project. Use `memory_check_citations` to check the versions before acting.
[Pass the references to another agent](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#check-related-notes-before-acting)
or [try the Python example](https://github.com/raitoxlol/teresis/blob/main/examples/agent_handoff.py).

The [optional C++ tools](#which-file-do-i-need) use separate files. Installing
them leaves your SQLite data in place. Your existing Hermes setup keeps using SQLite.

## Python

Install Teresis in the environment your code uses. A key identifies a fact that
can change. Reuse it in the same scope to update the value.

```python
from teresis import MemoryStore

store = MemoryStore("atlas.db", embedder=None)
store.remember("Atlas uses port 4400", scope="project/atlas", key="atlas.port")
store.remember("Atlas uses port 6600", scope="project/atlas", key="atlas.port")
hits = store.recall("Atlas port", scope="project/atlas")
print([hit.content for hit in hits])  # ['Atlas uses port 6600']
store.close()
```

The [Python guide](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#python) shows how to reopen the file and inspect both versions.

## How it works

<p align="center">
  <img src="https://raw.githubusercontent.com/raitoxlol/teresis/main/docs/img/architecture.svg" alt="Hermes, Claude Code, Codex, Cursor and your own scripts reach one memory.db through the Hermes provider, MCP server, HTTP API, CLI or Python API" width="860">
</p>

Agents can share facts in the same SQLite file. A scope groups related memories.
Here two updates in the same project use the key `atlas.database`.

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

| Feature | What it does |
| --- | --- |
| **History** | A new value under the same key replaces the old one. Use `history` or `--as-of` to see past values. |
| **Scopes** | `project/atlas` includes `project` and `global`. Use `--no-inherit` to search just that project. |
| **Text search** | Search by words or partial matches. A typo like `postgress` can still find PostgreSQL. |
| **Optional embeddings** | [Add a model](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#embeddings-optional) to find notes that use different words for the same idea. |
| **Saved dates** | Use `recall --since 2026-03-01 --until 2026-04-01` to find versions saved in March. |
| **Core blocks** | [Edit shared notes](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#edit-a-shared-block) in Studio or from your agent. Check the character budget and keep another writer’s changes intact. |
| **Prompt budgets** | `context --budget 800 --json` reports the included IDs and revisions. Pins get first priority. |
| **Related facts** | Follow links between notes about the same person, project or place. |
| **Sensitive text** | Teresis masks recognized secret patterns and labels recalled records. Review what you share with an agent. |
| **Concurrent use** | Several agents can read and write the same local SQLite file. |

Read [how retrieval works](https://github.com/raitoxlol/teresis/blob/main/docs/how-it-works.md) or
[what ten memory projects taught us about agent switches](https://github.com/raitoxlol/teresis/blob/main/docs/research/memory-core/README.md).

## See what your agents remember

`teresis ui` opens **Teresis Studio** on `127.0.0.1`. Save a checkpoint, copy a project
brief with cited previews, [check a saved brief](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#check-a-saved-brief) or
restore an earlier value as a new version. Use **Review** for
auto-captured memories and **Conflicts** to compare possible contradictions.

<p align="center">
  <img src="https://raw.githubusercontent.com/raitoxlol/teresis/main/docs/img/memory-studio.png" alt="Teresis Studio showing Atlas meeting details, recent notes and the before-fieldwork checkpoint" width="860">
</p>

## Benchmarks

**Does the agent catch a changed input?** The [C++ tests](https://github.com/raitoxlol/teresis/blob/main/bench/agent_engine_results.md#recovery-and-concurrency)
check corrections across restarts and interrupted writes. The [coding pilot](https://github.com/raitoxlol/teresis/blob/main/bench/agent_followup.md#five-historical-repairs)
asked whether better context helped a local model fix bugs. Neither search method
led to a fix on any of the five tasks.

**Can a new agent find the whole exchange?** In a [past-session test](https://github.com/raitoxlol/teresis/blob/main/bench/session_recall.md)
on 1,536 LoCoMo questions, keyword search found every required message reference in
the first ten results for 709 questions. With the same reply length limit, session
recall did so for 915. It gained 245 cases and lost 39. We used two of the ten
conversations during development. This test checks which messages an agent receives.
It does not score the agent’s answer.

**How does saved memory compare?** In a separate [100-question LongMemEval test](https://github.com/raitoxlol/teresis/blob/main/docs/benchmarks.md#head-to-head-longmemeval),
Teresis without a model found every required session in the first ten results for
89 questions. Mem0 OSS found all of them for 93 with hybrid search and 96 with
vector search. These earlier tests use different data and scoring from the session test.

<details>
<summary>Earlier retrieval results and trade-offs</summary>

In the [multi-provider LoCoMo test](https://github.com/raitoxlol/teresis/blob/main/docs/benchmarks.md#fair-multi-provider-benchmark),
Teresis without a model found at least one supporting message in the first five
results for 69.3% of questions. Mem0 OSS hybrid (`infer=False`) did so for 56.4%.
Median search times were 14 ms and 221 ms respectively.

<p align="center">
  <img src="https://raw.githubusercontent.com/raitoxlol/teresis/main/docs/img/locomo-retrieval.svg" alt="LoCoMo questions with evidence in the first five results. Teresis without a model 69.3%, Mem0 OSS hybrid 56.4%, ChromaDB 44.8%." width="860">
</p>

With an [optional local embedding model](https://github.com/raitoxlol/teresis/blob/main/bench/locomo_hybrid_gap.md), Teresis
found a supporting message for 1,160 of 1,536 questions (75.52%) on LoCoMo10.
This test used a different setup from the comparison above.

In the [C++ storage test](https://github.com/raitoxlol/teresis/blob/main/bench/mmap_engine.md), the `.teresis` file took
23.9 MiB for 50,000 synthetic records. Median search time was 24.5 ms.
Reopening after a process crash took 732.58 ms for the C++ file and 2.34 ms
for SQLite. The same report includes separate LoCoMo10 and RULER results.
See [answer accuracy](https://github.com/raitoxlol/teresis/blob/main/docs/benchmarks.md#locomo-answer-accuracy-mem0-paper-method),
[corrections](https://github.com/raitoxlol/teresis/blob/main/docs/benchmarks.md#corrections) and the [integrity results](https://github.com/raitoxlol/teresis/blob/main/docs/benchmarks.md#integrity-does-memory-stay-honest).

</details>

[All methods and results](https://github.com/raitoxlol/teresis/blob/main/docs/benchmarks.md) · [Reproduction scripts](https://github.com/raitoxlol/teresis/tree/main/bench) · [Compare tools](https://www.raitox.tech/teresis/compare)

## Use it from anywhere

| Interface | Start here |
| --- | --- |
| Hermes Agent | [`teresis hermes install`](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#hermes-agent), profiles, storage and [what prefetch injects](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#prefetch-what-gets-injected) |
| MCP (Claude Code, Codex, Cursor, OMP, …) | [`teresis serve`](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#mcp-claude-code-codex-cursor-omp-) or `teresis setup` |
| HTTP | [`teresis http`](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#http-anything-else) |
| Python | [`from teresis import MemoryStore`](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#python) |
| CLI | [`teresis remember / recall / context / history`](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#using-teresis) |
| Several machines | [`teresis sync`](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#sync-between-machines-teresis-sync) |

The CLI uses `$TERESIS_DB` or the user data directory, usually
`~/.local/share/teresis/memory.db`. For recurring tasks, [keep a goal across sessions](https://github.com/raitoxlol/teresis/blob/main/docs/persistent-goals.md),
[review a draft](https://github.com/raitoxlol/teresis/blob/main/docs/guide.md#handing-a-task-to-another-client) or
[try changes on a memory branch](https://github.com/raitoxlol/teresis/blob/main/docs/memory-branches.md).

## Which file do I need?

| I want to… | Use |
| --- | --- |
| Save facts, search chats or use Studio | **SQLite**. Hermes Agent, `teresis serve` and Python’s `MemoryStore` use it by default. |
| Tell a working agent when a fact it read changes | [`teresis agent`](https://github.com/raitoxlol/teresis/blob/main/docs/agent-engine.md) with a separate `.agent` file. Corrections repeat until the agent acknowledges them. |
| Track which conclusions depend on a fact or replay an earlier version | [`teresis mmap`](https://github.com/raitoxlol/teresis/blob/main/docs/mmap-engine.md) or `MmapStore` with a separate `.teresis` file. Record the inputs when saving a conclusion. |

The last two options require the C++ extension. Compatible Linux and Apple Silicon
wheels include it. Each file holds its own data. Share a native file only with
agents you trust to read its full history.

## Limits

- Use a shared `key` for facts that change. Without a key or a cue such as “actually”,
  Teresis may keep both “Atlas uses Postgres” and “Atlas uses SQLite” active.
- Vector search compares every matching vector. Teresis caches up to four indexes with
  a combined 256 MiB of vector data. Larger searches run in batches. Install the optional
  `fast` extra for NumPy acceleration. Only vector searches load NumPy.
- Session search quotes past messages. A proposal in a transcript can be out of date. Reading it leaves saved facts unchanged.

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

Apache 2.0. See [LICENSE](https://github.com/raitoxlol/teresis/blob/main/LICENSE).

The name Teresis comes from *τήρησις* (“faithful keeping”).
