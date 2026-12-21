import {mkdirSync, readdirSync, readFileSync, writeFileSync} from 'node:fs';
import {dirname, resolve} from 'node:path';
import {pathToFileURL} from 'node:url';

const root = resolve(import.meta.dirname, '..');
const templatePath = resolve(root, 'dist/index.html');
let template = readFileSync(templatePath, 'utf8');
const rootMarker = '<div id="root"></div>';

if (!template.includes(rootMarker)) {
  throw new Error('dist/index.html does not contain the expected empty React root');
}

const serverEntry = pathToFileURL(resolve(root, 'dist-server/entry-server.js')).href;
const {
  seasonal, seasonKey, renderHome, renderCompare, renderBenchmarks, renderQuestions, renderAnswer,
  renderPricing, renderVsMem0, renderAlternatives,
  ANSWERS, FAQ, HOME_FAQ, WHAT_IS, RELEASE, ARCH_TABLES, BENCH_FAQ, PARTS, REPRO,
  PRICING_FAQ, VS_MEM0_FAQ, ALTERNATIVES_FAQ,
} = await import(serverEntry);
const card = seasonal ? 'og-winter.png' : 'og-card.png';
const poster = seasonal ? 'winter-north-pier.webp' : 'north-pier.webp';
if (seasonal) {
  // Set before first paint, so a visitor who turned Christmas off never sees it flash.
  template = template.replace('<head>', `<head>\n<script>try{if(sessionStorage.getItem('${seasonKey}')==='default')throw 0;document.documentElement.setAttribute('data-christmas','')}catch(e){if(e!==0)document.documentElement.setAttribute('data-christmas','')}</script>`);
  template = template.replaceAll('/og-card.png', `/${card}`)
    .replaceAll(/("(?:og|twitter):image:alt" content=")[^"]+/g, '$1Teresis. Hermes Agent remembers. Christmas trees, a red cottage and winter berries in a snowy meadow.');
}
const asFaq = (items) => items.map(({q, a}) => ({question: q, answer: a.replace(/`/g, '')}));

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
const homeTitle = template.match(/<title>([^<]+)<\/title>/)?.[1];
const homeDescription = template.match(/<meta name="description" content="([^"]+)">/)?.[1];
if (!homeTitle || !homeDescription) throw new Error('Missing home page title or description');
const pageUrls = new Set([HOME_URL]);
const BENCHMARKS_URL = `${SITE}/benchmarks`;
const BENCHMARKS_MODIFIED = '2026-12-20';
const stripTicks = (text) => text.replace(/`/g, '');
const FEATURES = [
  'Optional search of local Hermes Agent, Claude Code and Codex conversations with message references',
  'Local SQLite FTS5 search with no model or API key',
  'Zero LLM calls when saving a memory',
  ...PARTS.map((part) => `${part.title}: ${stripTicks(part.facts.join('; '))}`),
  'MCP server for Claude Code, Codex and Cursor; memory provider for Hermes Agent',
];

// One graph per page: the page itself, plus the application and its source code, which keep
// stable ids so both pages describe the same entities.
function jsonLd({url, name, description, faq, extra = []}) {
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
      alternateName: 'Teresis (AI agent memory)',
      description: 'Teresis is a free, open-source memory provider for Hermes Agent and an MCP server for Claude Code, Codex and Cursor. It saves facts and their history in local SQLite without an LLM call.',
      url: HOME_URL,
      applicationCategory: 'DeveloperApplication',
      operatingSystem: 'Linux, macOS',
      softwareRequirements: 'Python 3.10 or later',
      license: 'https://www.apache.org/licenses/LICENSE-2.0',
      isAccessibleForFree: true,
      offers: {'@type': 'Offer', price: 0, priceCurrency: 'USD'},
      image: `${SITE}/${card}`,
      softwareVersion: RELEASE.version.replace(/^v/, ''),
      dateModified: RELEASE.date,
      downloadUrl: RELEASE.pypi,
      installUrl: `${HOME_URL}#install`,
      sameAs: [GITHUB, 'https://pypi.org/project/teresis/', 'https://hermesagent.com/marketplace/teresis'],
      featureList: FEATURES,
    },
    {
      '@type': 'SoftwareSourceCode',
      '@id': `${GITHUB}#source`,
      name: 'Teresis',
      description: 'Source code for Teresis, local memory for Hermes Agent and MCP clients. It keeps facts and their history in SQLite, searches past conversations and offers optional C++ tools for tracking changes.',
      codeRepository: GITHUB,
      url: GITHUB,
      programmingLanguage: 'Python',
      runtimePlatform: 'Python 3.10+',
      license: 'https://www.apache.org/licenses/LICENSE-2.0',
      targetProduct: {'@id': `${HOME_URL}#software`},
    },
  ];
  if (url === HOME_URL) {
    graph.push({
      '@type': 'VideoObject',
      '@id': `${SITE}#release`,
      name: 'Teresis 0.7 · Friday or Saturday?',
      description: 'Compare an Atlas checkpoint, ask where to meet and open the cited record to see which time changed.',
      thumbnailUrl: `${SITE}/release/${poster}`,
      contentUrl: `${SITE}/release/teresis-0.7.0.mp4`,
      uploadDate: '2026-12-13',
      duration: 'PT33S',
      inLanguage: 'en',
      about: {'@id': `${SITE}#software`},
    });
  }
  if (url !== HOME_URL) {
    graph[0].breadcrumb = {'@id': `${url}#breadcrumb`};
    graph.push({
      '@type': 'BreadcrumbList',
      '@id': `${url}#breadcrumb`,
      itemListElement: [
        {'@type': 'ListItem', position: 1, name: 'Teresis', item: HOME_URL},
        {'@type': 'ListItem', position: 2, name, item: url},
      ],
    });
  }
  graph.push(...extra);
  if (faq) {
    graph.push({
      '@type': 'FAQPage',
      '@id': `${url}#faq`,
      url,
      isPartOf: {'@id': `${url}#webpage`},
      mainEntity: (Array.isArray(faq) ? faq : [faq]).map((item) => ({'@type': 'Question', name: item.question, acceptedAnswer: {'@type': 'Answer', text: item.answer}})),
    });
  }
  const json = JSON.stringify({'@context': 'https://schema.org', '@graph': graph}).replace(/</g, '\\u003c');
  return `<script type="application/ld+json">${json}</script>`;
}

function addHead(html, markup) {
  if (!html.includes('</head>')) throw new Error('missing </head>');
  return html.replace('</head>', `${markup}\n</head>`);
}

const homeHtml = addHead(inject(template, renderHome()), jsonLd({url: HOME_URL, name: homeTitle, description: homeDescription, faq: asFaq([WHAT_IS, ...HOME_FAQ])}));
writeFileSync(templatePath, homeHtml);

const escapeAttr = (text) => text.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const analyticsChunk = readdirSync(resolve(root, 'dist/app')).find((file) => /^analytics-[\w-]+\.js$/.test(file));
if (!analyticsChunk) throw new Error('dist/app is missing the analytics entry chunk');

// Copy buttons on static pages: no React, so a few lines of plain script.
const copyScript = `<script>document.addEventListener('click',async(e)=>{const b=e.target.closest('[data-copy]');if(!b)return;const t=b.getAttribute('data-copy');try{await navigator.clipboard.writeText(t)}catch{const a=document.createElement('textarea');a.value=t;a.style.position='fixed';a.style.opacity='0';document.body.append(a);a.select();document.execCommand('copy');a.remove()}const l=b.textContent;b.textContent='Copied';setTimeout(()=>{b.textContent=l},1600)})</script>`;

// A static page under /teresis/<slug>: its own title, description and canonical, the shared
// JSON-LD graph, and no React bundle. Public enhancement scripts (navigation, forms) remain.
function staticPage({slug, title, description, appHtml, faq, copy, extra}) {
  const url = `${SITE}/${slug}`;
  if (pageUrls.has(url)) throw new Error(`Duplicate page URL: ${url}`);
  pageUrls.add(url);
  const t = escapeAttr(title);
  const d = escapeAttr(description);
  let html = inject(template, appHtml);
  html = replaceAllOnce(html, [
    [`<title>${homeTitle}</title>`, `<title>${t}</title>`],
    [`<meta name="description" content="${homeDescription}">`, `<meta name="description" content="${d}">`],
    [`<meta property="og:description" content="${homeDescription}">`, `<meta property="og:description" content="${d}">`],
    [`<meta property="og:title" content="${homeTitle}">`, `<meta property="og:title" content="${t}">`],
    [`<meta name="twitter:title" content="${homeTitle}">`, `<meta name="twitter:title" content="${t}">`],
    [`<meta name="twitter:description" content="${homeDescription}">`, `<meta name="twitter:description" content="${d}">`],
    [`<link rel="canonical" href="${HOME_URL}">`, `<link rel="canonical" href="${url}">`],
    [`<meta property="og:url" content="${HOME_URL}">`, `<meta property="og:url" content="${url}">`],
  ], slug);
  html = addHead(html, jsonLd({url, name: title, description, faq, extra}));
  const before = html;
  html = html.replace(/\n?\s*<script type="module" crossorigin src="\/teresis\/app\/index-[^"]+\.js"><\/script>/, '');
  if (html === before) throw new Error(`${slug}: React bundle tag not found`);
  const tags = [
    '<script type="module" src="/teresis/assets/system.js"></script>',
    `<script type="module" src="/teresis/app/${analyticsChunk}"></script>`,
  ];
  if (copy) tags.push(copyScript);
  if (seasonal) tags.push(`<script>
    try {
      if (sessionStorage.getItem('${seasonKey}') === 'default') {
        document.querySelectorAll('[data-default-src]').forEach(img => img.src = img.dataset.defaultSrc);
      }
    } catch {}
  </script>`);
  html = html.replace('</body>', `${tags.join('\n')}\n</body>`);
  const path = resolve(root, `dist/${slug}/index.html`);
  mkdirSync(dirname(path), {recursive: true});
  writeFileSync(path, html);
  return path;
}

const compareTitle = 'Teresis vs Mem0, Zep, Basic Memory and Hermes memory plugins';
const compareDescription = 'Compare free local agent memory with hosted tools. See which tools store notes, track changing facts or extract memories, with two retrieval tests.';
const comparePath = staticPage({slug: 'compare', title: compareTitle, description: compareDescription, appHtml: renderCompare()});

// Each architecture table is a Dataset whose distribution is the write-up it was copied from, and
// the page is a TechArticle whose reproduction steps are a HowTo, so answer engines can cite both.
const benchmarksTitle = 'Teresis benchmarks | Session search, saved facts and C++ storage';
const benchmarksDescription = 'See how often Teresis finds the messages needed for a question. Compare search methods, check latency and storage, and reproduce the LoCoMo10 and RULER tests.';
const benchmarksExtra = [
  {
    '@type': 'TechArticle',
    '@id': `${BENCHMARKS_URL}#article`,
    headline: benchmarksTitle,
    description: benchmarksDescription,
    url: BENCHMARKS_URL,
    inLanguage: 'en',
    dateModified: BENCHMARKS_MODIFIED,
    isPartOf: {'@id': `${BENCHMARKS_URL}#webpage`},
    about: {'@id': `${HOME_URL}#software`},
    proficiencyLevel: 'Expert',
    dependencies: 'Linux, Python 3.12, fastembed 0.10.0, onnxruntime 1.32.0, numpy 2.5.5',
    hasPart: ARCH_TABLES.map((table) => ({'@id': `${BENCHMARKS_URL}#${table.id}`})),
    citation: [...new Set(ARCH_TABLES.map((table) => table.source.href))],
  },
  ...ARCH_TABLES.map((table) => ({
    '@type': 'Dataset',
    '@id': `${BENCHMARKS_URL}#${table.id}`,
    name: `Teresis: ${table.title}`,
    description: stripTicks([
      table.note,
      ...table.rows.map(({label, cells}) => `${label}: ${cells.map((value, index) => `${table.columns[index + 1]}: ${value}`).join('; ')}.`),
    ].join(' ')),
    url: `${BENCHMARKS_URL}#${table.id}`,
    creator: {'@type': 'Organization', name: 'Teresis contributors', url: GITHUB},
    license: 'https://www.apache.org/licenses/LICENSE-2.0',
    isAccessibleForFree: true,
    isBasedOn: table.source.href,
    variableMeasured: table.columns.slice(1),
    measurementTechnique: table.repro ? stripTicks(REPRO.find((step) => step.id === table.repro).code) : table.source.href,
    distribution: {'@type': 'DataDownload', encodingFormat: 'text/markdown', contentUrl: table.source.href},
  })),
  {
    '@type': 'HowTo',
    '@id': `${BENCHMARKS_URL}#reproduce`,
    name: 'Reproduce the Teresis offline benchmarks',
    url: `${BENCHMARKS_URL}#reproduce`,
    tool: ['Python 3.12', 'SQLite FTS5', 'BGE-small ONNX (BAAI/bge-small-en-v1.5)'],
    step: REPRO.map((step, index) => ({
      '@type': 'HowToStep',
      position: index + 1,
      name: step.label,
      url: `${BENCHMARKS_URL}#${step.id}`,
      text: step.code,
    })),
  },
];
const benchmarksPath = staticPage({
  slug: 'benchmarks',
  title: benchmarksTitle,
  description: benchmarksDescription,
  appHtml: renderBenchmarks(),
  faq: asFaq(BENCH_FAQ),
  copy: true,
  extra: benchmarksExtra,
});
const questionsPath = staticPage({
  slug: 'questions',
  title: 'Teresis pricing, installation, privacy and supported agents',
  description: 'Teresis costs $0. Learn what runs locally, when model costs apply and how to set up Hermes Agent, Claude Code, Codex or Cursor.',
  appHtml: renderQuestions(),
  faq: asFaq(FAQ),
});

const pricingPath = staticPage({
  slug: 'pricing',
  title: 'Teresis (AI agent memory) pricing: $0 and open source',
  description: 'Teresis costs $0 under Apache 2.0. There is no subscription or hosted tier. See when third-party model or embedding charges can apply.',
  appHtml: renderPricing(),
  faq: asFaq(PRICING_FAQ),
});

const vsMem0Path = staticPage({
  slug: 'vs-mem0',
  title: 'Teresis vs Mem0: local memory, extraction and retrieval',
  description: 'Compare Teresis with Mem0 OSS and hosted Mem0. See what the LoCoMo10 and LongMemEval retrieval tests measured and what they did not.',
  appHtml: renderVsMem0(),
  faq: asFaq(VS_MEM0_FAQ),
});

const alternativesPath = staticPage({
  slug: 'alternatives',
  title: 'Open-source local alternatives to Mem0, Zep and Basic Memory',
  description: 'Find an open-source tool for local AI agent memory. Compare versioned facts, Markdown notes and temporal graphs, with offline LoCoMo10 results.',
  appHtml: renderAlternatives(),
  faq: asFaq(ALTERNATIVES_FAQ),
});

const checks = [
  [templatePath, 'Tell Hermes once'],
  [templatePath, 'docs/agent-engine.md'],
  [questionsPath, 'docs/past-sessions.md'],
  [templatePath, 'Studio 0.7 walkthrough'],
  [templatePath, 'uvx teresis@0.8.0 ui --demo'],
  [templatePath, 'teresis ui --demo'],
  [benchmarksPath, '915/1,536'],
  [templatePath, '"softwareVersion":"0.8.0","dateModified":"2026-12-20","downloadUrl":"https://pypi.org/project/teresis/0.8.0/"'],
  [comparePath, 'How does Teresis compare with other memory tools?'],
  [benchmarksPath, 'LoCoMo retrieval'],
  [benchmarksPath, 'Offline hybrid retrieval on LoCoMo'],
  [benchmarksPath, '1,160/1,536 (75.52%)'],
  [benchmarksPath, '24.5 / 53.0 ms'],
  [benchmarksPath, '23.9 MiB'],
  [benchmarksPath, '1,120/1,536 (72.9%)'],
  [benchmarksPath, '<td>99/100</td>'],
  [benchmarksPath, '<td>66/100</td>'],
  ...REPRO.map((step) => [benchmarksPath, escapeAttr(step.code).replace(/'/g, '&#x27;')]),
  [questionsPath, 'Does Teresis send my data anywhere?'],
  [pricingPath, 'Pricing FAQ'],
  [pricingPath, '<code>pip install teresis</code>'],
  [vsMem0Path, 'What did the retrieval tests find?'],
  [vsMem0Path, '75.52%'],
  [alternativesPath, 'Offline LoCoMo10 retrieval results'],
  [alternativesPath, '75.52%'],
];
for (const page of ANSWERS) {
  const answer = page.answer.join(' ').replace(/`/g, '');
  const path = staticPage({
    slug: page.slug,
    title: page.title,
    description: page.description,
    appHtml: renderAnswer(page.slug),
    faq: {question: page.question, answer},
    copy: true,
  });
  checks.push([path, escapeAttr(page.command.code).replace(/'/g, '&#x27;')]);
}

for (const [file, needle] of checks) {
  const html = readFileSync(file, 'utf8');
  if (!html.includes(needle)) throw new Error(`${file} is missing expected prerendered text: ${needle}`);
}

const benchmarkSchema = readFileSync(benchmarksPath, 'utf8').match(/<script type="application\/ld\+json">([^<]+)<\/script>/);
const datasets = JSON.parse(benchmarkSchema[1])['@graph'].filter((node) => node['@type'] === 'Dataset');
for (const [id, expected] of [
  ['session-recall', ['709/1,536', '915/1,536', '1,008/1,536', 'lost 39']],
  ['calibrated-hybrid', ['75.52%']],
  ['mmap-scale', ['24.5', '23.9 MiB']],
  ['mmap-retrieval', ['72.9%', '99/100', '66/100']],
]) {
  const dataset = datasets.find((node) => node['@id'] === `${BENCHMARKS_URL}#${id}`);
  if (!dataset || !expected.every((value) => dataset.description.includes(value))) {
    throw new Error(`Missing benchmark Dataset results for ${id}`);
  }
}

// The player, caption track, poster and video metadata must ship together.
for (const name of ['teresis-0.7.0.mp4', 'teresis-0.7.0.vtt', poster]) {
  const asset = `release/${name}`;
  if (!homeHtml.includes(`"/teresis/${asset}"`) || !readdirSync(resolve(root, 'dist/release')).includes(name)) {
    throw new Error(`Missing release video asset: ${asset}`);
  }
}

// Validate every responsive variant, including the original art used by the switch.
const artwork = new Set(readdirSync(resolve(root, 'dist/art')));
for (const prefix of seasonal ? ['', 'winter-'] : ['']) {
  for (const name of ['backdrop-day', 'backdrop-dusk', 'backdrop-night', 'still-faq', 'backdrop-meadow', 'backdrop-meadow-portrait']) {
    for (const size of name.startsWith('backdrop-meadow') ? [''] : ['', '-640']) {
      const file = `${prefix}${name}${size}.webp`;
      if (!artwork.has(file) || (Boolean(prefix) === seasonal && !homeHtml.includes(`/teresis/art/${file}`))) {
        throw new Error(`Missing scene: ${file}`);
      }
    }
  }
}

// Keep public discovery files in step with the pages and release that were actually built.
const sitemap = readFileSync(resolve(root, 'dist/sitemap.xml'), 'utf8');
const listed = [...sitemap.matchAll(/<loc>([^<]+)<\/loc>/g)].map((match) => match[1]);
if (listed.length !== pageUrls.size || [...pageUrls].some((url) => !listed.includes(url))) {
  throw new Error('sitemap.xml must list each prerendered canonical URL exactly once');
}
for (const file of ['llms.txt', 'llms-full.txt']) {
  const text = readFileSync(resolve(root, 'dist', file), 'utf8');
  if (!text.includes(RELEASE.url) || !text.includes(RELEASE.date)) throw new Error(`Update the release link in ${file} to ${RELEASE.version}`);
}

const builtPages = [...new Set(checks.map(([file]) => file.replace(`${root}/`, '')))];
console.log(`Prerendered ${builtPages.length} pages: ${builtPages.join(', ')}`);
