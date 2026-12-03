# Goldilocks agent

A chat assistant for setting up DFT calculations. Give it a crystal structure,
or ask it to find one in the materials databases. It shows the Quantum
ESPRESSO settings [goldilocks-core](https://stfc.github.io/goldilocks-core/)
recommends, says where each one comes from, and writes the input files.

## How it works

The window has two halves: the chat on the left, and the
[Tools](tools.md) on the right. Everything a Tool does can also be asked for
in the chat, and the chat opens the Tool it uses, so you can see and change
what it did.

The language model explains, asks you questions and drives the Tools. The
DFT settings themselves always come from goldilocks-core: the model sets only
values you give it, and never makes up its own.
[How settings are chosen](https://stfc.github.io/goldilocks-core/science/)
is goldilocks-core's own page.

## Website or your own computer

| | [Website](https://workbench.goldilocks.ac.uk) | [Your own computer](getting-started.md) |
|---|---|---|
| To start | nothing to install | Docker, about 20 GB of disk |
| Chat model | Qwen3.8-27B, on STFC's server | Claude, OpenAI, Gemini or OpenCode Go with your own API key, or Qwen3.8-27B on your computer |
| Find in Databases | Materials Cloud, NOMAD and JARVIS | the same, plus Materials Project with your own free key |
| DFT Workbench, MLIP Playground, Post Analysis | yes | yes |
| Your chats | on STFC's server, deleted 24 hours after your last message; the sidebar lists the ones this browser tab started | on your computer, until you delete them |

Don't upload confidential structures to the website.

## Next

- [Getting started](getting-started.md): install Goldilocks on your computer
  and try each Tool once.
- [Tools](tools.md): what each Tool does, and what to ask the chat.
- [Configuration](configuration.md): API keys, the model, options.
- [Updating and troubleshooting](troubleshooting.md).
- [Development](development.md): running from source, tests, the code's
  layout.

The source, issues and Docker images are on
[GitHub](https://github.com/stfc/goldilocks-agent).
