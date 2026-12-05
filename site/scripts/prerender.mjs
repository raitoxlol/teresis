import {mkdirSync, readdirSync, readFileSync, writeFileSync} from 'node:fs';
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

const SITE = 'https://www.raitox.tech/teresis';
const HOME_URL = SITE;
const COMPARE_URL = `${SITE}/compare`;
const GITHUB = 'https://github.com/raitoxlol/teresis';
const homeTitle = 'Teresis: local long-term memory for AI agents';
const homeDescription = 'One SQLite file shared by Hermes, Claude Code, Codex and other MCP clients. Facts keep their history, and writes make zero LLM calls.';

// One graph per page: the page itself, plus the application and its source code, which keep
// stable ids so both pages describe the same entities.
function jsonLd({url, name, description}) {
  const graph = [
    {
      '@type': 'WebPage',
      '@id': `${url}#webpage`,
      url,
      name,
      description,
      inLanguage: 'en',
      about: {'@id': `${HOME_URL}#software`},
    },
    {
      '@type': 'SoftwareApplication',
      '@id': `${HOME_URL}#software`,
      name: 'Teresis',
      description: 'Local long-term memory for AI agents. Memory lives in one SQLite file shared by Hermes Agent, Claude Code, Codex and other MCP clients. Writes are deterministic and make zero LLM calls, and keyed facts keep their history.',
      url: HOME_URL,
      applicationCategory: 'DeveloperApplication',
      operatingSystem: 'Linux, macOS, Windows',
      softwareRequirements: 'Python 3.10 or later',
      license: 'https://www.apache.org/licenses/LICENSE-2.0',
      isAccessibleForFree: true,
      offers: {'@type': 'Offer', price: '0', priceCurrency: 'USD'},
      image: `${SITE}/og-card.png`,
      sameAs: [GITHUB, 'https://pypi.org/project/teresis/'],
    },
    {
      '@type': 'SoftwareSourceCode',
      '@id': `${GITHUB}#source`,
      name: 'Teresis',
      description: 'Source code for Teresis, a local, zero-dependency long-term memory provider for AI agents built on SQLite FTS5 with optional vectors and an MCP server.',
      codeRepository: GITHUB,
      url: GITHUB,
      programmingLanguage: 'Python',
      runtimePlatform: 'Python 3.10+',
      license: 'https://www.apache.org/licenses/LICENSE-2.0',
      targetProduct: {'@id': `${HOME_URL}#software`},
    },
  ];
  const json = JSON.stringify({'@context': 'https://schema.org', '@graph': graph}).replace(/</g, '\\u003c');
  return `<script type="application/ld+json">${json}</script>`;
}

function addHead(html, markup) {
  if (!html.includes('</head>')) throw new Error('missing </head>');
  return html.replace('</head>', `${markup}\n</head>`);
}

const homeHtml = addHead(inject(template, renderHome()), jsonLd({url: HOME_URL, name: homeTitle, description: homeDescription}));
writeFileSync(templatePath, homeHtml);

const compareTitle = 'Teresis vs Mem0, Zep and Letta: honest comparison';
const compareDescription = 'A factual comparison of Teresis with Mem0, Zep, Letta and Basic Memory: local SQLite memory, deterministic writes, scopes, history, trade-offs and when another system fits better.';
let compare = inject(template, renderCompare());
compare = replaceAllOnce(compare, [
  [`<title>${homeTitle}</title>`, `<title>${compareTitle}</title>`],
  [`<meta name="description" content="${homeDescription}">`, `<meta name="description" content="${compareDescription}">`],
  [`<meta property="og:description" content="${homeDescription}">`, `<meta property="og:description" content="${compareDescription}">`],
  [`<meta property="og:title" content="${homeTitle}">`, `<meta property="og:title" content="${compareTitle}">`],
  [`<meta name="twitter:title" content="${homeTitle}">`, `<meta name="twitter:title" content="${compareTitle}">`],
  [`<meta name="twitter:description" content="${homeDescription}">`, `<meta name="twitter:description" content="${compareDescription}">`],
  [`<link rel="canonical" href="${HOME_URL}">`, `<link rel="canonical" href="${COMPARE_URL}">`],
  [`<meta property="og:url" content="${HOME_URL}">`, `<meta property="og:url" content="${COMPARE_URL}">`],
], 'comparison page');
compare = addHead(compare, jsonLd({url: COMPARE_URL, name: compareTitle, description: compareDescription}));

// The comparison is complete as static HTML. Drop only the React application bundle; public
// enhancement scripts (navigation, forms and motion) remain available.
compare = compare.replace(/\n?\s*<script type="module" crossorigin src="\/teresis\/app\/index-[^"]+\.js"><\/script>/, '');
const analyticsChunk = readdirSync(resolve(root, 'dist/app')).find((file) => /^analytics-[\w-]+\.js$/.test(file));
if (!analyticsChunk) throw new Error('dist/app is missing the analytics entry chunk');
const enhancementTags = [
  '<script type="module" src="/teresis/assets/system.js"></script>',
  `<script type="module" src="/teresis/app/${analyticsChunk}"></script>`,
].join('\n');
compare = compare.replace('</body>', `${enhancementTags}\n</body>`);

const comparePath = resolve(root, 'dist/compare/index.html');
mkdirSync(dirname(comparePath), {recursive: true});
writeFileSync(comparePath, compare);

for (const [file, needle] of [
  [templatePath, 'Tell your agents once'],
  [comparePath, 'Teresis vs Mem0, Zep and Letta'],
]) {
  const html = readFileSync(file, 'utf8');
  if (!html.includes(needle)) throw new Error(`${file} is missing expected prerendered text: ${needle}`);
}

console.log('Prerendered dist/index.html and dist/compare/index.html');
