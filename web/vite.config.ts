import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { mockApiPlugin } from './src/mock/plugin';

const mock = process.env.VITE_MOCK === '1';

export default defineConfig({
  base: '/',
  plugins: [react(), ...(mock ? [mockApiPlugin()] : [])],
  build: {
    outDir: '../analyser/api/static',
    emptyOutDir: true,
    chunkSizeWarningLimit: 800,
  },
  server: {
    port: 5173,
    proxy: mock ? undefined : { '/api': { target: 'http://127.0.0.1:8765', changeOrigin: true } },
  },
});
