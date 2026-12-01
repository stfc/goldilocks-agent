"""Pre-warmed janus-core worker processes for MLIP Playground (#162).

A worker is `mlip-cli/worker.py`, run in `./mlip-cli`'s own environment: it
loads the MACE model, says it's ready, runs one job and exits (protocol in
its docstring). One worker is kept warm as the standby. `run_job()` takes
it and starts warming the next at once, so a calculation doesn't wait for
torch, janus-core and the model to load -- 2 s of a 2.75 s CLI single point
on a Mac CPU, and on a GPU the CUDA start-up too.

One job per process, as goldilocks-core does for mMACE ranking (core#285):
memory and GPU memory are returned after every job, and every exit path --
result, error, timeout, cancellation -- kills the job's whole process
group (`uv run` and the Python it starts), so no worker outlives its job.
A worker also exits on its own when its stdin closes, so one can't outlive
the server either.

Junwen chose this over the per-call `janus` CLI (it reloaded the model every
time) and over a long-lived HTTP service like the deleted `janus-api`
(no port; nothing stays resident across jobs), 2026-12-01.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import tempfile
from dataclasses import dataclass
from typing import IO

from goldilocks_agent.config import mlip_cli_path, read_mlip_device
from goldilocks_agent.tools.mlip_playground.environment import MACE_MP_MODEL

# A cold worker imports torch and janus-core, loads the model and, on a GPU,
# initialises CUDA before it's ready.
_READY_TIMEOUT = 180.0
# The calculation itself, once a ready worker has the job.
_JOB_TIMEOUT = 300.0
# The longest protocol line read: a result carries band YAML and SVG plots,
# megabytes for a large cell.
_LINE_LIMIT = 256 * 1024 * 1024


@dataclass
class _Worker:
    process: asyncio.subprocess.Process
    # A file, not a pipe: nobody reads stderr while a standby waits, and a
    # full pipe would block the worker mid-import.
    stderr: IO[bytes]

    def stderr_tail(self, lines: int = 20) -> str:
        self.stderr.seek(0)
        text = self.stderr.read().decode(errors="replace").strip()
        return "\n".join(text.splitlines()[-lines:])

    def kill(self) -> None:
        """Kills the worker's process group, if any of it is left, and
        closes its stderr file."""
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.process.pid, signal.SIGKILL)
        self.stderr.close()


def _parse(line: bytes) -> dict:
    """One protocol message; `{}` for nothing or anything that isn't one."""
    try:
        message = json.loads(line)
    except ValueError:
        return {}
    return message if isinstance(message, dict) else {}


def _worker_command() -> list[str]:
    cli_path = mlip_cli_path()
    return [
        "uv",
        "run",
        "--no-sync",
        "--project",
        str(cli_path),
        "python",
        str(cli_path / "worker.py"),
        "--device",
        read_mlip_device(),
        "--model",
        MACE_MP_MODEL,
    ]


async def _start_worker() -> _Worker:
    """Starts a worker in its own process group and waits until it's ready.
    Raises `RuntimeError` with the worker's reason (or its stderr) if it
    exits or reports an error instead; kills it if this is cancelled."""
    # Closed by `_Worker.kill()`: it lives as long as the worker, not a block.
    stderr = tempfile.TemporaryFile()  # noqa: SIM115
    try:
        process = await asyncio.create_subprocess_exec(
            *_worker_command(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=stderr,
            start_new_session=True,
            limit=_LINE_LIMIT,
        )
    except BaseException:
        stderr.close()
        raise
    worker = _Worker(process, stderr)
    try:
        line = await asyncio.wait_for(process.stdout.readline(), _READY_TIMEOUT)
    except TimeoutError:
        worker.kill()
        raise RuntimeError(
            f"MLIP worker wasn't ready after {_READY_TIMEOUT:.0f} s"
        ) from None
    except BaseException:
        worker.kill()
        raise
    message = _parse(line)
    if message.get("status") != "ready":
        reason = message.get("error") or worker.stderr_tail() or "exited at start"
        worker.kill()
        raise RuntimeError(f"MLIP worker failed to start: {reason}")
    return worker


# The standby: a task that resolves to a ready worker. Created on the event
# loop that will use it; `run_job()` drops one left from another loop.
_standby: asyncio.Task[_Worker] | None = None


def _discard(task: asyncio.Task[_Worker]) -> None:
    """Gets rid of a standby nobody will take: kills its worker if it got
    one, else cancels the start (which kills it). A start left on a closed
    event loop can't be cancelled any more; its worker exits once its stdin
    closes."""
    if not task.done():
        with contextlib.suppress(RuntimeError):
            task.cancel()
    elif not task.cancelled() and task.exception() is None:
        task.result().kill()


def warm_standby() -> None:
    """Starts warming a standby worker on the running event loop, unless one
    is already warming or ready there."""
    global _standby
    loop = asyncio.get_running_loop()
    if _standby is not None and _standby.get_loop() is not loop:
        _discard(_standby)
        _standby = None
    if _standby is None:
        _standby = loop.create_task(_start_worker())
        # Retrieves a failed start's exception so asyncio doesn't log it as
        # never retrieved; the job that takes this standby still sees it.
        _standby.add_done_callback(lambda task: task.cancelled() or task.exception())


async def _send(worker: _Worker, job: dict) -> bytes:
    """Gives the worker its job and returns its reply line, without waiting
    for the process to exit: a Python that imported torch takes most of a
    second to shut down, and the caller kills it anyway. Empty if the
    worker exited without replying."""
    process = worker.process
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        process.stdin.write((json.dumps(job) + "\n").encode())
        await process.stdin.drain()
        process.stdin.close()
    return await process.stdout.readline()


async def _take_standby() -> _Worker:
    """The standby once it's ready, with the next one already warming. A
    standby that died while it waited (killed for memory, say) is replaced
    once by the next."""
    global _standby
    for attempt in range(2):
        warm_standby()
        taken, _standby = _standby, None
        warm_standby()
        worker = await taken
        if worker.process.returncode is None or attempt == 1:
            return worker
        worker.kill()
    raise AssertionError("unreachable")


async def run_job(job: dict) -> dict:
    """Runs `job` (see `mlip-cli/worker.py`'s protocol) on the standby worker,
    starting the next standby at once, and returns the worker's result.
    Raises `RuntimeError` with the worker's error, on a timeout, or if the
    worker couldn't start or exited without a result. The job's process
    group is killed on every way out, cancellation included."""
    worker = await _take_standby()
    try:
        stdout = await asyncio.wait_for(_send(worker, job), _JOB_TIMEOUT)
    except TimeoutError:
        raise RuntimeError(
            f"MLIP {job['calculation']} timed out after {_JOB_TIMEOUT:.0f} s"
        ) from None
    finally:
        tail = worker.stderr_tail()
        worker.kill()
    reply = _parse(stdout)
    if "result" in reply:
        return reply["result"]
    raise RuntimeError(
        reply.get("error") or f"MLIP worker exited without a result: {tail}"
    )


async def shutdown() -> None:
    """Kills the standby worker, ready or still starting."""
    global _standby
    if _standby is None:
        return
    task, _standby = _standby, None
    if task.get_loop() is asyncio.get_running_loop() and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, RuntimeError):
            await task
    else:
        _discard(task)
