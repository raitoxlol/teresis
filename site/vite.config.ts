import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react(), {
    name: 'preview-prerendered-pages',
    configurePreviewServer(server) {
      // Vite otherwise serves the homepage for /teresis/compare and other directory URLs.
      server.middlewares.use((req, _res, next) => {
        if ('url' in req && typeof req.url === 'string') {
          req.url = req.url.replace(/^(\/teresis\/[a-z0-9-]+)(?=\?|$)/, '$1/');
        }
        next();
      });
    },
  }],
  base: '/teresis/',
  build: {
    assetsDir: 'app',
    // analytics is its own entry so the prerendered comparison page, which ships without the
    // React bundle, can load it on its own.
    rolldownOptions: {input: {index: 'index.html', analytics: 'src/analytics.ts'}},
  },
});
