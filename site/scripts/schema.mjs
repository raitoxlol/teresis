import {ARCH_TABLES, PARTS, RELEASE, REPRO, seasonal} from '../dist-server/entry-server.js';

export const SITE = 'https://www.raitox.tech/teresis';
export const card = seasonal ? 'og-winter.png' : 'og-card.png';
export const poster = seasonal ? 'winter-north-pier.webp' : 'north-pier.webp';
const GITHUB = 'https://github.com/raitoxlol/teresis';
const stripTicks = (text) => text.replace(/`/g, '');

const FEATURES = [
  'Local SQLite FTS5 search with no model or API key',
  'Zero LLM calls when saving a memory',
  ...PARTS.map((part) => `${part.title}: ${stripTicks(part.facts.join('; '))}`),
  'MCP server for Claude Code, Codex and Cursor; memory provider for Hermes Agent',
];

// One graph per page: the page itself, plus the application and its source code, which keep
// stable ids so both pages describe the same entities.
export function jsonLd({url, name, description, faq, extra = []}) {
  const graph = [
    {
      '@type': 'WebPage',
      '@id': `${url}#webpage`,
      url,
      name,
      description,
      inLanguage: 'en',
      about: {'@id': `${SITE}#software`},
    },
    {
      '@type': 'SoftwareApplication',
      '@id': `${SITE}#software`,
      name: 'Teresis',
      alternateName: 'Teresis (AI agent memory)',
      description: 'Teresis is a free, open-source memory provider for Hermes Agent and an MCP server for Claude Code, Codex and Cursor. It saves facts and their history in local SQLite without an LLM call.',
      url: SITE,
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
      installUrl: `${SITE}#install`,
      sameAs: [GITHUB, 'https://pypi.org/project/teresis/', 'https://hermesagent.com/marketplace/teresis'],
      featureList: FEATURES,
    },
    {
      '@type': 'SoftwareSourceCode',
      '@id': `${GITHUB}#source`,
      name: 'Teresis',
      description: 'Source code for Teresis, a local, zero-dependency long-term memory provider for AI agents: one SQLite file with FTS5, optional offline ONNX vectors behind a 50 ms lexical fallback, a zero-LLM evidence graph, memory branches and an MCP server.',
      codeRepository: GITHUB,
      url: GITHUB,
      programmingLanguage: 'Python',
      runtimePlatform: 'Python 3.10+',
      license: 'https://www.apache.org/licenses/LICENSE-2.0',
      targetProduct: {'@id': `${SITE}#software`},
    },
  ];
  if (url === SITE) {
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
  if (url !== SITE) {
    graph[0].breadcrumb = {'@id': `${url}#breadcrumb`};
    graph.push({
      '@type': 'BreadcrumbList',
      '@id': `${url}#breadcrumb`,
      itemListElement: [
        {'@type': 'ListItem', position: 1, name: 'Teresis', item: SITE},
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

// Each architecture table is a Dataset whose distribution is the write-up it was copied from, and
// the page is a TechArticle whose reproduction steps are a HowTo, so answer engines can cite both.
export function benchmarkSchema({title, description, url}) {
  return [
    {
      '@type': 'TechArticle',
      '@id': `${url}#article`,
      headline: title,
      description,
      url,
      inLanguage: 'en',
      dateModified: '2026-12-27',
      isPartOf: {'@id': `${url}#webpage`},
      about: {'@id': `${SITE}#software`},
      proficiencyLevel: 'Expert',
      dependencies: 'Linux, Python 3.12, fastembed 0.10.0, onnxruntime 1.32.0, numpy 2.5.5',
      hasPart: ARCH_TABLES.map((table) => ({'@id': `${url}#${table.id}`})),
      citation: [...new Set(ARCH_TABLES.map((table) => table.source.href))],
    },
    ...ARCH_TABLES.map((table) => ({
      '@type': 'Dataset',
      '@id': `${url}#${table.id}`,
      name: `Teresis: ${table.title}`,
      description: stripTicks([
        table.note,
        ...table.rows.map(({label, cells}) => `${label}: ${cells.map((value, index) => `${table.columns[index + 1]}: ${value}`).join('; ')}.`),
      ].join(' ')),
      url: `${url}#${table.id}`,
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
      '@id': `${url}#reproduce`,
      name: 'Reproduce the Teresis offline benchmarks',
      url: `${url}#reproduce`,
      tool: ['Python 3.12', 'SQLite FTS5', 'BGE-small ONNX (BAAI/bge-small-en-v1.5)'],
      step: REPRO.map((step, index) => ({
        '@type': 'HowToStep',
        position: index + 1,
        name: step.label,
        url: `${url}#${step.id}`,
        text: step.code,
      })),
    },
  ];
}
