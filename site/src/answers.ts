// Buyer-question pages, one per question. The first two sentences of `answer` answer the question.
// Cite repository benchmarks separately from setup checks run with the released CLI.

import {BENCHMARKS, INSTALL, GUIDE, PIP_INSTALL, SETUP_MCP} from './data';
import {GUIDES} from './guideLinks';

export type AnswerLink = {label: string; href: string};

export type AnswerPageData = {
  slug: string;
  /** <title>, kept under ~70 characters */
  title: string;
  /** Short name for footer links. */
  label: string;
  /** meta description */
  description: string;
  question: string;
  /** Two sentences that answer the question. Rendered first, as the lead. */
  answer: [string, string];
  command: {label: string; code: string; note: string};
  output?: {label: string; lines: string[]};
  how: {title: string; body: string}[];
  evidence?: {title: string; rows: {label: string; value: string}[]; note: string; source: AnswerLink};
  limits: string[];
  related: AnswerLink[];
};

export const ANSWERS: AnswerPageData[] = [
  {
    ...GUIDES.hermes,
    title: 'Hermes Agent memory without saving every chat | Teresis',
    description: 'Use Teresis with Hermes Agent to recall local facts, keep MEMORY.md and USER.md, and turn off conversation capture. No extra model or API key required.',
    question: 'Can Hermes Agent remember facts without saving every chat?',
    answer: [
      'Yes. Teresis can look up saved facts in local SQLite before Hermes replies, even with conversation capture off.',
      'Use \`--no-capture-turns\` when you activate Teresis. Hermes still keeps its own session history.',
    ],
    command: {
      label: 'Keep notes and skip turn capture',
      code: `${INSTALL}\nteresis hermes install --activate --profile default --no-capture-turns\nhermes --profile default memory status`,
      note: 'Use uv with an existing Hermes profile. Make sure the uv tools directory is on your PATH. Replace \`default\` in both commands if needed. Look for \`Provider: teresis\` and start a new session.',
    },
    how: [
      {
        title: 'Keep your existing notes',
        body: 'On a fresh install, CLI activation imports \`MEMORY.md\` and \`USER.md\` and leaves both files in place. Add \`--no-import-existing\` to skip the copy. If \`teresis setup\` already copied the plugin files, add \`--import-existing\` to the activation command to bring your notes across.',
      },
      {
        title: 'Choose what to record',
        body: 'The CLI turns capture on for a fresh install unless you opt out. You can run the activation command above again to turn it off. Omit both capture flags to keep your current setting. The marketplace plugin alone starts with capture off.',
      },
      {
        title: 'Try a decision in a new chat',
        body: 'Ask Hermes to save “Atlas uses PostgreSQL 16” as a fact. Start a new chat and ask which database Atlas uses. Check the saved entry in \`teresis ui\` using the profile database path if you want to see the source.',
      },
      {
        title: 'Know where facts live',
        body: 'A new profile uses \`$HERMES_HOME/teresis/memory.db\` by default. Run \`teresis doctor --proof\` to check the provider, capture setting and file. Claude Code and Codex use a separate file unless you set up sharing.',
      },
    ],
    evidence: {
      title: 'What happened in a clean profile',
      note: 'We activated the v0.6.5 CLI with one test entry in each notes file, then switched capture on and off. We checked the database and the original files without calling a chat model.',
      rows: [
        {label: 'Notes imported', value: '2 of 2'},
        {label: 'Original files changed', value: '0 of 2'},
        {label: 'After running --no-capture-turns again', value: 'Capture off'},
      ],
      source: {label: 'How to check your profile', href: `${GUIDE}#hermes-agent`},
    },
    limits: [
      'For a few standing preferences, try the built-in Hermes notes first. Add Teresis for searchable facts, corrections and version history. It skips trivial prompts and can miss paraphrases.',
      'With turn capture off, Teresis still mirrors deliberate saves through the built-in memory tool. Turning it off leaves old records in place. It does not disable other Hermes features or change what your model provider receives.',
      'Teresis costs $0. Local search needs no GPU, embedding model or API key. Recalled text still uses model context and optional hosted embeddings may incur charges.',
      'The CLI respects existing database paths and will not replace another active external provider. The marketplace pins a separate version. Choose one install method for a profile.',
    ],
    related: [
      {label: 'Hermes marketplace entry and version', href: 'https://hermesagent.com/marketplace/teresis'},
      {label: 'Share local memory with Claude Code and Codex', href: GUIDES.shared.slug},
      {label: 'Correct a fact and keep its history', href: GUIDES.corrections.slug},
      {label: 'Compare local memory options', href: 'compare'},
    ],
  },
  {
    ...GUIDES.shared,
    title: 'Shared MCP memory for Claude Code, Codex and Cursor | Teresis',
    description: 'Set up one local Teresis database for Claude Code, Codex and Cursor. Save a test fact, recall it from another client and check that the same ID comes back.',
    question: 'How can Claude Code, Codex and Cursor share project decisions?',
    answer: [
      'Run Teresis as an MCP server in each client and point them at the same local SQLite file. Codex and Cursor can then recall a fact that Claude Code saves in a shared scope.',
      'Teresis costs $0. Your assistants still have their own model costs. For a few rules that belong in Git, a short \`AGENTS.md\` file may be enough.',
    ],
    command: {
      label: 'Set up desktop clients on macOS or Linux',
      code: `${INSTALL}\n${SETUP_MCP}\nteresis doctor --proof`,
      note: 'The first command uses uv to install Teresis from PyPI. Setup configures detected clients. Add \`--dry-run\` to the setup command to preview changes. Doctor checks the file and launcher settings. Restart your clients to test live sharing.',
    },
    how: [
      {
        title: 'Save a disposable fact in Claude Code',
        body: 'Try “Use memory_remember to save Atlas uses port 4141 with key atlas.port in global. Show the record ID.” Use a fresh project name and key so the test cannot replace a real decision.',
      },
      {
        title: 'Check it from Codex or Cursor',
        body: 'In a fresh session ask “Use memory_recall to look up the Atlas port. Show the value, scope and ID.” Check the tool result for the same ID. You never gave this session the port.',
      },
      {
        title: 'Change it, then check the history',
        body: 'In Codex, save port 6600 with the same key and scope. Claude Code should now recall only 6600. Call \`memory_history\` with the key and scope to see both versions. Use \`memory_forget\` with the current ID to remove the test fact.',
      },
      {
        title: 'Include Hermes deliberately',
        body: 'Give setup, first Hermes activation and doctor the same absolute \`--db\` path. Hermes reads \`global\` from that file, but normally writes into its profile scopes. Those entries stay outside global recall. Existing profiles keep their database pin.',
      },
    ],
    evidence: {
      title: 'What we checked across three launchers',
      note: 'We ran the MCP commands generated by Teresis v0.6.5 for three empty client configurations. Each call started a fresh server process. This checks the protocol and saved settings without running the desktop apps.',
      rows: [
        {label: 'Launchers pointing to one SQLite file', value: '3 of 3'},
        {label: 'Other launchers returning the original ID', value: '2 of 2'},
        {label: 'Port after the correction', value: '6600'},
        {label: 'Active test facts after removal', value: '0'},
      ],
      source: {label: 'Repeat the cross-client check', href: `${GUIDE}#wire-every-agent-at-once-teresis-setup--teresis-doctor`},
    },
    limits: [
      'Setup does not import old chats. MCP clients save facts when they call a tool. Ask each agent to recall decisions before starting and to save changes with the same project key.',
      'Fresh setup uses the global scope. Use a project scope such as \`project/atlas\` for project-specific facts. It includes parent scopes such as global and skips sibling projects. Use separate files and permissions for confidential client work.',
      'Editing an existing Codex TOML configuration needs Python 3.11 or later, or \`tomli\` on Python 3.10. For separate laptops, use \`teresis sync\` with storage you control.',
    ],
    related: [
      {label: 'Keep client projects separate', href: GUIDES.projects.slug},
      {label: 'Sync memory between two computers', href: GUIDES.sync.slug},
      {label: 'Hermes memory and privacy settings', href: GUIDES.hermes.slug},
      {label: 'Correct an old decision without losing it', href: GUIDES.corrections.slug},
      {label: 'Compare MCP memory options', href: 'compare#local'},
      {label: 'Set up custom scopes and MCP clients', href: `${GUIDE}#mcp-claude-code-codex-cursor-omp-`},
    ],
  },
  {
    ...GUIDES.alternative,
    title: 'A claude-mem alternative with no model call on save | Teresis',
    description: 'Teresis and claude-mem both keep memory on your machine. claude-mem records sessions by itself; Teresis saves the facts your agent chooses and calls no model to do it.',
    question: 'What is an alternative to claude-mem?',
    answer: [
      'Teresis is a free, open-source alternative that keeps the facts your agent chooses to save in one local SQLite database, with no model call on save. If you want every session recorded and summarized without asking, claude-mem is built for that and Teresis is not.',
      'Teresis costs $0 and works with Claude Code, Codex, Cursor and Hermes Agent. Your assistants still have their own model costs.',
    ],
    command: {
      label: 'Try it beside what you use now',
      code: `${INSTALL}\n${SETUP_MCP}\nteresis doctor --proof`,
      note: 'Add \`--dry-run\` to the setup command to preview changes to your client settings. Restart the clients afterwards. Setup does not import claude-mem data.',
    },
    how: [
      {
        title: 'What gets saved',
        body: 'claude-mem uses hooks to pass tool activity to a local worker, where a second agent writes observations and a session summary. Over MCP, Teresis saves when the agent calls a memory tool.',
      },
      {
        title: 'When a fact changes',
        body: 'Give a fact a key, such as \`atlas.port\`. Saving a new value replaces the old one in recall and keeps both in history.',
      },
      {
        title: 'What you need',
        body: 'claude-mem runs on Node.js and Bun. Teresis needs Python 3.10 or later, and its default search needs no model or API key.',
      },
      {
        title: 'Which to choose',
        body: 'Choose claude-mem for a running record of your sessions. Choose Teresis for exact decisions you can correct and share between agents.',
      },
    ],
    limits: [
      'claude-mem details come from its README as read on 2026-12-22. Check the project for current behaviour.',
      'Teresis cannot remember a fact the agent never saves, and without optional embeddings it can miss a question worded very differently.',
      'We have not benchmarked Teresis against claude-mem.',
    ],
    related: [
      {label: 'claude-mem on GitHub', href: 'https://github.com/thedotmack/claude-mem'},
      {label: 'Share memory between Claude Code and Codex', href: GUIDES.shared.slug},
      {label: 'Compare other memory options', href: 'compare'},
    ],
  },
  {
    ...GUIDES.corrections,
    title: 'Correct an AI agent’s memory and keep the history | Teresis',
    description: 'Give a decision a stable key in Teresis. Save the new value, verify what your agent recalls and inspect earlier versions in the same project scope.',
    question: 'How do I stop my agent using a fact I already changed?',
    answer: [
      'Save the new value with the same key and scope in Teresis. Your agent can recall the current value and still inspect the old decision in history.',
      'For example, save each change of deployment day under \`atlas.deploy_day\`. Teresis updates the fact locally without asking a model to interpret the change.',
    ],
    command: {
      label: 'Try a correction in a temporary database',
      code: `db=$(mktemp) &&
teresis remember "Atlas deploys on Fridays" --db "$db" -s project/atlas --key atlas.deploy_day &&
teresis remember "Atlas deploys on Mondays" --db "$db" -s project/atlas --key atlas.deploy_day &&
teresis history --db "$db" -s project/atlas --key atlas.deploy_day`,
      note: 'With the Teresis CLI installed, run this in a macOS or Linux shell. The temporary file is separate from your usual store. In an agent, use \`memory_remember\` with a key or \`memory_update\` on the current ID.',
    },
    output: {
      label: 'The second value replaces the first. IDs vary between runs',
      lines: [
        'created a46b3d8c749f4d86',
        'superseded 19aed6a949c34fde (replaced a46b3d8c749f4d86)',
        'a46b3d8c749f4d86  [fact · project/atlas · key=atlas.deploy_day · SUPERSEDED]',
        '    Atlas deploys on Fridays',
        '19aed6a949c34fde  [fact · project/atlas · key=atlas.deploy_day]',
        '    Atlas deploys on Mondays',
        '    diff: -Fridays +Mondays',
      ],
    },
    how: [
      {
        title: 'Give a decision a stable key',
        body: 'A key such as user.editor or atlas.database names one fact. A new value under the same key supersedes the old one instead of sitting next to it.',
      },
      {
        title: 'Corrections without keys can work',
        body: 'An explicit correction such as “Actually, the port is 6600” can replace a matching fact. The rules can miss an implicit change. Use a key when you know which fact should change.',
      },
      {
        title: 'Old values stay out of the context',
        body: 'Superseded facts are not recalled. A saved conversation turn that quotes the replaced value, including a short echo such as "Noted, port 4400.", is left out of the injected context.',
      },
      {
        title: 'Look up a previous decision',
        body: 'teresis history and memory_history show every version, and recall with as_of answers what was believed at a given time.',
      },
    ],
    evidence: {
      title: 'What the repository measures',
      rows: [
        {label: 'Corrections, main set', value: '29/30'},
        {label: 'Corrections, holdout 1', value: '17/20'},
        {label: 'Corrections, holdout 2 (written before results)', value: '13/17'},
        {label: 'Integrity: current value shown first, Teresis', value: '6/6'},
        {label: 'Integrity: current value shown first, holographic / mem0 infer=False', value: '3/6 · 3/6'},
        {label: 'Integrity: stale conversation excerpt injected, Teresis / mem0', value: '0/3 · 3/3'},
      ],
      note: 'bench/corrections.py and bench/integrity.py, scored on exact strings with no LLM judge. The integrity grader ignores citation IDs when matching facts. These are the repository author\'s own scenarios.',
      source: {label: 'Correction tests and results', href: `${BENCHMARKS}#corrections`},
    },
    limits: [
      'For a migration, update the project instructions and any saved facts together. If the new database name appears alongside the old one without a key or a correction cue, both may remain active.',
      'Teresis cannot correct a fact the agent never saves. In Claude Code and Codex, writes happen when the agent calls the memory tools.',
      'Misses in the corrections sets are changes stated with no cue. No look-alike fact about a different subject was merged in any set.',
    ],
    related: [
      {label: 'Make Claude Code and Codex remember the same facts', href: GUIDES.shared.slug},
      {label: 'Agent memory with no LLM call on write', href: GUIDES.local.slug},
      {label: 'How the integrity benchmark works', href: `${BENCHMARKS}#integrity-does-memory-stay-honest`},
    ],
  },
  {
    ...GUIDES.local,
    title: 'Offline agent memory in Python with SQLite and no LLM | Teresis',
    description: 'Save, correct and reload a project fact in Python with Teresis. The default SQLite store works offline without a GPU, API key or embedding model.',
    question: 'How do I add offline memory to a Python agent without another model?',
    answer: [
      'Use Teresis with Python’s SQLite database and \`embedder=None\`. Save facts under a project scope and reopen the file whenever the agent restarts.',
      'Teresis costs $0. Once installed, it can save and search facts offline without an API key, GPU or model download.',
    ],
    command: {
      label: 'Install and test in an empty folder',
      code: `(
set -e
python3 -m venv .venv
. .venv/bin/activate
python -m ${PIP_INSTALL}
python - <<'PY'
from teresis import MemoryStore

store = MemoryStore("atlas.db", embedder=None)
store.remember("Atlas uses port 4400", scope="project/atlas", key="atlas.port")
store.remember("Atlas uses port 6600", scope="project/atlas", key="atlas.port")
store.close()
PY
python - <<'PY'
from teresis import MemoryStore

store = MemoryStore("atlas.db", embedder=None)
hits = store.recall("Atlas port", scope="project/atlas")
for hit in hits:
    print(hit.content)
store.close()
PY
)`,
      note: 'Use a macOS or Linux shell with Python 3.10+ and SQLite FTS5. Installation needs network access. The second process should print only “Atlas uses port 6600”. The test creates a virtual environment and an atlas.db file in this folder.',
    },
    how: [
      {
        title: 'Keep a project scope',
        body: 'Use the same project name when saving and searching. A search in \`project/atlas\` also checks \`project\` and \`global\`. For a client that needs isolation, use a separate database with its own file permissions.',
      },
      {
        title: 'Check the old value',
        body: 'Before closing the store, call \`store.history(scope="project/atlas", key="atlas.port")\`. Both versions are there. Normal recall leaves the superseded value out.',
      },
      {
        title: 'Search by words',
        body: 'The default search uses SQLite FTS5 and typo matching. An embedding model can help with paraphrases if your questions rarely share words with the saved facts.',
      },
      {
        title: 'Pass the result to the agent',
        body: 'Select the relevant text from the hits and add it to your agent’s context. The agent can still use a remote model, which will receive the text you include.',
      },
    ],
    evidence: {
      title: 'What the repository measures',
      rows: [
        {label: 'Model calls per write, Teresis no model', value: '0'},
        {label: 'Model calls per write, mem0 2.2.1 infer=False (embedding)', value: '1.005'},
        {label: '200-fact run: write LLM calls, Teresis / mem0 infer=True', value: '0 · 88'},
        {label: '200-fact run: ingest time, Teresis no model / mem0 infer=True', value: '23 s · 321 s'},
        {label: 'LoCoMo retrieval top-5 recall, Teresis no model', value: '0.693'},
        {label: 'LoCoMo retrieval recall_any@5, mem0 OSS hybrid infer=False', value: '0.564'},
      ],
      note: 'In one 200-fact run, Mem0 with infer=True matched Teresis on accuracy among answered questions. Their write costs differed. The separate LoCoMo retrieval test covered 1,536 questions.',
      source: {label: 'Benchmark methods and results', href: `${BENCHMARKS}#benchmarks-at-a-glance`},
    },
    limits: [
      'Without embeddings, paraphrased questions are harder. On LongMemEval_s recall_all@10, no-model Teresis scored 0.89 and 0.95 with the all-minilm embedding model.',
      'The Python example stores explicit facts. It does not read or summarize conversations on its own.',
      'If you opt into hosted embeddings, the endpoint receives text. Avoid saving credentials. Built-in redaction can miss them.',
    ],
    related: [
      {label: 'Make Claude Code and Codex remember the same facts', href: GUIDES.shared.slug},
      {label: 'Stop an agent using a fact you already changed', href: GUIDES.corrections.slug},
      {label: 'Python install and API guide', href: `${GUIDE}#python`},
      {label: 'Compare Teresis with Mem0, Zep, Letta and others', href: 'compare'},
    ],
  },
  {
    ...GUIDES.projects,
    title: 'How to keep AI memory separate by client project | Teresis',
    description: 'Test two project scopes in local SQLite with Teresis. See why Claude Code and Codex need separate files and access controls for confidential client work.',
    question: 'How do I keep my coding assistant from mixing up client projects?',
    answer: [
      'For unrelated projects, use a Teresis scope per project. A search in `project/atlas` can include shared facts from `project` and `global`, but skips its sibling `project/kestrel`.',
      'For confidential clients, give each client a separate database and restrict which files each assistant can open. A scope filters recall. Anyone with direct file access can still read the database.',
    ],
    command: {
      label: 'Try two clients with the same key',
      code: `from teresis import MemoryStore

with MemoryStore(":memory:", embedder=None) as store:
    for project, port in (("atlas", 4400), ("kestrel", 6600)):
        store.remember(f"API port is {port}", scope=f"project/{project}", key="api.port")
    for project in ("atlas", "kestrel"):
        hits = store.recall("API port", scope=f"project/{project}")
        for hit in hits:
            print(project, hit.content)`,
      note: 'In a Python virtual environment, run `pip install teresis` and paste the example into a Python script. The in-memory test leaves your saved facts alone. Expect only 4400 for Atlas and only 6600 for Kestrel.',
    },
    how: [
      {title: 'Choose the scope on every call', body: 'Fresh MCP setup uses `global`. Ask Claude Code or Codex to use `project/atlas` for both memory_remember and memory_recall. Check the returned scope before relying on the value.'},
      {title: 'Keep shared facts general', body: 'A formatting preference may belong in global. A client’s port belongs in the project. Saving a new port under the same key and scope updates that project’s current value.'},
      {title: 'Check a second session', body: 'Start a clean session in Kestrel. Ask for the API port without putting either number in the prompt. Inspect the tool result and confirm the scope and value together.'},
    ],
    limits: [
      'An assistant that can choose any scope can ask for the wrong project. Use client grants to limit MCP access and operating system permissions to protect separate files.',
      'The example tests SQLite recall in Python. It does not configure your editor or clear its existing chat context.',
    ],
    related: [
      {label: 'Configure MCP client grants', href: `${GUIDE}#owner-control-which-agents-may-read-or-write-what`},
      {label: 'Share facts across coding assistants', href: GUIDES.shared.slug},
      {label: 'Keep a correction between restarts', href: GUIDES.local.slug},
    ],
  },
  {
    ...GUIDES.sync,
    title: 'Sync AI agent memory between two computers, no cloud | Teresis',
    description: 'Move what your AI agents remember between a laptop and a desktop as an encrypted file. Teresis merges both copies, keeps the newer value and its history.',
    question: 'How do I sync what my AI assistant remembers between my laptop and desktop without a cloud service?',
    answer: [
      'Keep a Teresis database on each computer and exchange encrypted bundles with \`teresis sync\`. Importing a bundle merges it, so facts saved on either computer survive.',
      'Teresis costs $0 and has no hosted service. If your assistant only uses Markdown notes, syncing that folder with Syncthing or Git is simpler.',
    ],
    command: {
      label: 'Export on the laptop, import on the desktop',
      code: `# Both computers: set the same secret, 32 random bytes or more
export TERESIS_SYNC_KEY="paste-your-shared-secret"

# Laptop
teresis sync export --out teresis.bundle.json

# Copy the file across, then on the desktop
teresis sync import --in teresis.bundle.json --dry-run
teresis sync import --in teresis.bundle.json`,
      note: 'Create the secret once with \`openssl rand -hex 32\` and keep it in a password manager. Carry the bundle on a USB stick, in a synced folder or over SSH. \`--dry-run\` shows the counts without changing the database.',
    },
    output: {
      label: 'A port saved on the laptop, corrected on the desktop, then synced back',
      lines: [
        '$ teresis sync import --in desktop.bundle.json',
        '{"inserted": 1, "updated": 1, "skipped": 0, "superseded": 0, "forgotten": 0, "kept_newer": 0}',
        '$ teresis recall "Atlas port" -s project/atlas',
        '128fa8a4ccfa4e0f  [fact · project/atlas · key=atlas.port · 1.000]',
        '    Atlas uses port 6600',
        '$ teresis history -s project/atlas --key atlas.port',
        '9073c6e689ea459f  [fact · project/atlas · key=atlas.port · SUPERSEDED]',
        '    Atlas uses port 4400',
        '128fa8a4ccfa4e0f  [fact · project/atlas · key=atlas.port]',
        '    Atlas uses port 6600',
        '    diff: -4400 +6600',
      ],
    },
    how: [
      {
        title: 'Do not sync the live database file',
        body: 'Syncthing, Dropbox and similar tools can copy a SQLite file halfway through a write. Sync the exported bundle instead and let each computer keep its own database.',
      },
      {
        title: 'Use SSH if one computer can reach the other',
        body: 'Run \`teresis sync push --to desktop:/path/teresis.bundle.json\` to send a bundle, and \`teresis sync pull --from desktop:/path/teresis.bundle.json\` to fetch and merge one.',
      },
      {
        title: 'Changed facts keep the newer value',
        body: 'When both computers changed the same key, the later edit wins and history keeps the other value. Keep both clocks set automatically, because the edit time decides.',
      },
      {
        title: 'Share one project only',
        body: 'Add \`--scope project/atlas\` to the export to leave everything else out. Repeat \`--scope\` for more projects.',
      },
    ],
    evidence: {
      title: 'What we checked with two databases',
      note: 'We ran Teresis 0.8.5 from PyPI with two separate database files on one Linux computer. This checks export, import and merging. It does not test an SSH transfer between two computers.',
      rows: [
        {label: 'Port on the second database after the first import', value: '4400'},
        {label: 'Port on the first database after the correction came back', value: '6600'},
        {label: 'Changes when the same bundle was imported again', value: '0'},
        {label: 'Import with the wrong secret', value: 'Refused'},
      ],
      source: {label: 'Sync commands and bundle format', href: `${GUIDE}#sync-between-machines-teresis-sync`},
    },
    limits: [
      'Sync is manual. Schedule the commands yourself if you want it to run on its own.',
      'Teresis syncs its own database. It cannot reach memory stored inside ChatGPT, Claude.ai or another hosted app.',
      'Anyone with both the bundle and the secret can read it. If you lose the secret, export a new bundle from a computer that still has the database.',
    ],
    related: [
      {label: 'Make Claude Code and Codex remember the same facts', href: GUIDES.shared.slug},
      {label: 'Correct a fact and keep its history', href: GUIDES.corrections.slug},
      {label: 'Compare local memory tools', href: 'alternatives'},
    ],
  },
];
