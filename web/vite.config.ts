import { resolve } from 'node:path';
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import { mockApiPlugin } from './src/mock/plugin';

const mock = process.env.VITE_MOCK === '1';

/**
 * Multi-page app: each desktop application is its own HTML entry.
 *   /examine/*  -> examine.html (Case Examiner, React Router basename "/examine")
 *   /process/*  -> process.html (Case Processor, owned by the Process UI)
 *   /           -> index.html   (tiny developer chooser)
 * The FastAPI server does the same SPA fallback in production (analyser/api/app.py).
 */
const ALL_PAGES: Record<string, string> = {
  examine: resolve(__dirname, 'examine.html'),
  process: resolve(__dirname, 'process.html'),
  index: resolve(__dirname, 'index.html'),
};
// Optional: CA_PAGES=examine,index npm run build  → build a subset (e.g. while the other app is mid-change).
const only = (process.env.CA_PAGES || '').split(',').map((x) => x.trim()).filter(Boolean);
const PAGES = only.length ? Object.fromEntries(Object.entries(ALL_PAGES).filter(([k]) => only.includes(k))) : ALL_PAGES;

/** Dev-server SPA fallback so `/examine/cases/x/analyse` works with `npm run dev` like it does in production. */
function spaFallback(): Plugin {
  return {
    name: 'case-analyser-spa-fallback',
    configureServer(server) {
      server.middlewares.use((req, _res, next) => {
        const url = req.url || '/';
        const m = url.match(/^\/(examine|process)(\/[^?]*)?(\?.*)?$/);
        if (m && !/\.[a-z0-9]+$/i.test(m[2] || '')) req.url = `/${m[1]}.html${m[3] || ''}`;
        next();
      });
    },
  };
}

export default defineConfig({
  base: '/',
  plugins: [react(), spaFallback(), ...(mock ? [mockApiPlugin()] : [])],
  build: {
    outDir: '../analyser/api/static',
    emptyOutDir: true,
    assetsDir: 'assets',
    chunkSizeWarningLimit: 800,
    rollupOptions: { input: PAGES },
  },
  server: {
    port: 5173,
    proxy: mock ? undefined : { '/api': { target: `http://127.0.0.1:${process.env.VITE_API_PORT || 8765}`, changeOrigin: true } },
  },
});
