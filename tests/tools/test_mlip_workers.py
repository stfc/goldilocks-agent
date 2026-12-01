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

from goldilocks_agent.tools.mlip_playground import workers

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
    monkeypatch.setattr(workers, "_standby", None)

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
        workers.warm_standby()
        first = await workers._standby

        result = await workers.run_job(_JOB)

        assert result == {"echo": _JOB}
        assert await _wait_until(lambda: _gone(first.process.pid))
        second = await workers._standby
        assert second.process.pid != first.process.pid
        assert second.process.returncode is None
        await workers.shutdown()
        assert await _wait_until(lambda: _gone(second.process.pid))
        assert workers._standby is None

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
            await workers.run_job(_JOB)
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
            await workers.run_job(_JOB)
        assert await workers.run_job(_JOB) == {"echo": _JOB}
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
            await workers.run_job(_JOB)
        worker, child = await _recorded_pids(record)
        assert await _wait_until(lambda: _gone(worker) and _gone(child))
        await workers.shutdown()

    asyncio.run(scenario())


def test_a_cancelled_job_leaves_nothing_running(stand_in) -> None:
    """Stop in the chat, or a dropped connection, cancels the call."""
    record = stand_in("hang", "ok")

    async def scenario() -> None:
        job = asyncio.create_task(workers.run_job(_JOB))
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
        workers.warm_standby()
        standby = await workers._standby
        standby.process.kill()
        await standby.process.wait()

        assert await workers.run_job(_JOB) == {"echo": _JOB}
        await workers.shutdown()

    asyncio.run(scenario())


def test_shutdown_kills_a_standby_that_is_still_starting(stand_in) -> None:
    record = stand_in("slow_start")

    async def scenario() -> None:
        workers.warm_standby()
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
