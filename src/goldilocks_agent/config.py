"""User preferences and credentials: ``~/.config/goldilocks/config.toml``.

Design doc 11.2: 0600 permissions, never in git, environment variables
override the file. This is a separate file from ``~/.goldilocks/goldilocks.db``
on purpose -- that db is for scientific artifacts and conversation state
(design doc 16); this file is for things like an API key, which aren't
provenance and shouldn't need a database migration to change.
"""

from __future__ import annotations

import os
import tomllib
from datetime import timedelta
from pathlib import Path
from typing import Literal, get_args

import tomli_w

CONFIG_PATH = Path.home() / ".config" / "goldilocks" / "config.toml"

_PROVIDER_ENV_VARS = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "google": "GEMINI_API_KEY",
    "opencode_go": "OPENCODE_GO_API_KEY",
    # Free (not paid) registration key from materialsproject.org -- same
    # storage/precedence rules as the LLM provider keys above, even though
    # it isn't an LLM credential (design doc 11.2 doesn't scope this file to
    # "LLM keys", just "credentials the user provides").
    "materials_project": "MP_API_KEY",
}


def read_config() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    return tomllib.loads(CONFIG_PATH.read_text())


def write_credential(provider: str, api_key: str) -> None:
    if provider not in _PROVIDER_ENV_VARS:
        raise ValueError(f"unknown provider: {provider!r}")
    config = read_config()
    config.setdefault("credentials", {})[provider] = api_key
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(tomli_w.dumps(config))
    CONFIG_PATH.chmod(0o600)


def get_api_key(provider: str) -> str | None:
    """Env var wins over the config file (design doc 11.2: env var is the override)."""
    env_var = _PROVIDER_ENV_VARS.get(provider)
    if env_var and os.environ.get(env_var):
        return os.environ[env_var]
    return read_config().get("credentials", {}).get(provider)


def configured_providers() -> dict[str, bool]:
    """Which providers have a usable key -- presence only, never the key itself."""
    return {provider: bool(get_api_key(provider)) for provider in _PROVIDER_ENV_VARS}


# Design doc 18/12.2: `experience_level` is a user preference like an API key
# (only affects explanation depth, never a scientific value), so it belongs
# here, not in ~/.goldilocks/goldilocks.db -- it was never actually moved out
# of the frontend's localStorage until now.
ExperienceLevel = Literal["new", "familiar", "advanced"]
_EXPERIENCE_LEVELS = set(get_args(ExperienceLevel))


def read_experience_level() -> str | None:
    return read_config().get("preferences", {}).get("experience_level")


def write_experience_level(level: str) -> None:
    if level not in _EXPERIENCE_LEVELS:
        raise ValueError(f"unknown experience level: {level!r}")
    config = read_config()
    config.setdefault("preferences", {})["experience_level"] = level
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(tomli_w.dumps(config))
    # Same file a credential might already live in (or be added to later) --
    # keep it 0600 regardless of which kind of write happens to come first.
    CONFIG_PATH.chmod(0o600)


# MLIP Playground (tools/mlip_playground/client.py) shells out to the real
# `janus` CLI (janus-core[mace]) rather than running a persistent HTTP
# service -- superseding the earlier vendored-janus-api/JANUS_API_PATH
# design (2026-09-15). Its isolated environment lives in-repo at
# `./mlip-cli` (checked in, not user-configurable -- there's no external
# checkout to point at the way there is for goldilocks-core), so unlike
# `read_core_path()` this has no path to read. What's still opt-in is
# *whether* it's allowed to run at all: every fresh checkout/test run
# should not silently install torch/mace (several GB), which the server
# does at startup once this is on (tools/mlip_playground/environment.py,
# #22) -- same "off unless configured" reasoning `read_janus_api_path()`
# used to document, just keyed on a bool now that there's no path left to
# gate on.
def read_mlip_enabled() -> bool:
    env_value = os.environ.get("GOLDILOCKS_AGENT_MLIP_ENABLED")
    if env_value is not None:
        return env_value.strip().lower() not in ("", "0", "false", "no")
    return bool(read_config().get("mlip", {}).get("enabled"))


def mlip_cli_path() -> Path:
    """`./mlip-cli`, resolved relative to this checkout, not the cwd."""
    return Path(__file__).resolve().parents[2] / "mlip-cli"


MLIP_DEVICES = ("cpu", "cuda")


def read_mlip_device() -> str:
    """Where MLIP Playground's janus-core worker runs MACE:
    `GOLDILOCKS_AGENT_MLIP_DEVICE`, `cpu` (the default) or `cuda`. Raises
    `ValueError` for any other value, so a typo stops the server at startup
    instead of surfacing at the first calculation. No `mps`: MACE-MP runs in
    float64, which Apple's MPS doesn't support."""
    value = os.environ.get("GOLDILOCKS_AGENT_MLIP_DEVICE", "").strip().lower()
    device = value or "cpu"
    if device not in MLIP_DEVICES:
        raise ValueError(
            f"GOLDILOCKS_AGENT_MLIP_DEVICE must be one of {', '.join(MLIP_DEVICES)}, "
            f"not {value!r}"
        )
    return device


def _read_positive(name: str, kind: type, default):
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    try:
        number = kind(value)
    except ValueError:
        number = 0
    if number <= 0:
        raise ValueError(f"{name} must be a positive {kind.__name__}, not {value!r}")
    return number


def read_mlip_gpu_pool_gb() -> float | None:
    """`GOLDILOCKS_AGENT_MLIP_GPU_POOL_GB`: the GPU memory MLIP Playground's
    jobs and standby workers may hold together (#20), or `None` (unset: no
    GPU budget, which the shared deployment refuses to run with)."""
    return _read_positive("GOLDILOCKS_AGENT_MLIP_GPU_POOL_GB", float, None)


def read_mlip_max_jobs() -> int:
    """`GOLDILOCKS_AGENT_MLIP_MAX_JOBS`: how many MLIP calculations run at
    once, 1 by default. Each takes a CPU core and host RAM besides its GPU
    memory."""
    return _read_positive("GOLDILOCKS_AGENT_MLIP_MAX_JOBS", int, 1)


def read_mlip_standbys() -> int:
    """`GOLDILOCKS_AGENT_MLIP_STANDBYS`: how many janus-core workers wait warm,
    model loaded, 1 by default."""
    return _read_positive("GOLDILOCKS_AGENT_MLIP_STANDBYS", int, 1)


# `core_server.py` reads this to auto-start goldilocks-core's own HTTP
# backend for the embedded DFT Workbench UI. Optional override for someone
# actively developing goldilocks-core itself: if set, `core_server.py` runs
# the checkout's own `uv run --directory <path> poe serve` instead of the
# published PyPI package (see `read_core_autostart_enabled()` below) --
# picks up local, uncommitted changes to core the same session, which the
# published package obviously can't. Most users don't need this at all now
# that goldilocks-core is on PyPI (2026-09-24).
def read_core_path() -> str | None:
    env_value = os.environ.get("GOLDILOCKS_CORE_PATH")
    if env_value:
        return env_value
    return read_config().get("core", {}).get("path")


# Whether `core_server.py` is allowed to auto-start goldilocks-core at all
# when `read_core_path()` is unset -- spawns the real published PyPI
# package (`uvx --from goldilocks-core[http]==<release> goldilocks serve
# http`, pinned by `core_server.CORE_PYPI_REQUIREMENT`, no checkout needed)
# rather than doing nothing. Off by default, same
# opt-in-gate reasoning as `read_mlip_enabled()`: a shared/hosted deployment
# must not have its agent server silently reach out to PyPI and spawn a
# whole separate ML-heavy Python process just because network access
# happens to work -- local/desktop users turn this on deliberately.
def read_core_autostart_enabled() -> bool:
    env_value = os.environ.get("GOLDILOCKS_AGENT_CORE_AUTOSTART")
    if env_value is not None:
        return env_value.strip().lower() not in ("", "0", "false", "no")
    return bool(read_config().get("core", {}).get("autostart"))


# Shared/anonymous multi-user deployment (STFC Cloud, design doc §19) --
# distinct from the single local user this package otherwise assumes.
# `server.py` reads this to stop leaking cross-user state that only makes
# sense for one person on their own machine: the `projects`/`conversations`
# tables have no per-user column and never will (§19.2 -- retrofitting
# isolation onto them was explicitly rejected in favor of just not exposing
# the feature at all here), and the global `experience_level` preference
# file would otherwise apply one person's setting to every concurrent user.
def read_shared_deployment_enabled() -> bool:
    env_value = os.environ.get("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT")
    if env_value is not None:
        return env_value.strip().lower() not in ("", "0", "false", "no")
    return bool(read_config().get("shared_deployment", {}).get("enabled"))


# How long the shared deployment keeps a chat nobody has used: the server
# holds every visitor's history (the checkpointer) so that each request
# carries only the new message and a reloaded tab can read its chat back,
# and chat_retention.py deletes it once it has been idle this long.
def read_chat_retention() -> timedelta:
    raw = os.environ.get("GOLDILOCKS_AGENT_CHAT_RETENTION_HOURS", "").strip()
    hours = float(raw) if raw else 24.0
    if not hours > 0:
        raise ValueError(
            f"GOLDILOCKS_AGENT_CHAT_RETENTION_HOURS={raw!r} is not a positive number"
        )
    return timedelta(hours=hours)
