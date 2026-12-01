"""MLIP Playground's janus-core environment (`./mlip-cli`) and the MACE model
it runs, installed at server startup, never inside a request (#22).

`install()` syncs `./mlip-cli` to its committed lockfile and downloads
`MACE_MP_MODEL`. Both are fast no-ops once done. The server starts it in the
background (`start_install()`, from `server.lifespan`) when MLIP Playground
is enabled and offered; `uv run poe install-mlip` runs it by hand.

While it runs, or after it failed, `check_ready()` refuses calculations at
once with the reason, instead of letting a request install several GB under
the calculation's timeout. Calculations run `janus` with `uv run --no-sync`
(`client.py`), so they never install anything themselves.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from goldilocks_agent.config import mlip_cli_path

logger = logging.getLogger(__name__)

# The MACE-MP-0 model `janus --arch mace_mp` runs, passed as `--model` by
# `client.py` and downloaded by `install()`, so the two can't differ. "small"
# is janus-core's own default for mace_mp, and MIT-licensed.
MACE_MP_MODEL = "small"

_status: Literal["not_started", "installing", "ready", "failed"] = "not_started"
_failure: str | None = None
# asyncio keeps only a weak reference to a task; this keeps the running
# install alive until it finishes.
_install_task: asyncio.Task | None = None


def check_ready() -> None:
    """Raises `RuntimeError` while the startup install runs or after it failed.

    Passes when it finished, and when this process never started one (tests,
    or an environment installed by hand); `janus_installed()` covers the
    latter."""
    if _status == "installing":
        raise RuntimeError(
            "MLIP Playground is still installing janus-core and its MACE "
            "model (a few GB, first start only). Try again in a few minutes."
        )
    if _status == "failed":
        raise RuntimeError(f"MLIP Playground's install failed: {_failure}")


def janus_installed(cli_path: Path) -> bool:
    """Whether `cli_path`'s environment has the `janus` executable."""
    venv = cli_path / ".venv"
    return (venv / "bin" / "janus").exists() or (
        venv / "Scripts" / "janus.exe"
    ).exists()


async def _run(*args: str) -> None:
    """Runs one install step to completion, with no timeout: the first sync
    downloads several GB. Raises `RuntimeError` with the end of its stderr."""
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
    )
    try:
        _, stderr = await proc.communicate()
    except asyncio.CancelledError:
        proc.kill()
        raise
    if proc.returncode != 0:
        tail = "\n".join(stderr.decode(errors="replace").strip().splitlines()[-20:])
        raise RuntimeError(f"`{' '.join(args[:3])}` failed: {tail}")


async def install() -> None:
    """Syncs `./mlip-cli` to its lockfile (`uv sync --locked`), then downloads
    `MACE_MP_MODEL` into mace-torch's cache. Raises `RuntimeError` if either
    step fails."""
    cli_path = mlip_cli_path()
    await _run("uv", "sync", "--locked", "--project", str(cli_path))
    await _run(
        "uv",
        "run",
        "--no-sync",
        "--project",
        str(cli_path),
        "python",
        str(cli_path / "download_model.py"),
        MACE_MP_MODEL,
    )


async def _install_and_record(on_ready: Callable[[], None] | None) -> None:
    global _status, _failure
    try:
        await install()
    except RuntimeError as exc:
        _status, _failure = "failed", str(exc)
        logger.error("MLIP Playground install failed: %s", exc)
        return
    _status = "ready"
    logger.info("MLIP Playground environment ready")
    if on_ready is not None:
        on_ready()


def start_install(on_ready: Callable[[], None] | None = None) -> asyncio.Task:
    """Marks the environment as installing, at once, and runs `install()` in
    the background on the running event loop, then calls `on_ready` if it
    succeeded (the server warms the first worker there). A failure is logged
    and kept for `check_ready()`. Returns the task."""
    global _status, _failure, _install_task
    _status, _failure = "installing", None
    logger.info("Installing MLIP Playground's environment in the background")
    _install_task = asyncio.create_task(_install_and_record(on_ready))
    return _install_task
