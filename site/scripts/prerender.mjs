import {mkdirSync, readdirSync, readFileSync, writeFileSync} from 'node:fs';
import {dirname, resolve} from 'node:path';
import {benchmarkSchema, card, jsonLd, poster, SITE} from './schema.mjs';
import {seasonal, seasonKey, renderHome, pages, renderPage, HOME_FAQ, WHAT_IS, RELEASE} from '../dist-server/entry-server.js';

const root = resolve(import.meta.dirname, '..');
const templatePath = resolve(root, 'dist/index.html');
let template = readFileSync(templatePath, 'utf8');
const rootMarker = '<div id="root"></div>';

if (!template.includes(rootMarker)) {
  throw new Error('dist/index.html does not contain the expected empty React root');
}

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

const homeTitle = template.match(/<title>([^<]+)<\/title>/)?.[1];
const homeDescription = template.match(/<meta name="description" content="([^"]+)">/)?.[1];
if (!homeTitle || !homeDescription) throw new Error('Missing home page title or description');
const pageUrls = new Set([SITE]);
const BENCHMARKS_URL = `${SITE}/benchmarks`;
function addHead(html, markup) {
  if (!html.includes('</head>')) throw new Error('missing </head>');
  return html.replace('</head>', `${markup}\n</head>`);
}

const homeHtml = addHead(inject(template, renderHome()), jsonLd({url: SITE, name: homeTitle, description: homeDescription, faq: asFaq([WHAT_IS, ...HOME_FAQ])}));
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
    [`<link rel="canonical" href="${SITE}">`, `<link rel="canonical" href="${url}">`],
    [`<meta property="og:url" content="${SITE}">`, `<meta property="og:url" content="${url}">`],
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

function checkPage(file, url, expected) {
  const html = readFileSync(file, 'utf8');
  const canonical = `<link rel="canonical" href="${url}">`;
  for (const needle of [canonical, ...expected]) {
    if (!html.includes(needle)) throw new Error(`${file} is missing expected prerendered text: ${needle}`);
  }
  const graph = JSON.parse(html.match(/<script type="application\/ld\+json">([^<]+)<\/script>/)[1])['@graph'];
  if (graph.find(node => node['@type'] === 'WebPage')?.url !== url) throw new Error(`Wrong WebPage URL for ${file}`);
  return graph;
}

checkPage(templatePath, SITE, [
  'Tell Hermes once',
  `"softwareVersion":"${RELEASE.version.slice(1)}","dateModified":"${RELEASE.date}","downloadUrl":"${RELEASE.pypi}"`,
]);
for (const page of pages) {
  const {slug, title, description, faq, commands = [], expected = []} = page;
  const file = staticPage({
    slug, title, description, appHtml: renderPage(page),
    faq: faq && asFaq(faq),
    copy: commands.length > 0,
    extra: slug === 'benchmarks' ? benchmarkSchema({title, description, url: BENCHMARKS_URL}) : [],
  });
  const graph = checkPage(file, `${SITE}/${slug}`, [
    ...expected,
    ...commands.map(code => escapeAttr(code).replace(/'/g, '&#x27;')),
  ]);
  if (slug === 'benchmarks') checkDatasets(graph);
}

function checkDatasets(graph) {
  const datasets = graph.filter(node => node['@type'] === 'Dataset');
  for (const [id, expected] of [
    ['calibrated-hybrid', ['75.52%']],
    ['mmap-scale', ['24.5', '23.9 MiB']],
    ['mmap-retrieval', ['72.9%', '99/100', '66/100']],
  ]) {
    const dataset = datasets.find((node) => node['@id'] === `${BENCHMARKS_URL}#${id}`);
    if (!dataset || !expected.every((value) => dataset.description.includes(value))) {
      throw new Error(`Missing benchmark Dataset results for ${id}`);
    }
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
  if (file === 'llms.txt') {
    const links = new Set([...text.matchAll(/\]\((https?:[^)]+)\)/g)].map(match => match[1]));
    for (const url of pageUrls) {
      if (!links.has(url)) throw new Error(`Missing discovery link in llms.txt: ${url}`);
    }
  }
  if (!text.includes(RELEASE.url) || !text.includes(RELEASE.date)) throw new Error(`Update the release link in ${file} to ${RELEASE.version}`);
}

console.log(`Prerendered ${pageUrls.size} pages: ${[...pageUrls].join(', ')}`);
