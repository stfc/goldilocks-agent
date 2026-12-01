import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
// The app is served from `/` in every build, the STFC Cloud one included
// (deploy/stfc-cloud/README.md). Serving it under a subpath would take more
// than Vite's `base`: the fetches to `/api/...`, the icon paths and the
// Workbench's `HttpCoreClient` all use root paths (design doc §19.8).
//
// Browser tab title: index.html says "Goldilocks Agent" (the local version);
// the shared web build (VITE_SHARED_DEPLOYMENT=1, see App.tsx) is
// "Goldilocks Chat", matching the buttons on goldilocks.ac.uk.
export default defineConfig(({ mode }) => {
  const shared = loadEnv(mode, process.cwd(), 'VITE_').VITE_SHARED_DEPLOYMENT === '1'
  return {
    plugins: [
      react(),
      {
        name: 'goldilocks-tab-title',
        transformIndexHtml: (html) =>
          shared
            ? html.replace('<title>Goldilocks Agent</title>', '<title>Goldilocks Chat</title>')
            : html,
      },
    ],
    server: {
      proxy: {
        '/api': 'http://localhost:8080',
        // goldilocks-workbench's HttpCoreClient calls these paths relative to
        // its own origin (see goldilocks-core/web's vite.config.ts, which
        // proxies the same set) -- forward them to a locally running core
        // server (`uv run` with the `http` extra, port 8000).
        '/capabilities': 'http://127.0.0.1:8000',
        '/explain': 'http://127.0.0.1:8000',
        '/magnetic-orderings': 'http://127.0.0.1:8000',
        '/run': 'http://127.0.0.1:8000',
        '/inspect': 'http://127.0.0.1:8000',
        '/health': 'http://127.0.0.1:8000',
        '/ready': 'http://127.0.0.1:8000',
        '/openapi.json': 'http://127.0.0.1:8000',
      },
    },
  }
})
