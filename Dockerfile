# syntax=docker/dockerfile:1

# --- frontend build ---------------------------------------------------
FROM node:20-slim AS frontend-build
WORKDIR /app/app
# `vendor/` too, not just package.json/lock: package.json's goldilocks-workbench
# dependency is a `file:vendor/goldilocks-workbench-*.tgz` -- `npm ci` needs
# it to already exist, not just be promised by package.json (reproduced
# directly 2026-09-25: `npm error enoent ... open '/app/app/vendor/
# goldilocks-workbench-0.0.4.tgz'` without this). Still copied ahead of the
# full `app/` tree below so this layer only invalidates when deps actually
# change, not on every source edit.
COPY app/package.json app/package-lock.json* ./
COPY app/vendor/ ./vendor/
RUN npm ci
COPY app/ ./
# Overridden by deploy/stfc-cloud/docker-compose.yml (`build:stfc-cloud`,
# Vite's `--mode stfc-cloud` reading `app/.env.stfc-cloud`), which bakes in
# the shared-deployment UI flag (design doc §19.1/§19.2). Default here is the
# plain local/desktop build.
ARG FRONTEND_BUILD_SCRIPT=build
RUN npm run ${FRONTEND_BUILD_SCRIPT}

# --- runtime ------------------------------------------------------------
# Ships uv + Python 3.12 preinstalled (matches pyproject.toml's
# requires-python = ">=3.12"). `uv` stays in the final image (not discarded
# after this build) because MLIP Playground (`uv run --project <path> ...`)
# and DFT Workbench (`uvx --from goldilocks-core[http]==<pin> ...`, PyPI mode
# in core_server.py) both shell out to it at runtime.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS runtime
WORKDIR /app

# Neither `curl` nor `build-essential` is in the base slim image -- needed at
# *runtime*, long after this build finishes:
# - `curl`: the STFC Cloud pre-warm (deploy/stfc-cloud/core-upgrade/) probes
#   a throwaway core with it.
# - `build-essential` (g++/gcc/make): goldilocks-ml's own `dscribe` dependency
#   has no prebuilt wheel for every platform (confirmed missing on
#   linux/arm64, 2026-09-25: the install fails with `error: [Errno 2] No
#   such file or directory: 'g++'` compiling dscribe's C++ extensions from
#   source) -- required for DFT Workbench on such platforms, by the first
#   `uvx` install of goldilocks-core (core_server.py's `_spawn_command()`).
# Magnetic orderings need no external program: since goldilocks-core 0.4.0
# they come from spinforge, an ordinary Python dependency, where 0.3.x ran
# enumlib's `enum.x`, which this image built from source with git and
# gfortran.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl build-essential \
    && rm -rf /var/lib/apt/lists/*

# goldilocks-core itself isn't in the image: core_server.py's PyPI mode
# installs the release core_pin.json names with `uvx` on first use, into
# uv's cache under $HOME (a volume in both compose files), and starts it from
# there. Until core 0.3.0, mMACE needed a fork of mace installed from git, so
# the image baked in core's source and ran it in checkout mode; since then
# core's mMACE dependencies come from PyPI (design doc §19.8). A developer
# checkout still works: set GOLDILOCKS_CORE_PATH and mount it
# (docker-compose.yml).

# `mlip-cli/` must stay a sibling of `src/` -- config.py's mlip_cli_path()
# resolves it relative to the installed package's own file location, not cwd.
COPY pyproject.toml uv.lock ./
COPY src/ ./src/
COPY mlip-cli/ ./mlip-cli/

RUN uv sync --locked --no-group dev

COPY --from=frontend-build /app/app/dist ./app/dist

# Pre-create the mount point for the mlip_cli_venv volume (compose service
# `agent`) with the right ownership before it exists -- Docker seeds a fresh
# named volume from whatever's already at that path in the image, so an
# empty dir owned by `goldilocks` here means the server's startup `uv sync`
# (janus-core[mace] for MLIP Playground, from mlip-cli/uv.lock;
# tools/mlip_playground/environment.py) isn't blocked by a root-owned
# auto-created mount point.
RUN useradd --create-home --home-dir /home/goldilocks goldilocks \
    && mkdir -p /app/mlip-cli/.venv \
    && chown -R goldilocks:goldilocks /app
USER goldilocks
ENV HOME=/home/goldilocks \
    GOLDILOCKS_AGENT_STATIC_DIR=/app/app/dist

EXPOSE 8080

# --no-sync: the venv is already correct from the build-time `uv sync`
# above -- without this, `uv run`'s own implicit sync-check re-resolves
# against pyproject.toml's default groups and silently reinstalls the dev
# group (ruff/pytest/...) on every container start, which both defeats the
# point of `--no-group dev` and needs network access at startup.
CMD ["uv", "run", "--no-sync", "uvicorn", "goldilocks_agent.server:app", "--host", "0.0.0.0", "--port", "8080"]
