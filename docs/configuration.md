# Configuration

Everything here is optional: the `docker-compose.yml` from
[Getting started](getting-started.md) already turns on every Tool.

- **API keys** go in the app's **Settings**, or in a file named `.env` next to
  `docker-compose.yml`.
- **Other settings** go in `docker-compose.yml` itself, under the `agent`
  service's `environment:`.

Run `docker compose up -d` after changing either file.

## API keys

| Key for | In Settings | In `.env` |
|---|---|---|
| Anthropic (Claude) | Chat model and API keys | `ANTHROPIC_API_KEY` |
| OpenAI | Chat model and API keys | `OPENAI_API_KEY` |
| Google (Gemini) | Chat model and API keys | `GEMINI_API_KEY` |
| OpenCode Go | Chat model and API keys | `OPENCODE_GO_API_KEY` |
| Materials Project search | Databases | `MP_API_KEY` |

A key in `.env` wins over one saved in Settings. Settings saves keys in
`~/.config/goldilocks/config.toml` inside the container, which is kept in the
`goldilocks_home` volume. A key is only ever sent to the service it belongs
to.

A Materials Project key is free from
[materialsproject.org/api](https://materialsproject.org/api). Without one,
Find in Databases searches the other databases.

## The model

Pick the model in the menu next to the message box. A cloud model needs its
API key. The local model, Qwen3.8-27B, needs [Ollama](https://ollama.com)
running on your computer with `ollama pull qwen3.8` done
([Getting started](getting-started.md#b-local-model-install-ollama-and-qwen38-27b)).
Goldilocks reaches Ollama at `http://host.docker.internal:11434`, its default
port on your computer (`OLLAMA_API_BASE`).

The menu also lists three OpenCode Go models (GLM-5.3, Qwen4 Max and Kimi
K3.1 Pro), which need an OpenCode Go API key. Goldilocks sends them to
`https://opencode.ai/inference/go/v1`, or to the address in
`OPENCODE_GO_API_BASE` if you set that. A request to opencode.ai carries a
`User-Agent` of `goldilocks-agent/<version>` and the chat's id as
`x-opencode-session`, as OpenCode Go asks of its clients; no other service
gets either. OpenCode Go is meant for coding agents, so check
[its terms](https://opencode.ai/docs/go/#where-can-i-use-it) before using it
for Goldilocks.

To use one model for every chat, whatever the menu says, set
`GOLDILOCKS_AGENT_MODEL` to a
[litellm model name](https://docs.litellm.ai/docs/providers):

```yaml
      GOLDILOCKS_AGENT_MODEL: anthropic/claude-sonnet-5
```

That model's API key must then be in `.env`: a key saved in Settings is only
used for the models in the menu.

## What the compose file sets

| Setting | Value | What it does |
|---|---|---|
| `OLLAMA_API_BASE` | `http://host.docker.internal:11434` | Where the local model runs: Ollama on your computer. |
| `GOLDILOCKS_AGENT_CORE_AUTOSTART` | `1` | Turns on DFT Workbench. Goldilocks installs goldilocks-core the first time it is needed, and starts it. |
| `UV_TORCH_BACKEND` | `cpu` | Installs goldilocks-core's PyTorch for the CPU, which is smaller and faster there than the default GPU build. |
| `GOLDILOCKS_AGENT_MLIP_ENABLED` | `1` | Turns on MLIP Playground. Goldilocks installs MACE at startup, in the background: a few GB the first time. |

[Development](development.md#settings) lists every setting Goldilocks reads,
including the website's own.

The DFT settings themselves always come from goldilocks-core, which has its
own [documentation](https://stfc.github.io/goldilocks-core/).
