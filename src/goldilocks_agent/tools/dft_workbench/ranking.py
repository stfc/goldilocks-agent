"""The chat's mMACE ranking of magnetic orderings (#201): goldilocks-core's
ranking job, run to the end on the server once the user approves it.

The job is core's (`POST /magnetic-orderings/rank`, then its status), the
same one DFT Workbench's Run mMACE button queues, so a ranking costs the
GPU the same from either. A ranking the chat ran doesn't show in the
panel's Magnetic Orderings card before goldilocks-core#298.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable

from goldilocks_agent.core_api import CoreApi

# As DFT Workbench polls. Core drops a job nobody polls for 120 s.
POLL_SECONDS = 2.0
# Past this the job is cancelled (design doc 12.5, #142 phase 3).
TIME_LIMIT_SECONDS = 15 * 60


def status_label(status: dict) -> str:
    """The chat's status line for a ranking job's status, worded as DFT
    Workbench's Magnetic Orderings card words it."""
    if status.get("state") == "queued":
        ahead = status.get("position") or 0
        if ahead == 0:
            return "mMACE ranking: queued, yours runs next"
        return f"mMACE ranking: queued, {ahead} ranking{'s' if ahead > 1 else ''} ahead"
    progress = status.get("progress")
    if not progress:
        return "mMACE ranking: listing the candidates..."
    if progress["done"] < progress["total"]:
        return (
            f"mMACE ranking: candidate {progress['done'] + 1} of {progress['total']}..."
        )
    return "mMACE ranking: comparing the energies..."


async def rank(core: CoreApi, request: dict, on_status: Callable[[dict], None]) -> dict:
    """Runs core's ranking job for the structure in `request` to the end and
    returns its report. Every status it polls goes to `on_status`, changed
    or not: on the website, the status lines are what keep the chat's
    stream open past nginx's 60 s read timeout while a job waits in the
    queue. Cancels the job when this call is cancelled (the user's Stop) or
    runs past `TIME_LIMIT_SECONDS`. Raises `ValueError` for a job core
    failed or one that ran out of time."""
    status = await core.submit_ranking(request)
    job_id = status["job_id"]
    loop = asyncio.get_running_loop()
    deadline = loop.time() + TIME_LIMIT_SECONDS
    try:
        while status["state"] in ("queued", "running"):
            on_status(status)
            if loop.time() >= deadline:
                await core.cancel_ranking(job_id)
                raise ValueError(
                    "The mMACE ranking took longer than "
                    f"{TIME_LIMIT_SECONDS / 60:g} minutes, so it was cancelled."
                )
            await asyncio.sleep(POLL_SECONDS)
            status = await core.ranking_status(job_id)
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await core.cancel_ranking(job_id)
        raise
    if status["state"] != "done":
        error = status.get("error")
        reason = error.get("message") if isinstance(error, dict) else error
        raise ValueError(f"The mMACE ranking failed: {reason or status['state']}")
    return status["report"]


def ranking_for_model(applied: str | None, report: dict) -> dict:
    """A ranking for the model and the chat's card: the ordering the
    calculation applies now, then each candidate, lowest energy first, with
    its atom count, its energy per atom (eV), how far above the lowest it is
    (meV/atom), core's status for it, and whether core recommends it. The
    values are core's; the candidates' override values stay with core and
    the panel."""
    energies = [
        candidate["energy_per_atom_ev"]
        for candidate in report.get("candidates", [])
        if candidate.get("energy_per_atom_ev") is not None
    ]
    lowest = min(energies, default=None)

    def row(candidate: dict) -> dict:
        energy = candidate.get("energy_per_atom_ev")
        return {
            "label": candidate.get("label"),
            "natoms": candidate.get("natoms"),
            "energy_per_atom_ev": energy,
            "relative_mev_per_atom": (
                None
                if energy is None or lowest is None
                else round((energy - lowest) * 1000, 1)
            ),
            "status": candidate.get("status"),
            "is_recommended": candidate.get("is_recommended") is True,
        }

    rows = sorted(
        (row(candidate) for candidate in report.get("candidates", [])),
        key=lambda r: (r["energy_per_atom_ev"] is None, r["energy_per_atom_ev"] or 0),
    )
    warnings = [w.get("message") for w in report.get("warnings", [])]
    return {
        "applied": applied,
        "candidates": rows,
        **({"warnings": warnings} if warnings else {}),
    }
