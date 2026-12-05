import {createRoot, hydrateRoot} from 'react-dom/client';
import './styles.css';
import {App} from './App';

const rootElement = document.getElementById('root')!;
if (rootElement.hasChildNodes()) hydrateRoot(rootElement, <App />);
else createRoot(rootElement).render(<App />);
