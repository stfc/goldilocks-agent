# goldilocks-agent

The chat assistant and Tools panel on top of `goldilocks-core`: a LangGraph
agent with an HTTP/SSE server (`src/goldilocks_agent/`) and a React frontend
(`app/`). `docs/development.md` has the layout, settings and tests;
`docs/goldilocks-agent-design.md` has the design decisions and a dated log of
what was built.

## Commands

```bash
uv sync --group dev
uv run poe check        # ruff check + format gate + pytest
uv run poe web-check    # frontend: lint + typecheck + test + build
uv run mkdocs build --strict   # the docs site
```

Frontend lives in `app/` (Node/Vite/React, not `uv`) — `cd app && npm install`.
⚠️ Not called `web/`: `goldilocks-core/web/` is a different product, core's
own Workbench, which `app/` embeds as the `goldilocks-workbench` npm package
in DFT Workbench (cards side by side full-page, tabs in the side panel).

## Docs

- User docs are the docs site (`docs/`, `mkdocs.yml`); `README.md` is short and
  uses absolute links only (GHCR renders it).
- Each fact lives on one page; other pages link to it. A change that alters
  what a user, developer or operator does updates that page in the same PR.
- `deploy/stfc-cloud/README.md` holds operator steps; measurements and history
  go to `deploy/stfc-cloud/RECORDS.md`.
- `tests/test_docs.py` checks links, settings and `poe` tasks the docs name.

## Code style

- Ruff `E`, `F`, `I`. Target Python 3.12.
- Domain modules, not generic buckets — no `helpers/`, `utils/`, or `processing/`.
- One clear API; no compatibility shims, legacy aliases, or duplicate import paths unless the user asks for backward compatibility.
- `snake_case` everywhere; no `CamelCase` except string literals matching external formats.
- Docstrings: factual — what it does, returns, assumes. Not essays.

## Tests

- The agent's invariants are mostly "which tools it called with what arguments," not "what it said" — see design doc §7.1 for the three-layer LLM test strategy (stub-LLM determinism layer, classification eval, semantic eval) plus an end-to-end smoke test. Don't assert on free-form LLM output.
- Prioritize scientific/provenance behavior (source tagging, blocked-field handling, draft revisions) over line coverage.

## What doesn't belong here

- **DFT parameter science** (which functional, which k-mesh, why) — that's `goldilocks-core`'s advisors. This package only decides *when to ask* and *how to explain*, never *what the physics answer is*.
- **Model training** — `goldilocks-ml`.
- **Real DFT execution data generation** — `goldilocks-data`.

## Rules

- Use `uv`, not `pip`, for the Python side.
- Never edit or delete GitHub text authored by someone else.
- Follow the same coordination-layer / issue-hygiene conventions as the sibling repos (`goldilocks-core`'s `AGENTS.md` is the canonical copy; this file doesn't restate it to avoid a second copy drifting).
