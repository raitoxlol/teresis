import {renderToString} from 'react-dom/server';
import {App} from './App';
import {ComparePage} from './Compare';
import {AnswerPage} from './Answer';
import {BenchmarksPage, QuestionsPage} from './Pages';
import {ANSWERS} from './answers';

export {ANSWERS};
export {FAQ, HOME_FAQ, WHAT_IS} from './content';
export {RELEASE} from './data';
export {ARCH_TABLES, BENCH_FAQ, PARTS, REPRO} from './architecture';

export function renderHome() {
  return renderToString(<App />);
}

export function renderCompare() {
  return renderToString(<ComparePage />);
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
