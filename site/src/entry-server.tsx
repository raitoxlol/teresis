import {renderToString} from 'react-dom/server';
import {App} from './App';
import {AlternativesPage, PricingPage, VsMem0Page, ALTERNATIVES_FAQ, PRICING_FAQ, VS_MEM0_FAQ} from './AeoPages';
import {ComparePage} from './Compare';
import {AnswerPage} from './Answer';
import {BenchmarksPage, QuestionsPage} from './Pages';
import {ANSWERS} from './answers';
import {FAQ} from './content';
import {RELEASE} from './data';
import {BENCH_FAQ, REPRO} from './architecture';

export {HOME_FAQ, WHAT_IS} from './content';
export {RELEASE};
export {seasonal, seasonKey} from './Shell';
export {ARCH_TABLES, PARTS, REPRO} from './architecture';

export function renderHome() {
  return renderToString(<App />);
}

// Keep each static route, its metadata and its build assertions together.
// Only this server entry imports the full guide text.
type Page = {
  slug: string;
  title: string;
  description: string;
  body: React.ReactElement;
  faq?: {q: string; a: string}[];
  commands?: string[];
  expected?: string[];
};

export const pages: Page[] = [
  {
    slug: 'compare',
    title: 'Teresis vs Mem0, Zep, Basic Memory and Hermes memory plugins',
    description: 'Compare free local agent memory with hosted tools. See which tools store notes, track changing facts or extract memories, with two retrieval tests.',
    body: <ComparePage />,
    expected: ['How does Teresis compare with other memory tools?'],
  },
  {
    slug: 'benchmarks',
    title: 'Teresis benchmarks: calibrated SQLite hybrid and experimental mmap',
    description: 'Teresis LoCoMo10 and RULER retrieval benchmarks, including 75.52% calibrated SQLite hybrid recall and the opt-in mmap engine’s latency, disk use and recovery trade-offs.',
    body: <BenchmarksPage />,
    faq: BENCH_FAQ,
    commands: REPRO.map(step => step.code),
    expected: ['LoCoMo retrieval', 'Offline hybrid retrieval on LoCoMo', '1,160/1,536 (75.52%)',
      '24.5 / 53.0 ms', '23.9 MiB', '1,120/1,536 (72.9%)', '<td>99/100</td>', '<td>66/100</td>'],
  },
  {
    slug: 'questions',
    title: 'Teresis pricing, installation, privacy and supported agents',
    description: 'Teresis costs $0. Learn what runs locally, when model costs apply and how to set up Hermes Agent, Claude Code, Codex or Cursor.',
    body: <QuestionsPage />,
    faq: FAQ,
    expected: ['Does Teresis send my data anywhere?'],
  },
  {
    slug: 'pricing',
    title: 'Teresis (AI agent memory) pricing: $0 and open source',
    description: `Teresis costs $0 under Apache 2.0 and version ${RELEASE.version.slice(1)} is on PyPI. There is no subscription or hosted tier. See when third-party model or embedding charges can apply.`,
    body: <PricingPage />,
    faq: PRICING_FAQ,
    expected: ['Pricing FAQ', '<code>pip install teresis</code>'],
  },
  {
    slug: 'vs-mem0',
    title: 'Teresis vs Mem0: local memory, extraction and retrieval',
    description: 'Compare Teresis with Mem0 OSS and hosted Mem0. See what the LoCoMo10 and LongMemEval retrieval tests measured and what they did not.',
    body: <VsMem0Page />,
    faq: VS_MEM0_FAQ,
    expected: ['What did the retrieval tests find?', '75.52%'],
  },
  {
    slug: 'alternatives',
    title: 'Open-source local alternatives to Mem0, Zep and Basic Memory',
    description: 'Find an open-source tool for local AI agent memory. Compare versioned facts, Markdown notes and temporal graphs, with offline LoCoMo10 results.',
    body: <AlternativesPage />,
    faq: ALTERNATIVES_FAQ,
    expected: ['Offline LoCoMo10 retrieval results', '75.52%'],
  },
  ...ANSWERS.map(page => ({
    slug: page.slug,
    title: page.title,
    description: page.description,
    body: <AnswerPage page={page} />,
    faq: [{q: page.question, a: page.answer.join(' ')}],
    commands: [page.command.code],
  })),
];

export function renderPage(page: Page) {
  return renderToString(page.body);
}
