"""Puts `gpu_sampler.sh`'s samples together with `measure_mlip.py`'s and
`measure_core.py`'s phases and prints #20's numbers as JSON: each case's GPU
peak, a fit of a job's GPU memory to its atoms and atom pairs, a standby's
footprint, goldilocks-core's peak, Ollama's share, and the pool and job
ceiling they leave. A process's memory counts for a phase if the process
wasn't there before the measurement began (so not Ollama's, nor the live
goldilocks-core's). Standard library only.

Usage: python3 summarize.py out   (out/ holds samples.csv, mlip.jsonl, core.jsonl)
"""

import json
import math
import sys
from collections import defaultdict
from pathlib import Path

OUT = Path(sys.argv[1])
TOTAL_GIB = 80.0  # the A100's 81920 MiB
MARGIN_GIB = 2.0
CONTAINER_RAM_GIB = 32.0  # the agent service's mem_limit
AGENT_RAM_GIB = 1.1  # the agent server, measured 2026-11-09
STANDBYS = 2


def lines(name: str) -> list[dict]:
    path = OUT / name
    return [json.loads(line) for line in path.read_text().splitlines() if line]


samples = defaultdict(list)  # time -> [(pid, name, gpu MiB, rss KiB)]
for line in (OUT / "samples.csv").read_text().splitlines():
    t, pid, name, mem, rss = line.split(",")
    samples[float(t)].append((pid, name, float(mem or 0), float(rss or 0)))
times = sorted(samples)
mlip = [r for r in lines("mlip.jsonl") if r["case"] != "cap"]
cap = next((r for r in lines("mlip.jsonl") if r["case"] == "cap"), None)
core = lines("core.jsonl") if (OUT / "core.jsonl").exists() else []

start = min([r["t_started"] for r in mlip] + [r["t_start"] for r in core])
before = [t for t in times if t < start] or times[:1]
baseline = {pid for t in before for pid, *_ in samples[t]}
ollama_mib = max(
    (mem for t in before for pid, name, mem, _ in samples[t] if "llama" in name),
    default=0.0,
)


def peak(a: float, b: float) -> tuple[float, float]:
    """Highest GPU MiB and RSS MiB summed over new processes within [a, b]."""
    gpu = rss = 0.0
    for t in times:
        if a <= t <= b:
            new = [(mem, kib) for pid, _, mem, kib in samples[t] if pid not in baseline]
            gpu = max(gpu, sum(mem for mem, _ in new))
            rss = max(rss, sum(kib for _, kib in new) / 1024)
    return gpu, rss


cases = []
for r in mlip:
    standby, standby_rss = peak(r["t_ready"] + 0.5, r["t_job_start"])
    job, job_rss = peak(r["t_job_start"], r["t_job_end"] + 0.3)
    cases.append(
        r
        | {
            "standby_mib": standby,
            "job_mib": job,
            "job_rss_mib": job_rss,
            "standby_rss_mib": standby_rss,
        }
    )


def solve(rows: list[list[float]], ys: list[float]) -> list[float]:
    """Least squares by the normal equations and Gaussian elimination."""
    n = len(rows[0])
    a = [[sum(r[i] * r[j] for r in rows) for j in range(n)] for i in range(n)]
    b = [sum(r[i] * y for r, y in zip(rows, ys, strict=True)) for i in range(n)]
    for i in range(n):
        p = max(range(i, n), key=lambda k: abs(a[k][i]))
        a[i], a[p], b[i], b[p] = a[p], a[i], b[p], b[i]
        for k in range(i + 1, n):
            f = a[k][i] / a[i][i]
            a[k] = [x - f * y for x, y in zip(a[k], a[i], strict=True)]
            b[k] -= f * b[i]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (b[i] - sum(a[i][j] * x[j] for j in range(i + 1, n))) / a[i][i]
    return x


fit_rows = [c for c in cases if c["calculation"] == "singlepoint" and c["job_mib"] > 0]
base, per_atom, per_pair = solve(
    [[1.0, c["atoms"], c["pairs"]] for c in fit_rows], [c["job_mib"] for c in fit_rows]
)
standby_mib = max(c["standby_mib"] for c in cases)
base = max(base, standby_mib)
for c in cases:
    c["predicted_mib"] = round(base + per_atom * c["atoms"] + per_pair * c["pairs"])
margin = max(c["job_mib"] / c["predicted_mib"] for c in cases if c["job_mib"] > 0)
margin = math.ceil(max(margin, 1.0) * 1.1 * 100) / 100

core_peaks = {r["phase"]: peak(r["t_start"], r["t_end"]) for r in core}
core_gpu_gib = max((g for g, _ in core_peaks.values()), default=12 * 1024) / 1024
core_rss_gib = max((m for _, m in core_peaks.values()), default=0.0) / 1024
pool = TOTAL_GIB - ollama_mib / 1024 - core_gpu_gib - MARGIN_GIB
job_rss_gib = max(max(c["job_rss_mib"] for c in cases), 1.0) / 1024
standby_rss_gib = max(c["standby_rss_mib"] for c in cases) / 1024
ram_jobs = math.floor(
    (CONTAINER_RAM_GIB - AGENT_RAM_GIB - core_rss_gib - STANDBYS * standby_rss_gib)
    / job_rss_gib
)

print(
    json.dumps(
        {
            "cases": [
                {
                    k: c[k]
                    for k in (
                        "case",
                        "atoms",
                        "pairs",
                        "ok",
                        "standby_mib",
                        "job_mib",
                        "predicted_mib",
                        "job_rss_mib",
                        "rss_hwm_mib",
                    )
                }
                for c in cases
            ],
            "cap": cap,
            "fit_mib": {
                "base": round(base),
                "per_atom": round(per_atom, 4),
                "per_pair": round(per_pair, 5),
                "margin": margin,
            },
            "limits_py": {
                "_BASE_GIB": round(base / 1024, 3),
                "_PER_ATOM_GIB": round(per_atom / 1024, 6),
                "_PER_PAIR_GIB": round(per_pair / 1024, 7),
                "_MARGIN": margin,
                "STANDBY_GIB": math.ceil(standby_mib / 1024 * 10) / 10,
            },
            "ollama_gib": round(ollama_mib / 1024, 1),
            "core_phases": {
                k: {"gpu_mib": g, "rss_mib": round(m)}
                for k, (g, m) in core_peaks.items()
            },
            "core": core,
            "pool_gib": round(pool, 1),
            "max_jobs_by_ram": ram_jobs,
            "job_rss_gib": round(job_rss_gib, 2),
        },
        indent=1,
    )
)
