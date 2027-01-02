import {createRoot, hydrateRoot} from 'react-dom/client';
import './analytics';
import {App} from './App';

window.addEventListener('teresis:hydrated', () => {
  // Attach navigation and forms after hydration so React sees the original markup.
  const script = document.createElement('script');
  script.type = 'module';
  script.src = `${import.meta.env.BASE_URL}assets/system.js`;
  document.head.append(script);
}, {once: true});

const rootElement = document.getElementById('root')!;
if (rootElement.hasChildNodes()) hydrateRoot(rootElement, <App />);
else createRoot(rootElement).render(<App />);
