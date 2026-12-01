# goldilocks-agent frontend

The React/Vite app users see: the chat on the left, the Tools panel on the
right. The backend (`src/goldilocks_agent/`) serves it and its `/api` routes.
[Development](../docs/development.md) has the setup and the backend.

## Run it

```bash
npm install
npm run dev      # http://localhost:5173, proxying /api to the backend on :8080
```

Start the backend first, from the repository root: `uv run poe serve`.

| Script | Does |
|---|---|
| `npm run build` | The local version's build, into `dist/`. |
| `npm run build:stfc-cloud` | The website's build: the shared-deployment UI (Vite mode `stfc-cloud`). |
| `npm run lint`, `npm run typecheck`, `npm run test` | ESLint, TypeScript and the Vitest unit tests. `uv run poe web-check` runs these and the build. |

## Where things are

| Path | Holds |
|---|---|
| `src/App.tsx` | The app: chat, Tools list, each Tool's panel, Settings. |
| `src/dftWorkbench.ts`, `src/dftDraftSync.ts`, `src/dftReview.ts` | DFT Workbench: driving the embedded Workbench, keeping it in step with the chat's draft on the server, and the review card in the chat. |
| `src/mlipPlayground.ts` | MLIP Playground's panel state, and how a chat run updates it. |
| `src/utils/structureFiles.ts` | The chat's structure files: uploads, attachments and fetched structures. |
| `src/components/` | Components shared across panels. |
| `vendor/` | The goldilocks-core Workbench, as a pinned npm tarball (`uv run poe bump-core` replaces it). |
| `scripts/record-core-fixtures.mjs` | Records the goldilocks-core responses the unit tests replay. |
| `e2e/` | The website's end-to-end tests ([README](e2e/README.md)). |

DFT Workbench embeds goldilocks-core's own Workbench (the `goldilocks-workbench`
package) rather than reimplementing it: its full page renders core's cards as
they are, and the side panel shows them as tabs.
