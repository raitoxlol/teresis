import {mkdirSync, readFileSync, writeFileSync} from 'node:fs';
import {dirname, resolve} from 'node:path';
import {pathToFileURL} from 'node:url';

const root = resolve(import.meta.dirname, '..');
const templatePath = resolve(root, 'dist/index.html');
const template = readFileSync(templatePath, 'utf8');
const rootMarker = '<div id="root"></div>';

if (!template.includes(rootMarker)) {
  throw new Error('dist/index.html does not contain the expected empty React root');
}

const serverEntry = pathToFileURL(resolve(root, 'dist-server/entry-server.js')).href;
const {renderHome, renderCompare} = await import(serverEntry);

function inject(templateHtml, appHtml) {
  const html = templateHtml.replace(rootMarker, `<div id="root">${appHtml}</div>`);
  if (html === templateHtml) throw new Error('React root injection failed');
  return html;
}

function replaceAllOnce(html, pairs, page) {
  let out = html;
  for (const [from, to] of pairs) {
    if (!out.includes(from)) throw new Error(`${page}: missing expected head markup: ${from}`);
    out = out.replace(from, to);
  }
  return out;
}

const homeHtml = inject(template, renderHome());
writeFileSync(templatePath, homeHtml);

const compareTitle = 'Teresis vs Mem0, Zep and Letta: honest comparison';
const compareDescription = 'A factual comparison of Teresis with Mem0, Zep, Letta and Basic Memory: local SQLite memory, deterministic writes, scopes, history, trade-offs and when another system fits better.';
let compare = inject(template, renderCompare());
compare = replaceAllOnce(compare, [
  ['<title>Teresis: local long-term memory for AI agents</title>', `<title>${compareTitle}</title>`],
  ['<meta name="description" content="One SQLite file shared by Hermes, Claude Code, Codex and other MCP clients. Facts keep their history, and writes make zero LLM calls.">', `<meta name="description" content="${compareDescription}">`],
  ['<meta property="og:description" content="One SQLite file shared by Hermes, Claude Code, Codex and other MCP clients. Facts keep their history, and writes make zero LLM calls.">', `<meta property="og:description" content="${compareDescription}">`],
  ['<meta property="og:title" content="Teresis: local long-term memory for AI agents">', `<meta property="og:title" content="${compareTitle}">`],
  ['<link rel="canonical" href="https://www.raitox.tech/teresis/">', '<link rel="canonical" href="https://www.raitox.tech/teresis/compare/">'],
  ['<meta property="og:url" content="https://www.raitox.tech/teresis/">', '<meta property="og:url" content="https://www.raitox.tech/teresis/compare/">'],
], 'comparison page');

// The comparison is complete as static HTML (the menu is a <details> element and the release-notes
// form posts without JavaScript), so drop the React application bundle.
const bundle = /\n?\s*<script type="module" crossorigin src="\/teresis\/app\/index-[^"]+\.js"><\/script>/;
if (!bundle.test(compare)) throw new Error('comparison page: React bundle tag not found');
compare = compare.replace(bundle, '');

const comparePath = resolve(root, 'dist/compare/index.html');
mkdirSync(dirname(comparePath), {recursive: true});
writeFileSync(comparePath, compare);

for (const [file, needle] of [
  [templatePath, 'memory for <em>AI agents</em>'],
  [comparePath, 'Teresis vs Mem0, Zep and Letta'],
]) {
  const html = readFileSync(file, 'utf8');
  if (!html.includes(needle)) throw new Error(`${file} is missing expected prerendered text: ${needle}`);
}

console.log('Prerendered dist/index.html and dist/compare/index.html');
