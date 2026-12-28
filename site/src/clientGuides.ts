import type {AnswerPageData} from './answers';
import {GUIDE, INSTALL} from './data';
import {GUIDES} from './guideLinks';

const clients = [
  {name: 'Claude Code', id: 'claude-code', file: '~/.claude.json', hint: 'Run Claude Code once. If a project already has its own Teresis connection, check which one the project uses.'},
  {name: 'Codex', id: 'codex', file: '~/.codex/config.toml', hint: 'Open Codex once. To update an existing settings file, use Python 3.11 or newer, or install tomli alongside Teresis on Python 3.10.'},
  {name: 'Cursor', id: 'cursor', file: '~/.cursor/mcp.json', hint: 'Open Cursor once. Check that Teresis is enabled in the MCP settings and allow the memory tools when prompted.'},
];

export const clientGuides: AnswerPageData[] = clients.map(({name, id, file, hint}) => ({
  slug: `${id}-memory-setup`,
  label: `Set up ${name}`,
  title: `Local memory for ${name} with Teresis | MCP setup`,
  description: `Set up Teresis in ${name}. Save a made-up meeting day, check it in a new chat and change it without losing the old date.`,
  question: `How can ${name} remember a fact in a new chat?`,
  answer: [
    `Connect ${name} to Teresis with MCP, the link that lets your assistant use memory tools. Saved facts stay in a file on your computer.`,
    `Open ${name} once, then quit it. On a Mac or Linux computer with uv installed, paste these lines into Terminal. Skip the first line if you already have Teresis.`,
  ],
  command: {
    label: '1. Install and preview',
    code: `${INSTALL}\nteresis setup --only ${id} --dry-run`,
    note: `The preview leaves your settings alone. Look for ${name} and \`${file}\`. If it says “skipped”, stop here. ${hint} If you already have custom settings, save a copy before continuing.`,
  },
  connect: `teresis setup --only ${id}\nteresis doctor --proof`,
  how: [
    {title: '3. Save a pretend meeting', body: `Reopen ${name}. Use a name and key you have never saved before. Try this in chat. “Use memory_remember to save Lime Kite meets Friday in global with key lime-kite.day. Show the record ID.” Keep that ID so you can check it later.`},
    {title: '4. Ask in a new chat', body: '“Use memory_recall to find the Lime Kite meeting day. Show the day and record ID.” Look for Friday and the same ID. If you changed the meeting name, use your new name and key throughout.'},
    {title: '5. Change the day', body: '“Use memory_remember to change Lime Kite to Saturday with the same key lime-kite.day in global. Then use memory_history for that key and scope.” History should show both days. In a new chat, ask only the question from step 4. Expect Saturday and keep the new ID.'},
    {title: '6. Finish the test', body: '“Use memory_forget on the current Lime Kite test record ID only.” Check the new ID before approving. This also deletes the earlier versions of this test fact. If another app missed the meeting, compare the file paths shown by doctor and check that both apps read global.'},
  ],
  limits: [
    'Use made-up facts. Other tools that read global in this database can see them. Your assistant may send recalled text to its model.',
    'Setup changes the Teresis connection for this app. It does not import earlier chats. Use a separate file with restricted access for private client work.',
  ],
  related: [
    {label: 'Use the same file in another app', href: GUIDES.shared.slug},
    {label: 'See the setup and doctor commands', href: `${GUIDE}#wire-every-agent-at-once-teresis-setup--teresis-doctor`},
    {label: 'Install uv', href: 'https://docs.astral.sh/uv/getting-started/installation/'},
  ],
}));
