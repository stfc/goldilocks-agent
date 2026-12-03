# Getting started

This guide installs Goldilocks on your own computer and tries each Tool once.
The local version adds cloud models and Materials Project to what the website
has, and keeps your chats on your computer
([website or your own computer](index.md#website-or-your-own-computer)).

Do the five steps in order. Every command is given in full, so you can copy
and paste it.

## What you need

- A Mac, a Windows 10 or 11 PC, or a Linux computer, on which you are allowed
  to install programs.
- At least 8 GB of memory.
- About 20 GB of free disk space, and 17 GB more to run the language model on
  your own computer.
- An internet connection. Each part is downloaded once, the first time you
  use it.

**Opening a terminal.** Some steps ask you to run a command in a terminal:

- **Mac**: press ⌘ Space, type `Terminal` and press Return.
- **Windows**: right-click the Start button and choose **Terminal** (on older
  Windows 10, **Windows PowerShell**).
- **Linux**: open your Terminal app (often Ctrl+Alt+T).

Paste the command and press Enter (Return on a Mac).

## Step 1. Install Docker

Goldilocks runs in Docker, which brings everything else it needs. You install
Docker once.

### On a Mac

Docker Desktop supports the current macOS and the two before it.

1. Download Docker Desktop from
    <https://docs.docker.com/desktop/setup/install/mac-install/>. Pick
    **Apple silicon** for a Mac with an M-series chip, **Intel chip** for an
    older one (Apple menu → About This Mac shows which).
2. Open the downloaded `Docker.dmg` and drag Docker into Applications.
3. Open Docker from Applications and accept the terms. You don't need to sign
    in or create an account.
4. Wait until Docker Desktop says the engine is running.

### On Windows

You need Windows 10 (version 22H2) or Windows 11 (version 23H2) or newer.

1. Install WSL, which Docker Desktop runs on. Right-click the Start button,
    choose **Terminal (Admin)** (on Windows 10, **Windows PowerShell
    (Admin)**), and run

    ```powershell
    wsl --install --no-distribution
    ```

    Restart the computer if it asks you to. If WSL is already installed, run
    `wsl --update` instead.

2. Download Docker Desktop from
    <https://docs.docker.com/desktop/setup/install/windows-install/> and run
    the installer. If it asks which backend to use, choose **WSL 2**.
3. Open Docker Desktop from the Start menu (it doesn't start by itself after
    installing) and accept the terms. You don't need to sign in.
4. Wait until Docker Desktop says the engine is running.

### On Linux

1. Install Docker Engine by following the page for your distribution at
    <https://docs.docker.com/engine/install/>. It installs Docker Compose too.
2. Allow yourself to use Docker without `sudo`:

    ```bash
    sudo usermod -aG docker $USER
    ```

    then log out and log in again.

3. On Fedora, RHEL and CentOS, also start Docker and have it start with the
    computer:

    ```bash
    sudo systemctl enable --now docker
    ```

### Check that Docker works

```bash
docker compose version
```

It should print a version, for example `Docker Compose version v5.5.1`. If it
says the command is not found, or that it cannot connect to the Docker daemon,
Docker isn't installed or isn't running: on a Mac or Windows, open Docker
Desktop and wait for it to start.

**Docker's licence.** Docker Desktop is free for personal use, education,
non-commercial open source projects and businesses with fewer than 250
employees and less than $10 million a year in revenue. Larger organisations
and government bodies need a paid subscription
([Docker's terms](https://docs.docker.com/subscription-billing/desktop-license/)).
At a university or research institute, ask your IT department if you aren't
sure which applies. Docker Engine on Linux is free.

## Step 2. Choose a language model

The model explains, asks you questions and drives the Tools. The DFT settings
always come from goldilocks-core, whichever model you pick. Choose one, or set
up both and switch between them in the app:

| | A. Cloud model | B. Local model |
|---|---|---|
| Which | Claude, OpenAI, Gemini or OpenCode Go | Qwen3.8-27B, run by Ollama |
| Runs on | the provider's servers | your own computer |
| You need | an API key, paid for by you | a powerful computer (see B) |
| Your messages and structures | are sent to that provider | stay on your computer |

### A. Cloud model: get an API key

1. Create an account with one provider and make an API key there:
    - Claude: <https://console.anthropic.com/>, then **API keys**
    - OpenAI: <https://platform.openai.com/api-keys>
    - Gemini: <https://aistudio.google.com/apikey>
    - OpenCode Go: <https://opencode.ai/console/go>
2. Copy the key and keep it somewhere safe: providers usually show it only
    once. You paste it into Goldilocks in [Step 4](#step-4-open-goldilocks-and-set-it-up).

These are paid services. The provider charges your account for what you use,
and may ask for a payment method or credit before the key works. Check its
prices and what it does with your data.

### B. Local model: install Ollama and Qwen3.8-27B

You need one of:

- a Mac with Apple silicon (M1 or later) and at least 32 GB of memory, or
- a PC whose NVIDIA graphics card has at least 24 GB of memory.

On other computers the model still runs, but a reply can take minutes: use a
cloud model instead. The model uses 16 GB of memory while it runs.

Install Ollama on the computer itself, not inside Docker: Docker can't use a
Mac's graphics chip, so a model inside it replies many times slower.

1. Install Ollama by running, in a terminal:
    - **Mac or Linux**:

        ```bash
        curl -fsSL https://ollama.com/install.sh | sh
        ```

        It may ask for your password. On a Mac, Ollama needs macOS 14 (Sonoma)
        or newer.

    - **Windows**:

        ```powershell
        irm https://ollama.com/install.ps1 | iex
        ```

    Ollama then runs in the background. You can also download an installer
    from <https://ollama.com/download>.

2. Download the model. It is 17 GB, so this can take a while:

    ```bash
    ollama pull qwen3.8
    ```

3. Check that it is there:

    ```bash
    ollama list
    ```

    The list should include `qwen3.8:latest`.

4. **Linux only.** Ollama accepts connections only from the computer itself,
    and Goldilocks' Docker container counts as another computer. Run

    ```bash
    sudo systemctl edit ollama.service
    ```

    add these two lines where the editor says to, then save and close it:

    ```ini
    [Service]
    Environment="OLLAMA_HOST=0.0.0.0:11434"
    ```

    Then restart Ollama:

    ```bash
    sudo systemctl daemon-reload
    sudo systemctl restart ollama
    ```

    Ollama now also accepts connections from other computers on your network,
    and it has no password: anyone who can reach port 11434 can use it. Block
    that port to other computers in your firewall or, if you are not sure how,
    use a cloud model instead.

Ollama has to be running while you use the local model. If you quit it, open
it again (Mac, Windows) or run `sudo systemctl start ollama` (Linux).

## Step 3. Download and start Goldilocks

1. Make a folder for Goldilocks and download its one file,
    `docker-compose.yml`, into it. There is no code to download.

    On a Mac or Linux:

    ```bash
    mkdir goldilocks
    cd goldilocks
    curl -O https://raw.githubusercontent.com/stfc/goldilocks-agent/main/docker-compose.yml
    ```

    On Windows, in a normal Terminal (not the Admin one from Step 1):

    ```powershell
    mkdir goldilocks
    cd goldilocks
    curl.exe -O https://raw.githubusercontent.com/stfc/goldilocks-agent/main/docker-compose.yml
    ```

    The folder is in your home folder, for example `/Users/<you>/goldilocks`
    or `C:\Users\<you>\goldilocks`. Commands that update, stop or remove
    Goldilocks are run in it: in a new terminal, type `cd goldilocks` first.

2. Start Goldilocks:

    ```bash
    docker compose up -d
    ```

    The first time, this downloads Goldilocks (about 1 GB). It ends with
    `Container goldilocks-agent-1 Started`.

3. Check that it is running:

    ```bash
    docker compose ps
    ```

    `goldilocks-agent-1` should show `Up`.

Goldilocks now runs in the background, and starts again by itself whenever
Docker starts. Docker Desktop (Mac, Windows) doesn't start by itself when you
turn on your computer: open it yourself, or turn on **Start Docker Desktop
when you sign in to your computer** in its **Settings → General**.

## Step 4. Open Goldilocks and set it up

1. Open <http://localhost:8080> in your web browser. Only your own computer
    can open it.
2. Goldilocks asks how familiar you are with computational materials work.
    This only changes how much it explains; you can change it later in
    **Settings**.
3. **Cloud model:** click **Settings** at the bottom left. Under **Chat model
    and API keys**, paste your key next to Claude, OpenAI, Gemini or
    OpenCode Go and click **Save**: it shows "Saved". Close Settings.
4. In the model menu next to the message box, pick your model: **Claude**,
    **OpenAI**, **Gemini** or an **OpenCode Go** model for a cloud model,
    **Qwen3.8-27B** for the local one. The menu starts on Claude. Goldilocks
    remembers your choice.
5. **Materials Project (optional, free):** log in at
    <https://materialsproject.org/api>, copy your API key from that page and
    paste it in **Settings** under **Databases**. Without it, Find in
    Databases searches the other databases.

Keys you save stay on your computer, and each is only ever sent to its own
provider. [Configuration](configuration.md) says where they are kept, and
how to put them in a file instead.

## Step 5. Try each Tool

DFT Workbench downloads what it needs the first time you open it, and MLIP
Playground installs in the background when Goldilocks first starts. After that
both start straight away.

1. **Chat and Find in Databases.** Type `find silicon in the databases` and
    press Enter. The reply lists silicon structures and the databases they
    came from. With the local model, the first reply takes a minute or so
    while the model loads.
2. **DFT Workbench.** In the Tools list on the right, click **DFT
    Workbench**. The first time, it installs goldilocks-core with its models
    and pseudopotentials (about 9 GB) and says it is starting; this takes a
    few minutes. Wait until it shows **Structure Setup**.

    Then drag a structure file (CIF, POSCAR, XYZ, ...) onto the chat, or
    attach it with the paperclip button. To try one, save this
    [silicon CIF](https://raw.githubusercontent.com/stfc/goldilocks-agent/main/app/e2e/fixtures/Si.cif)
    with right-click → Save Link As. Type
    `Open this structure in DFT Workbench, review it, and generate the input files.`
    A card shows each recommended setting and where it comes from; its
    **Open in DFT Workbench** button shows them side by side. The input files
    are under **Files** in the message box.

3. **MLIP Playground.** Close DFT Workbench with the **×** at the top of the
    right-hand panel to get back to the Tools list, and click **MLIP
    Playground**. Your structure is already selected: leave **Singlepoint**
    and click **Run calculation**. The energy appears under **Results**.

    Goldilocks installs MACE (about 6 GB) in the background the first time it
    starts. Until that's done, a calculation says MLIP Playground is still
    installing; try again a few minutes later. Calculations then take
    seconds.

If all three work, your Goldilocks is complete. [Tools](tools.md) describes
everything each Tool can do, and
[Updating and troubleshooting](troubleshooting.md) how to update it, stop it,
and fix common problems.
