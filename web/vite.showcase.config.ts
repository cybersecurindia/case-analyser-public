import { resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';

/**
 * Stand-alone dev server for the UI v2 design-system showcase (does not touch the app build).
 *   cd web && npx vite --config vite.showcase.config.ts       → http://localhost:5180/
 *   npx vite build --config vite.showcase.config.ts           → <os tmp>/case-analyser-ui-showcase
 */
function rootToShowcase(): Plugin {
  return {
    name: 'ui-showcase-root',
    configureServer(server) {
      server.middlewares.use((req, _res, next) => {
        if (req.url === '/' || req.url?.startsWith('/?')) req.url = `/ui-showcase.html${req.url.slice(1)}`;
        next();
      });
    },
  };
}

export default defineConfig({
  root: __dirname,
  base: './',
  plugins: [react(), rootToShowcase()],
  build: {
    outDir: resolve(tmpdir(), 'case-analyser-ui-showcase'),
    emptyOutDir: true,
    rollupOptions: { input: resolve(__dirname, 'ui-showcase.html') },
  },
  server: { port: 5180, strictPort: true },
  preview: { port: 5181 },
});
