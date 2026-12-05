import {renderToString} from 'react-dom/server';
import {App} from './App';
import {ComparePage} from './Compare';

export function renderHome() {
  return renderToString(<App />);
}

export function renderCompare() {
  return renderToString(<ComparePage />);
}
