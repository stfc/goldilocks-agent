"""MLIP Playground's pre-warmed worker processes (#162), against a stand-in
worker that speaks `mlip-cli/worker.py`'s protocol without janus-core, so
these run anywhere. What they pin is process hygiene: a job runs on a warm
standby, the next standby warms at once, and nothing a job started is left
running after a result, an error, a timeout or a cancellation.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from goldilocks_agent.tools.mlip_playground import limits, workers

# Each mode is one way a worker can behave. "hang" and "slow_start" record
# their pid (and "hang" a child's) so a test can check they're gone.
_STAND_IN = """\
import json, os, subprocess, sys, time

mode, record = sys.argv[1], sys.argv[2]
if mode == "fail_start":
    print(json.dumps({"error": "RuntimeError: no usable GPU"}), flush=True)
    sys.exit(1)
if mode == "crash_start":
    print("Traceback: import failed", file=sys.stderr, flush=True)
    sys.exit(1)
if mode == "slow_start":
    open(record, "w").write(str(os.getpid()))
    time.sleep(60)
print(json.dumps({"status": "ready"}), flush=True)
line = sys.stdin.readline()
if not line:
    sys.exit(0)
job = json.loads(line)
if mode == "ok":
    print(json.dumps({"result": {"echo": job}}), flush=True)
elif mode == "error":
    print(json.dumps({"error": "ValueError: unreadable structure"}), flush=True)
    sys.exit(1)
elif mode == "silent_exit":
    print("Segmentation fault", file=sys.stderr, flush=True)
    sys.exit(139)
elif mode == "hang":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    open(record, "w").write(f"{os.getpid()} {child.pid}")
    time.sleep(60)
"""

_JOB = {"calculation": "singlepoint", "params": {}, "structure": {"name": "x"}}


@pytest.fixture
def stand_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Makes workers run the stand-in. Call it with the modes successive
    workers take; the last one repeats. Returns the file a recording mode
    writes its pids to."""
    script = tmp_path / "stand_in.py"
    script.write_text(_STAND_IN)
    record = tmp_path / "pids"
    monkeypatch.setattr(workers, "_standbys", [])
    monkeypatch.setattr(workers, "_capacity", None)
    for name in ("DEVICE", "GPU_POOL_GB", "MAX_JOBS", "STANDBYS"):
        monkeypatch.delenv(f"GOLDILOCKS_AGENT_MLIP_{name}", raising=False)

    def use(*modes: str) -> Path:
        queue = list(modes)

        def command() -> list[str]:
            mode = queue.pop(0) if len(queue) > 1 else queue[0]
            return [sys.executable, str(script), mode, str(record)]

        monkeypatch.setattr(workers, "_worker_command", command)
        return record

    return use


def _gone(pid: int) -> bool:
    """Whether `pid` no longer runs (a zombie waiting to be reaped counts as
    gone: it can't do anything)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True
    ).stdout.strip()
    return state == "" or state.startswith("Z")


async def _wait_until(condition, timeout: float = 5.0) -> bool:
    for _ in range(int(timeout / 0.05)):
        if condition():
            return True
        await asyncio.sleep(0.05)
    return condition()


async def _recorded_pids(record: Path) -> list[int]:
    assert await _wait_until(lambda: record.exists() and record.read_text())
    return [int(pid) for pid in record.read_text().split()]


def test_a_job_runs_on_the_warm_standby_and_the_next_one_warms(stand_in) -> None:
    stand_in("ok")

    async def scenario() -> None:
        workers.warm_standbys()
        first = await workers._standbys[0]

        result = await workers.run_job(_JOB, 1.5)

        # On the CPU (the default) there's no GPU budget, so no cap.
        assert result == {"echo": {**_JOB, "gpu_memory_gib": None}}
        assert await _wait_until(lambda: _gone(first.process.pid))
        second = await workers._standbys[0]
        assert second.process.pid != first.process.pid
        assert second.process.returncode is None
        await workers.shutdown()
        assert await _wait_until(lambda: _gone(second.process.pid))
        assert workers._standbys == []

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("error", "ValueError: unreadable structure"),
        ("silent_exit", "exited without a result: Segmentation fault"),
    ],
)
def test_a_failed_job_names_the_reason(stand_in, mode: str, message: str) -> None:
    stand_in(mode, "ok")

    async def scenario() -> None:
        with pytest.raises(RuntimeError, match=message):
            await workers.run_job(_JOB, 1.5)
        await workers.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("fail_start", "failed to start: RuntimeError: no usable GPU"),
        ("crash_start", "failed to start: Traceback: import failed"),
    ],
)
def test_a_worker_that_cant_start_names_the_reason(
    stand_in, mode: str, message: str
) -> None:
    """With `cuda` and no usable GPU, say, the worker reports it instead of
    getting ready; the next job gets a fresh worker."""
    stand_in(mode, "ok")

    async def scenario() -> None:
        with pytest.raises(RuntimeError, match=message):
            await workers.run_job(_JOB, 1.5)
        assert (await workers.run_job(_JOB, 1.5))["echo"][
            "calculation"
        ] == "singlepoint"
        await workers.shutdown()

    asyncio.run(scenario())


def test_a_timed_out_job_leaves_nothing_running(
    stand_in, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker and the process it started are both killed: the whole
    process group goes."""
    record = stand_in("hang", "ok")
    monkeypatch.setattr(workers, "_JOB_TIMEOUT", 1.0)

    async def scenario() -> None:
        with pytest.raises(RuntimeError, match="timed out after 1 s"):
            await workers.run_job(_JOB, 1.5)
        worker, child = await _recorded_pids(record)
        assert await _wait_until(lambda: _gone(worker) and _gone(child))
        await workers.shutdown()

    asyncio.run(scenario())


def test_a_cancelled_job_leaves_nothing_running(stand_in) -> None:
    """Stop in the chat, or a dropped connection, cancels the call."""
    record = stand_in("hang", "ok")

    async def scenario() -> None:
        job = asyncio.create_task(workers.run_job(_JOB, 1.5))
        worker, child = await _recorded_pids(record)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert await _wait_until(lambda: _gone(worker) and _gone(child))
        await workers.shutdown()

    asyncio.run(scenario())


def test_a_standby_that_died_while_waiting_is_replaced(stand_in) -> None:
    """Killed for memory while it waited, say: the job takes the next one."""
    stand_in("ok")

    async def scenario() -> None:
        workers.warm_standbys()
        standby = await workers._standbys[0]
        standby.process.kill()
        await standby.process.wait()

        assert (await workers.run_job(_JOB, 1.5))["echo"][
            "calculation"
        ] == "singlepoint"
        await workers.shutdown()

    asyncio.run(scenario())


def test_shutdown_kills_a_standby_that_is_still_starting(stand_in) -> None:
    record = stand_in("slow_start")

    async def scenario() -> None:
        workers.warm_standbys()
        (worker,) = await _recorded_pids(record)

        await workers.shutdown()

        assert await _wait_until(lambda: _gone(worker))

    asyncio.run(scenario())


def test_a_worker_exits_when_its_stdin_closes(tmp_path: Path) -> None:
    """A standby can't outlive the server: its stdin closes with it."""
    script = tmp_path / "stand_in.py"
    script.write_text(_STAND_IN)
    worker = subprocess.Popen(
        [sys.executable, str(script), "ok", str(tmp_path / "pids")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert json.loads(worker.stdout.readline()) == {"status": "ready"}

    worker.stdin.close()

    assert worker.wait(timeout=5) == 0
    worker.stdout.close()


def test_on_a_gpu_budget_each_job_carries_its_cap(
    stand_in, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker caps itself at the job's reservation (#20)."""
    stand_in("ok")
    monkeypatch.setenv("GOLDILOCKS_AGENT_MLIP_DEVICE", "cuda")
    monkeypatch.setenv("GOLDILOCKS_AGENT_MLIP_GPU_POOL_GB", "20")

    async def scenario() -> None:
        result = await workers.run_job(_JOB, 3.5)
        assert result["echo"]["gpu_memory_gib"] == 3.5
        await workers.shutdown()

    asyncio.run(scenario())


def test_the_configured_number_of_standbys_stays_warm(
    stand_in, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two requests at once both find a warm worker; each one taken is
    replaced at once."""
    stand_in("ok")
    monkeypatch.setenv("GOLDILOCKS_AGENT_MLIP_STANDBYS", "2")
    monkeypatch.setenv("GOLDILOCKS_AGENT_MLIP_MAX_JOBS", "2")

    async def scenario() -> None:
        workers.warm_standbys()
        warm = [await task for task in workers._standbys]
        assert len(warm) == 2

        results = await asyncio.gather(
            workers.run_job(_JOB, 1.0), workers.run_job(_JOB, 1.0)
        )

        assert len(results) == 2
        assert len(workers._standbys) == 2
        assert await _wait_until(
            lambda: all(_gone(worker.process.pid) for worker in warm)
        )
        await workers.shutdown()

    asyncio.run(scenario())


def _capacity(pool: float | None, max_jobs: int = 8, standbys: int = 0):
    return workers._Capacity(pool, standbys, max_jobs)


def test_a_small_job_starts_while_a_large_one_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """First fit: room for the small job, none yet for the large one."""
    monkeypatch.setattr(workers, "_QUEUE_WAIT", 5.0)

    async def scenario() -> None:
        capacity = _capacity(10.0)
        await capacity.acquire(8.0)
        large = asyncio.create_task(capacity.acquire(5.0))
        await asyncio.sleep(0.05)

        await asyncio.wait_for(capacity.acquire(2.0), 1.0)
        assert not large.done()

        capacity.release(8.0)
        await asyncio.wait_for(large, 1.0)
        assert capacity.reserved == 7.0 and capacity.jobs == 2

    asyncio.run(scenario())


def test_a_job_waits_for_room_then_gives_up_as_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workers, "_QUEUE_WAIT", 0.2)

    async def scenario() -> None:
        capacity = _capacity(None, max_jobs=1)
        await capacity.acquire(0.0)

        with pytest.raises(limits.MlipBusy, match="busy"):
            await capacity.acquire(0.0)
        assert capacity.jobs == 1

    asyncio.run(scenario())


def test_standbys_take_their_share_of_the_pool() -> None:
    async def scenario() -> None:
        capacity = _capacity(10.0, standbys=2)
        assert capacity.free_for_jobs == 10.0 - 2 * limits.STANDBY_GIB

        with pytest.raises(limits.MlipRequestRejected, match="more than"):
            await capacity.acquire(capacity.free_for_jobs + 0.1)

    asyncio.run(scenario())


def test_a_cancelled_wait_holds_no_room(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop in the chat while a job waits: it leaves nothing reserved."""
    monkeypatch.setattr(workers, "_QUEUE_WAIT", 5.0)

    async def scenario() -> None:
        capacity = _capacity(10.0, max_jobs=1)
        await capacity.acquire(4.0)
        waiting = asyncio.create_task(capacity.acquire(4.0))
        await asyncio.sleep(0.05)

        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        capacity.release(4.0)

        assert capacity.jobs == 0 and capacity.reserved == 0.0

    asyncio.run(scenario())


def _worker_module():
    """`mlip-cli/worker.py`, loaded from its path: its top level needs only
    the standard library and numpy, both in the agent's environment."""
    import importlib.util

    path = Path(__file__).resolve().parents[2] / "mlip-cli" / "worker.py"
    spec = importlib.util.spec_from_file_location("mlip_worker", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OutOfMemoryError(RuntimeError):
    """Stands in for torch's, which the agent's environment doesn't have."""


@pytest.mark.parametrize(
    ("exc", "out_of_memory"),
    [
        (OutOfMemoryError("CUDA out of memory. Tried to allocate 2.00 GiB"), True),
        # MACE is TorchScript, which reraises the allocator's refusal as a
        # plain RuntimeError (seen on the A100, 2026-12-01).
        (
            RuntimeError(
                "The following operation failed in the TorchScript interpreter.\n"
                "RuntimeError: CUDA out of memory. Tried to allocate 610.00 MiB. "
                "1.50 GiB allowed;"
            ),
            True,
        ),
        (ValueError("unreadable structure"), False),
    ],
)
def test_a_job_past_its_gpu_share_is_recognised(exc, out_of_memory: bool) -> None:
    """So the user reads which share the calculation outgrew, not a
    TorchScript traceback."""
    assert _worker_module()._out_of_gpu_memory(exc) is out_of_memory


def test_a_standby_left_by_a_closed_event_loop_is_replaced(stand_in) -> None:
    """Each `asyncio.run` (a test, a script) leaves a standby on its loop; the
    next loop's job kills it and runs on a fresh one."""
    stand_in("ok")

    async def first() -> int:
        await workers.run_job(_JOB, 1.0)
        return (await workers._standbys[0]).process.pid

    left = asyncio.run(first())

    async def second() -> None:
        result = await workers.run_job(_JOB, 1.0)
        assert result["echo"]["calculation"] == "singlepoint"
        assert await _wait_until(lambda: _gone(left))
        await workers.shutdown()

    asyncio.run(second())
