import {renderToString} from 'react-dom/server';
import {App} from './App';
import {ComparePage} from './Compare';
import {AnswerPage} from './Answer';
import {ANSWERS} from './answers';

export {ANSWERS};
export {FAQ} from './content';
export {RELEASE} from './data';

export function renderHome() {
  return renderToString(<App />);
}

export function renderCompare() {
  return renderToString(<ComparePage />);
}

export function renderAnswer(slug: string) {
  const page = ANSWERS.find((item) => item.slug === slug);
  if (!page) throw new Error(`unknown answer page: ${slug}`);
  return renderToString(<AnswerPage page={page} />);
}
