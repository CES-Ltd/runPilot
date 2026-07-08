import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Built assets land inside the Python package; FastAPI serves them.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: '../src/runpilot/api/static',
    emptyOutDir: true,
  },
  server: {
    proxy: Object.fromEntries(
      ['/api', '/login', '/logout', '/me'].map((p) => [
        p,
        { target: 'http://localhost:8080', changeOrigin: true },
      ]),
    ),
  },
  test: {
    environment: 'node',
  },
});
