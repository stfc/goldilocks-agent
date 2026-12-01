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

from goldilocks_agent.config import (
    mlip_cli_path,
    read_mlip_device,
    read_mlip_gpu_pool_gb,
    read_mlip_max_jobs,
    read_mlip_standbys,
)
from goldilocks_agent.tools.mlip_playground import limits
from goldilocks_agent.tools.mlip_playground.environment import MACE_MP_MODEL

# A cold worker imports torch and janus-core, loads the model and, on a GPU,
# initialises CUDA before it's ready.
_READY_TIMEOUT = 180.0
# The calculation itself, once a ready worker has the job.
_JOB_TIMEOUT = 300.0
# How long a job waits for room before it's refused as busy (#20): a short
# wait is better for the user than an immediate refusal.
_QUEUE_WAIT = 60.0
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
        closes its stdin pipe and stderr file."""
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.process.pid, signal.SIGKILL)
        # A worker left by an event loop that has since closed (a standby
        # from an earlier `asyncio.run`) can't close its pipe on that loop;
        # the SIGKILL above has already ended it.
        with contextlib.suppress(RuntimeError):
            if not self.process.stdin.is_closing():
                self.process.stdin.close()
        self.stderr.close()

    async def stop(self) -> None:
        """Kills the worker and waits for it to exit, which after SIGKILL
        takes milliseconds, so asyncio closes its pipes. The wait survives a
        cancellation of the caller."""
        self.kill()
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(self.process.wait()), 5.0)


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
        await worker.stop()
        raise RuntimeError(
            f"MLIP worker wasn't ready after {_READY_TIMEOUT:.0f} s"
        ) from None
    except BaseException:
        await worker.stop()
        raise
    message = _parse(line)
    if message.get("status") != "ready":
        reason = message.get("error") or worker.stderr_tail() or "exited at start"
        await worker.stop()
        raise RuntimeError(f"MLIP worker failed to start: {reason}")
    return worker


# The standbys: tasks that resolve to ready workers, oldest first. Created on
# the event loop that will use them; one left from another loop is dropped.
_standbys: list[asyncio.Task[_Worker]] = []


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


def _retrieve(task: asyncio.Task[_Worker]) -> None:
    """Retrieves a failed start's exception, so asyncio doesn't log it as
    never retrieved; the job that takes this standby still sees it."""
    if not task.cancelled():
        task.exception()


def warm_standbys() -> None:
    """Starts warming standby workers on the running event loop until
    `GOLDILOCKS_AGENT_MLIP_STANDBYS` of them are warming or ready."""
    loop = asyncio.get_running_loop()
    for task in [task for task in _standbys if task.get_loop() is not loop]:
        _discard(task)
        _standbys.remove(task)
    while len(_standbys) < read_mlip_standbys():
        task = loop.create_task(_start_worker())
        task.add_done_callback(_retrieve)
        _standbys.append(task)


def _ready(task: asyncio.Task[_Worker]) -> bool:
    return task.done() and not task.cancelled() and task.exception() is None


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
    """A ready standby if there is one, else the oldest once it's ready; a
    new one starts warming in its place at once. A standby that died while
    it waited (killed for memory, say) is replaced once by another."""
    for attempt in range(2):
        warm_standbys()
        taken = next((task for task in _standbys if _ready(task)), _standbys[0])
        _standbys.remove(taken)
        warm_standbys()
        worker = await taken
        if worker.process.returncode is None or attempt == 1:
            return worker
        await worker.stop()
    raise AssertionError("unreachable")


class _Capacity:
    """Room for MLIP jobs: at most `max_jobs` at once and, on a GPU budget,
    their reservations within the pool less the standbys' share. A job
    starts as soon as it fits -- first fit, so a small job isn't held behind
    a large one waiting -- and waits at most `_QUEUE_WAIT` otherwise."""

    def __init__(self, pool_gib: float | None, standbys: int, max_jobs: int) -> None:
        self.loop = asyncio.get_running_loop()
        self.max_jobs = max_jobs
        self.free_for_jobs = (
            None if pool_gib is None else pool_gib - standbys * limits.STANDBY_GIB
        )
        self.jobs = 0
        self.reserved = 0.0
        self._waiters: set[asyncio.Future] = set()

    def _fits(self, gib: float) -> bool:
        if self.jobs >= self.max_jobs:
            return False
        return self.free_for_jobs is None or self.reserved + gib <= self.free_for_jobs

    async def acquire(self, gib: float) -> None:
        if self.free_for_jobs is not None and gib > self.free_for_jobs:
            raise limits.MlipRequestRejected(
                f"This calculation needs {gib:.1f} GiB of GPU memory, more than "
                f"MLIP Playground's {self.free_for_jobs:.1f} GiB."
            )
        deadline = self.loop.time() + _QUEUE_WAIT
        while not self._fits(gib):
            remaining = deadline - self.loop.time()
            if remaining <= 0:
                raise limits.MlipBusy(
                    f"MLIP Playground is busy ({self.jobs} calculations running). "
                    "Try again in a minute."
                )
            waiter = self.loop.create_future()
            self._waiters.add(waiter)
            try:
                await asyncio.wait_for(waiter, remaining)
            except TimeoutError:
                pass
            finally:
                self._waiters.discard(waiter)
        self.jobs += 1
        self.reserved += gib

    def release(self, gib: float) -> None:
        """Synchronous, so it also runs under cancellation."""
        self.jobs -= 1
        self.reserved -= gib
        for waiter in self._waiters:
            if not waiter.done():
                waiter.set_result(None)


_capacity: _Capacity | None = None


def _current_capacity() -> _Capacity:
    """This event loop's capacity, from the current settings. The GPU pool
    counts only on the GPU."""
    global _capacity
    if _capacity is None or _capacity.loop is not asyncio.get_running_loop():
        pool = read_mlip_gpu_pool_gb() if read_mlip_device() == "cuda" else None
        _capacity = _Capacity(pool, read_mlip_standbys(), read_mlip_max_jobs())
    return _capacity


async def run_job(job: dict, gpu_gib: float) -> dict:
    """Runs `job` (see `mlip-cli/worker.py`'s protocol) on a standby worker
    once there's room for it, and returns the worker's result. `gpu_gib` is
    the job's reservation (`limits.JobSize.gpu_gib()`): on a GPU budget it's
    held in the pool and the worker caps itself there.

    Raises `limits.MlipBusy` if there's no room within the wait,
    `limits.MlipRequestRejected` if the job can never fit, and
    `RuntimeError` with the worker's error, on a timeout, or if the worker
    couldn't start or exited without a result. The job's room is given back
    and its process group killed on every way out, cancellation included."""
    capacity = _current_capacity()
    budgeted = capacity.free_for_jobs is not None
    reserved = gpu_gib if budgeted else 0.0
    await capacity.acquire(reserved)
    try:
        return await _run_on_standby(
            {**job, "gpu_memory_gib": gpu_gib if budgeted else None}
        )
    finally:
        capacity.release(reserved)


async def _run_on_standby(job: dict) -> dict:
    worker = await _take_standby()
    try:
        stdout = await asyncio.wait_for(_send(worker, job), _JOB_TIMEOUT)
    except TimeoutError:
        raise RuntimeError(
            f"MLIP {job['calculation']} timed out after {_JOB_TIMEOUT:.0f} s"
        ) from None
    finally:
        tail = worker.stderr_tail()
        await worker.stop()
    reply = _parse(stdout)
    if "result" in reply:
        return reply["result"]
    raise RuntimeError(
        reply.get("error") or f"MLIP worker exited without a result: {tail}"
    )


async def shutdown() -> None:
    """Kills the standby workers, ready or still starting."""
    loop = asyncio.get_running_loop()
    while _standbys:
        task = _standbys.pop()
        if task.get_loop() is not loop:
            _discard(task)
        elif not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, RuntimeError):
                await task
        elif _ready(task):
            await task.result().stop()
