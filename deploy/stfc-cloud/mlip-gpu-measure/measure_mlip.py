"""Runs MLIP Playground's real worker (`mlip-cli/worker.py`) on the GPU over
a set of structures and calculations, for #20's GPU budget. Each case gets a
fresh worker: it waits warm for 3 s (the standby's footprint), then runs one
job without a cap (the job's peak). The host's `gpu_sampler.sh` records the
GPU memory; this prints one JSON line per case with its time windows, atoms,
atom pairs within MACE's 6 Å cutoff, and the worker's peak host RSS. The
last case checks that a job past its cap fails alone while another runs.

Run by `run.sh` with mlip-cli's Python: `python measure_mlip.py worker.py`.
`MEASURE_DEVICE` (default `cuda`) and `MEASURE_OUT` (default `/measure/out`)
let it try out on a laptop's CPU, where the cap case can't fail.
"""

import io
import json
import os
import subprocess
import sys
import time

from ase.build import bulk
from ase.io import write
from ase.neighborlist import neighbor_list

WORKER = sys.argv[1]
DEVICE = os.environ.get("MEASURE_DEVICE", "cuda")
OUT = os.environ.get("MEASURE_OUT", "/measure/out")


def extxyz(atoms) -> dict:
    buffer = io.StringIO()
    write(buffer, atoms, format="extxyz")
    return {"name": "x.extxyz", "content": buffer.getvalue()}


def start_worker() -> subprocess.Popen:
    worker = subprocess.Popen(
        [sys.executable, WORKER, "--device", DEVICE, "--model", "small"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=open(f"{OUT}/worker-stderr.log", "a"),  # noqa: SIM115
        text=True,
    )
    ready = json.loads(worker.stdout.readline() or "{}")
    if ready.get("status") != "ready":
        raise SystemExit(f"worker failed to start: {ready}")
    return worker


def rss_hwm_mib(pid: int) -> float | None:
    try:
        with open(f"/proc/{pid}/status") as status:
            for line in status:
                if line.startswith("VmHWM:"):
                    return round(int(line.split()[1]) / 1024)
    except OSError:
        return None
    return None


def send(worker: subprocess.Popen, job: dict) -> dict:
    worker.stdin.write(json.dumps(job) + "\n")
    worker.stdin.flush()
    return json.loads(worker.stdout.readline() or "{}")


def case(name: str, calculation: str, sized, params: dict, **structures) -> None:
    record = {
        "case": name,
        "calculation": calculation,
        "atoms": len(sized),
        "pairs": len(neighbor_list("i", sized, 6.0)),
        "t_started": time.time(),
    }
    worker = start_worker()
    record["t_ready"] = time.time()
    time.sleep(3)
    record["t_job_start"] = time.time()
    reply = send(
        worker,
        {"calculation": calculation, "params": params, "gpu_memory_gib": None}
        | {key: extxyz(atoms) for key, atoms in structures.items()},
    )
    record["t_job_end"] = time.time()
    record["rss_hwm_mib"] = rss_hwm_mib(worker.pid)
    record["ok"] = "result" in reply
    record["error"] = reply.get("error")
    worker.kill()
    worker.wait()
    print(json.dumps(record), flush=True)
    time.sleep(1.5)


def nacl(n: int):
    return bulk("NaCl", "rocksalt", a=5.64, cubic=True).repeat((n, n, n))


def cu(n: int):
    return bulk("Cu", "fcc", a=3.61, cubic=True).repeat((n, n, n))


def vacancy_hop(n: int):
    """An fcc Cu cell with one vacancy, before and after a neighbour hops."""
    init = cu(n)
    del init[0]
    final = init.copy()
    final.positions[0] = cu(n).positions[0]
    return init, final


for n in (1, 2, 3, 4):
    atoms = nacl(n)
    case(f"singlepoint NaCl {len(atoms)}", "singlepoint", atoms, {}, structure=atoms)
for n in (2, 3, 4, 5):
    case(f"singlepoint Cu {len(cu(n))}", "singlepoint", cu(n), {}, structure=cu(n))
geomopt = {"fmax": 1e-6, "steps": 5, "relax_mode": "full"}
case("geomopt full Cu 500", "geomopt", cu(5), geomopt, structure=cu(5))
case("geomopt full NaCl 512", "geomopt", nacl(4), geomopt, structure=nacl(4))
eos = {"min_volume": 0.95, "max_volume": 1.05, "n_volumes": 5}
case("eos Cu 256", "eos", cu(4), eos, structure=cu(4))
phonons = {"supercell": 5, "displacement": 0.01}
case("phonons Cu 4 x 5^3", "phonons", cu(5), phonons, structure=cu(1))
phonons = {"supercell": 4, "displacement": 0.01}
case("phonons NaCl 8 x 4^3", "phonons", nacl(4), phonons, structure=nacl(1))
init, final = vacancy_hop(3)
neb = {"n_images": 5, "fmax": 0.5}
case(
    "neb Cu 107, 5 images",
    "neb",
    init,
    neb,
    init_structure=init,
    final_structure=final,
)

# The cap: a 500-atom job held to 1.5 GiB must fail with its share named,
# while a job in another worker runs to the end.
capped, free = start_worker(), start_worker()
record = {"case": "cap", "t_started": time.time()}
capped.stdin.write(
    json.dumps(
        {
            "calculation": "singlepoint",
            "params": {},
            "gpu_memory_gib": 1.5,
            "structure": extxyz(cu(5)),
        }
    )
    + "\n"
)
capped.stdin.flush()
free_reply = send(
    free,
    {
        "calculation": "singlepoint",
        "params": {},
        "gpu_memory_gib": None,
        "structure": extxyz(nacl(3)),
    },
)
capped_reply = json.loads(capped.stdout.readline() or "{}")
record |= {
    "t_end": time.time(),
    "capped_error": capped_reply.get("error"),
    "free_ok": "result" in free_reply,
}
for worker in (capped, free):
    worker.kill()
    worker.wait()
print(json.dumps(record), flush=True)
