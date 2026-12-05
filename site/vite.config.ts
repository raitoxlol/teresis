import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  base: '/teresis/',
  build: {
    assetsDir: 'app',
    // analytics is its own entry so the prerendered comparison page, which ships without the
    // React bundle, can load it on its own.
    rolldownOptions: {input: {index: 'index.html', analytics: 'src/analytics.ts'}},
  },
});
