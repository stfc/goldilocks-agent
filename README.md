# Goldilocks agent

A chat assistant for setting up DFT calculations. Give it a crystal structure,
or ask it to find one in the materials databases. It shows the Quantum
ESPRESSO settings [goldilocks-core](https://github.com/stfc/goldilocks-core)
recommends, says where each one comes from, and writes the input files.

The language model only talks and drives the tools: every DFT setting comes
from goldilocks-core, never from the model.

## Use it in your browser

Open **<https://workbench.goldilocks.ac.uk>**. There is nothing to install.

Chats are kept on STFC's server and deleted 24 hours after your last message,
so don't upload confidential structures. The website has fewer options than
the local version:
[what each one has](https://stfc.github.io/goldilocks-agent/#website-or-your-own-computer).

## Run it on your own computer

You need [Docker](https://docs.docker.com/get-started/get-docker/), and
either an API key for Claude, OpenAI, Gemini or OpenCode Go, or
[Ollama](https://ollama.com) with `ollama pull qwen3.8`. Then:

```bash
mkdir goldilocks && cd goldilocks
curl -O https://raw.githubusercontent.com/stfc/goldilocks-agent/main/docker-compose.yml
docker compose up -d
```

Open <http://localhost:8080>, put your API key in **Settings**, and pick your
model in the menu next to the message box.

New to Docker or language models? The
[Getting started](https://stfc.github.io/goldilocks-agent/getting-started/)
guide takes you through every step on a Mac, Windows or Linux, and tries
each tool once.

## Documentation

<https://stfc.github.io/goldilocks-agent/>

- [Getting started](https://stfc.github.io/goldilocks-agent/getting-started/): install, choose a model, try each tool
- [Tools](https://stfc.github.io/goldilocks-agent/tools/): what each tool does, and what to ask the chat
- [Configuration](https://stfc.github.io/goldilocks-agent/configuration/): API keys, the model, options
- [Updating and troubleshooting](https://stfc.github.io/goldilocks-agent/troubleshooting/)
- [Development](https://stfc.github.io/goldilocks-agent/development/): running from source, tests, the code's layout

## Docker images

| Image | For |
|---|---|
| [`ghcr.io/stfc/goldilocks-agent-local`](https://github.com/stfc/goldilocks-agent/pkgs/container/goldilocks-agent-local) | Your own computer: the image the commands above run. Intel/AMD and ARM (Apple silicon). |
| [`ghcr.io/stfc/goldilocks-agent-web`](https://github.com/stfc/goldilocks-agent/pkgs/container/goldilocks-agent-web) | The server behind workbench.goldilocks.ac.uk ([how it is run](https://github.com/stfc/goldilocks-agent/blob/main/deploy/stfc-cloud/README.md)). |

Both are built from `main` on every change and tagged `latest` and
`sha-<commit>`.

## Help

[Open an issue](https://github.com/stfc/goldilocks-agent/issues) to report a
problem or ask a question.

Developed by [Scientific Computing, UKRI-STFC](https://www.sc.stfc.ac.uk/).
BSD 3-Clause licence.
