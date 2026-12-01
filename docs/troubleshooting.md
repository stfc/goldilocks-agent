# Updating and troubleshooting

For Goldilocks on your own computer, installed as in
[Getting started](getting-started.md).

## Everyday commands

Run these in a terminal, in your Goldilocks folder (`cd goldilocks` first):

| To | Run |
|---|---|
| Update to the newest version | `docker compose up -d` |
| Stop Goldilocks (your data stays) | `docker compose down` |
| Start it again | `docker compose up -d` |
| See what it is doing | `docker compose logs -f agent` (Ctrl+C stops watching) |
| Remove it and all its data | `docker compose down -v` |

`docker compose up -d` fetches the newest version first.

**Your data** (chats, settings, saved keys, and what DFT Workbench and MLIP
Playground downloaded) is kept in Docker volumes. `down` and `up` keep it;
`down -v` deletes it for good.

On a Mac or Windows, Docker Desktop has to be running for Goldilocks to run.

## Common problems

**`docker` is not found, or "Cannot connect to the Docker daemon".** Docker
isn't installed or isn't running. On a Mac or Windows, open Docker Desktop and
wait for it to start. On Linux, run `sudo systemctl start docker`; if it then
says "permission denied", log out and in again after the `usermod` command in
[Step 1](getting-started.md#on-linux).

**"Port is already allocated" when starting.** Something else uses port 8080.
Open `docker-compose.yml` in a text editor, change `"127.0.0.1:8080:8080"` to
`"127.0.0.1:8081:8080"`, run `docker compose up -d` again and open
<http://localhost:8081>.

**The chat replies with an authentication error**, such as "Missing Anthropic
API Key". The model picked in the menu has no key, or a wrong one. The menu
starts on Claude, so this is common right after installing: pick the model you
set up, or add its key in **Settings → Chat model and API keys**.

**No reply from the local model.**

- Check that Ollama is running and has the model: `ollama list` should show
  `qwen3.8:latest`.
- Check that the model menu says Qwen3.8-27B.
- On Linux, check that you did step 4 of
  [B. Local model](getting-started.md#b-local-model-install-ollama-and-qwen38-27b).
- If the reply stops and Ollama's log says the process was killed, the
  computer ran out of memory: close other programs, or use a cloud model.

**DFT Workbench keeps saying it is starting.** The first start downloads
several GB. Follow it with `docker compose logs -f agent`; goldilocks-core's
lines start with `[goldilocks-core]`.

**MLIP Playground says it is still installing.** The first start installs
MACE (about 6 GB) in the background. Wait a few minutes and try again.

**`docker compose up` is denied `ghcr.io/stfc/goldilocks-agent`.** Your
`docker-compose.yml` is from before 2026-11-11, when the image was renamed
`goldilocks-agent-local`. Download it again
([Step 3](getting-started.md#step-3-download-and-start-goldilocks)).

Something else? [Open an issue](https://github.com/stfc/goldilocks-agent/issues).
