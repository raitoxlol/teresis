import {createRoot, hydrateRoot} from 'react-dom/client';
import './styles.css';
import './analytics';
import {App} from './App';
import cormorant from './fonts/cormorant-garamond.woff2?url';
import allo from './fonts/allo.woff2?url';

for (const href of [cormorant, allo]) {
  const preload = document.createElement('link');
  preload.rel = 'preload';
  preload.as = 'font';
  preload.type = 'font/woff2';
  preload.crossOrigin = 'anonymous';
  preload.href = href;
  document.head.append(preload);
}

window.addEventListener('teresis:hydrated', () => {
  window.setTimeout(() => {
    loadEnhancements().catch((error) => console.warn('Teresis page enhancements failed to load', error));
  }, 0);
}, {once: true});

const rootElement = document.getElementById('root')!;
if (rootElement.hasChildNodes()) hydrateRoot(rootElement, <App />);
else createRoot(rootElement).render(<App />);

const enhancements = [
  'assets/system.js',
  'assets/motion/motion.js',
  'assets/layout/layout.js',
];

async function loadEnhancements() {
  for (const path of enhancements) {
    await import(/* @vite-ignore */ `${import.meta.env.BASE_URL}${path}`);
  }
}
