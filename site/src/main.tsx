import {createRoot, hydrateRoot} from 'react-dom/client';
import './analytics';
import {App} from './App';

window.addEventListener('teresis:hydrated', () => {
  // These public modules enhance existing markup. Load them after React has attached.
  for (const path of ['assets/system.js', 'assets/motion/motion.js']) {
    const script = document.createElement('script');
    script.type = 'module';
    script.async = false;
    script.src = `${import.meta.env.BASE_URL}${path}`;
    document.head.append(script);
  }
}, {once: true});

const rootElement = document.getElementById('root')!;
if (rootElement.hasChildNodes()) hydrateRoot(rootElement, <App />);
else createRoot(rootElement).render(<App />);
