# Development

For working on goldilocks-agent itself. To use it, see
[Getting started](getting-started.md).

goldilocks-agent is the chat and orchestration layer on top of
[goldilocks-core](https://github.com/stfc/goldilocks-core): core decides the
DFT settings, and this package decides when to ask the user, how to explain a
recommendation, and how to run it.

- [`AGENTS.md`](https://github.com/stfc/goldilocks-agent/blob/main/AGENTS.md):
  code style and rules.
- [`docs/goldilocks-agent-design.md`](https://github.com/stfc/goldilocks-agent/blob/main/docs/goldilocks-agent-design.md):
  the design decisions and a dated log of what was built (an internal
  document in Chinese, not on this site).

## Layout

```
src/goldilocks_agent/   Python package: LangGraph agent, HTTP/SSE server, Tools
app/                    React/Vite frontend: the chat and the Tools panel
mlip-cli/               MLIP Playground's own project (janus-core and MACE), kept out of
                        the agent's environment; worker.py runs inside it
deploy/stfc-cloud/      How the website runs on STFC Cloud
tests/                  Backend tests (app/e2e/ has the web build's end-to-end tests)
docs/                   This site, plus the design document
```

`app/` isn't called `web/` because `goldilocks-core/web` is a different
product: core's own Workbench, which DFT Workbench embeds as an npm package.

## Running from source

Needs Python 3.12+, [uv](https://docs.astral.sh/uv/), Node.js 20.19+ or 22.12+ with npm,
and a model: a cloud API key, or [Ollama](https://ollama.com) as in
[Getting started](getting-started.md#step-2-choose-a-language-model).

```bash
git clone https://github.com/stfc/goldilocks-agent.git && cd goldilocks-agent
uv sync --group dev        # Python dependencies, into .venv
cd app && npm install      # frontend dependencies, into app/node_modules
```

Then, in two terminals:

```bash
uv run poe serve           # backend on http://127.0.0.1:8080
cd app && npm run dev      # frontend on http://localhost:5173, proxying /api to :8080
```

Open <http://localhost:5173>.

- **API keys** come from the environment (`ANTHROPIC_API_KEY`, ...) or from
  Settings, which saves them to `~/.config/goldilocks/config.toml` (mode
  `0600`). The environment wins.
- **JARVIS.** The first run downloads the JARVIS DFT-3D dataset (about 200 MB)
  in the background, for Find in Databases' JARVIS results.
  `uv run poe fetch-jarvis-cache` downloads it ahead of time.
- **DFT Workbench** needs goldilocks-core: see [its backend](#dft-workbenchs-backend).
- **MLIP Playground** is off unless you turn it on: see
  [MLIP Playground](#mlip-playground).

## Settings

Environment variables Goldilocks reads. Each one is optional.

| Setting | What it does |
|---|---|
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `OPENCODE_GO_API_KEY`, `MP_API_KEY` | API keys. They win over keys saved in Settings. |
| `OPENCODE_GO_API_BASE` | Where the OpenCode Go models are sent. Default `https://opencode.ai/inference/go/v1`. |
| `OLLAMA_API_BASE` | Where Ollama runs. |
| `GOLDILOCKS_AGENT_MODEL` | One [litellm model](https://docs.litellm.ai/docs/providers) for every chat, whatever the menu says. Its API key must come from the environment; keys saved in Settings are only used for the menu's models. |
| `VLLM_API_BASE` | Where vLLM runs, for a `hosted_vllm/...` model. A base URL on opencode.ai also gets the `User-Agent` and `x-opencode-session` headers that OpenCode Go asks for. |
| `GOLDILOCKS_AGENT_CORE_AUTOSTART` | `1`: install goldilocks-core from PyPI at the pinned version on first use, and start it. |
| `GOLDILOCKS_CORE_PATH` | A goldilocks-core checkout to run instead of PyPI's. |
| `GOLDILOCKS_AGENT_MLIP_ENABLED` | `1`: turn on MLIP Playground, and install its environment at startup. |
| `GOLDILOCKS_AGENT_MLIP_DEVICE` | Where MLIP's calculations run: `cpu` (the default) or `cuda`. When MLIP Playground is on, anything else, or a bad value for the three settings below, stops the server at startup. |
| `GOLDILOCKS_AGENT_MLIP_GPU_POOL_GB` | On the GPU, the memory MLIP's calculations and waiting workers may hold together. Unset: no budget, which the shared deployment refuses. |
| `GOLDILOCKS_AGENT_MLIP_MAX_JOBS` | How many MLIP calculations run at once. Default 1. |
| `GOLDILOCKS_AGENT_MLIP_STANDBYS` | How many MLIP workers wait with the model loaded. Default 1. |
| `GOLDILOCKS_AGENT_SHARED_DEPLOYMENT` | `1`: the website's mode. Visitors are anonymous, the single-user routes (preferences, chat history, keys) are refused, MLIP Playground runs only on the GPU within its pool, and idle chats are deleted. |
| `GOLDILOCKS_AGENT_CHAT_RETENTION_HOURS` | In the shared deployment, how long an idle chat is kept. Default 24. |
| `GOLDILOCKS_AGENT_CHAT_CONCURRENCY_LIMIT` | Chat requests served at once before the next gets HTTP 429. Unset: no limit. |
| `GOLDILOCKS_AGENT_STATIC_DIR` | The built frontend the server serves at `/`. The Docker image sets it. |
| `UV_TORCH_BACKEND` | Read by uv: the PyTorch build for goldilocks-core's environment (`cpu`, `cu129`, ...). |
| `GOLDILOCKS_MMACE_DEVICE` | Read by goldilocks-core: `cuda` runs mMACE on the GPU. |

## DFT Workbench's backend

DFT Workbench needs a goldilocks-core HTTP server. goldilocks-agent starts one
the first time something needs it (opening DFT Workbench, a chat DFT tool, or
reloading a page with a saved draft), and stops it when goldilocks-agent
exits. A core already answering on port 8000 is used instead. Core's output,
including the traceback behind an HTTP 500, goes to goldilocks-agent's log,
prefixed `[goldilocks-core]`.

There are two ways to provide core:

- **From PyPI:** `export GOLDILOCKS_AGENT_CORE_AUTOSTART=1`. goldilocks-agent
  runs `goldilocks assets install all`, then `goldilocks serve http`, both
  through `uvx` at the release pinned in
  `src/goldilocks_agent/core_pin.json`.
- **From your own checkout**, to try core changes. It wins over PyPI:

  ```bash
  cd /path/to/goldilocks-core && uv sync --extra http
  export GOLDILOCKS_CORE_PATH=/path/to/goldilocks-core
  ```

  In Docker, mount the checkout and set `GOLDILOCKS_CORE_PATH` as the
  commented lines in `docker-compose.yml` show.

The embedded Workbench speaks one vocabulary version, the one in
`core_pin.json`. A core that reports another is refused, with both versions
named, instead of loading DFT Workbench.

mMACE, core's magnetism model, needs no setup: the assets install brings it.
Core's [mMACE page](https://stfc.github.io/goldilocks-core/mmace-setup/#check-that-it-is-used) says
how to check that it is used. It is unrelated to MLIP Playground's MACE.

### Moving to a new goldilocks-core release

The Workbench UI is a vendored npm tarball in `app/vendor/`. `core_pin.json`
names the core release, the tarball and its sha256, and
`tests/test_core_pin.py` fails until they agree.

1. `uv run poe bump-core vX.Y.Z` (needs Node 24+). It builds the tarball from
   that tag and rewrites the pin.
2. Re-record the Workbench test fixtures against a core of that release:
   `node scripts/record-core-fixtures.mjs <structure file>` in `app/` (see the
   script's header).
3. Run `uv run poe check`, `uv run poe web-check` and the
   [end-to-end tests](https://github.com/stfc/goldilocks-agent/blob/main/app/e2e/README.md).

The website then needs the new release's environment and assets:
[Upgrading goldilocks-core](https://github.com/stfc/goldilocks-agent/blob/main/deploy/stfc-cloud/README.md#upgrading-goldilocks-core).

## MLIP Playground

**Turning it on.** `export GOLDILOCKS_AGENT_MLIP_ENABLED=1`. At startup the
server installs `mlip-cli/` from its lockfile (several GB the first time) and
the MACE model, in the background. Until that's done, calculations answer
"still installing". `uv run poe install-mlip` does the same by hand.

**How calculations run.** Each calculation runs in `mlip-cli/worker.py`,
through janus-core's Python API. The server keeps workers waiting with the
model loaded: a calculation takes one, and the next starts loading at once.
A worker runs one calculation and exits. Whatever ends it (a result, an
error, a timeout, a cancellation), its whole process group is killed
(`tools/mlip_playground/workers.py`).

**Limits** (`tools/mlip_playground/limits.py`):

- At most 500 atoms in the cell MACE evaluates (a phonon calculation's
  supercell), and 15 NEB images. Larger requests get HTTP 422, or an error in
  the chat.
- On a GPU budget, each calculation reserves GPU memory from its atom count
  and its atom pairs within MACE's 6 Å cutoff, and its worker caps itself
  there. A calculation waits until it fits under the pool and the job limit,
  for up to a minute, and then gets HTTP 429.

The reservation's constants come from a
[measurement on the website's A100](https://github.com/stfc/goldilocks-agent/blob/main/deploy/stfc-cloud/RECORDS.md#mlip-playgrounds-gpu-budget).
Measure again after changing the model, janus-core or torch.

**Updating janus-core.** `mlip-cli/pyproject.toml` pins it, because
`worker.py` calls that version's API with the `janus` CLI's defaults. Change
the pin, run `uv lock --project mlip-cli` and `uv run poe install-mlip`, then
run the real-janus tests:
`GOLDILOCKS_AGENT_MLIP_ENABLED=1 uv run pytest tests/tools/test_mlip_playground.py -m integration`.
Dependabot sends `mlip-cli/`'s security updates as one pull request, and no
version updates. CI doesn't run the real-janus tests, so run them on its
branch before merging.

## The website's Tools

`TOOLS` in `app/src/App.tsx` marks each Tool:

- `localOnly` (AiiDAlab-QE): the website lists it as available in the local
  version.

The chat tools each deployment offers are its profile's
(`src/goldilocks_agent/agent_profile.py`), and MLIP Playground's panel routes
(`/api/mlip/*`) follow the same profile. Both profiles offer every shipped
Tool.
- `comingSoon` (Beyond DFT): parked everywhere. Drop the flag to turn it on.

## Tests

```bash
uv run poe check       # ruff lint and format check, backend tests
uv run poe web-check   # frontend lint, type check, tests and build
```

Tests that need real services or keys are marked `integration`, each with
its own skip condition, so they show as skipped when nothing is configured.
Configure what they need (an API key, an Ollama model,
`GOLDILOCKS_AGENT_MLIP_ENABLED`, ...) and they run;
`uv run pytest -m integration` runs only them.

The web build's end-to-end tests run before each website rollout:
[`app/e2e/README.md`](https://github.com/stfc/goldilocks-agent/blob/main/app/e2e/README.md).

`uv run poe docs` serves this site locally.

## Docker images

`.github/workflows/docker-publish.yml` builds two images from `main` on every
push, tagged `latest` and `sha-<commit>`:

- `goldilocks-agent-local` (linux/amd64 and linux/arm64), which the
  repository's `docker-compose.yml` runs;
- `goldilocks-agent-web` (linux/amd64): the same source with the website's
  frontend build (`npm run build:stfc-cloud`), which
  `deploy/stfc-cloud/docker-compose.yml` runs.

`docker compose up --build` builds the local image from your clone instead of
pulling it. A fork's workflow publishes under its own owner. Point the compose
file at it, or at one commit's build, in `.env`:

```bash
GOLDILOCKS_AGENT_IMAGE_OWNER=<fork owner>
GOLDILOCKS_AGENT_IMAGE_TAG=sha-xxxxxxx
```
