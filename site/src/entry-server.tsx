import {renderToString} from 'react-dom/server';
import {App} from './App';
import {AlternativesPage, PricingPage, VsMem0Page} from './AeoPages';
import {ComparePage} from './Compare';
import {AnswerPage} from './Answer';
import {BenchmarksPage, QuestionsPage} from './Pages';
import {ANSWERS} from './answers';

export {ANSWERS};
export {ALTERNATIVES_FAQ, PRICING_FAQ, VS_MEM0_FAQ} from './AeoPages';
export {FAQ, HOME_FAQ, WHAT_IS} from './content';
export {RELEASE} from './data';
export {seasonal, seasonKey} from './Shell';
export {ARCH_TABLES, BENCH_FAQ, PARTS, REPRO} from './architecture';

export function renderHome() {
  return renderToString(<App />);
}

export function renderCompare() {
  return renderToString(<ComparePage />);
}

export function renderPricing() {
  return renderToString(<PricingPage />);
}

export function renderVsMem0() {
  return renderToString(<VsMem0Page />);
}

export function renderAlternatives() {
  return renderToString(<AlternativesPage />);
}

export function renderBenchmarks() {
  return renderToString(<BenchmarksPage />);
}

export function renderQuestions() {
  return renderToString(<QuestionsPage />);
}

export function renderAnswer(slug: string) {
  const page = ANSWERS.find((item) => item.slug === slug);
  if (!page) throw new Error(`unknown answer page: ${slug}`);
  return renderToString(<AnswerPage page={page} />);
}
