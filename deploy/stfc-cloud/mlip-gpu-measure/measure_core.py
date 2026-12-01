"""goldilocks-core's mMACE GPU peak at its 200-atom limit, for #20's budget:
one /explain (is_magnetic's embedding) and one ordering ranking of a
200-atom bcc Fe cell, against a throwaway core. The host's
`gpu_sampler.sh` records the GPU memory; this prints one JSON line per phase
with its time window. Standard library only.

Usage: python3 measure_core.py http://127.0.0.1:18000
"""

import json
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
# bcc Fe, 5 x 5 x 4 conventional cells of 2 atoms: 200 atoms.
NX, NY, NZ, A = 5, 5, 4, 2.8665
POSITIONS = [
    ((i + d) / NX, (j + d) / NY, (k + d) / NZ)
    for i in range(NX)
    for j in range(NY)
    for k in range(NZ)
    for d in (0, 0.5)
]
SITES = [
    f"Fe{n + 1} Fe {x:.6f} {y:.6f} {z:.6f}" for n, (x, y, z) in enumerate(POSITIONS)
]
FE_200 = "\n".join(
    [
        "data_Fe200",
        f"_cell_length_a {NX * A}",
        f"_cell_length_b {NY * A}",
        f"_cell_length_c {NZ * A}",
        "_cell_angle_alpha 90",
        "_cell_angle_beta 90",
        "_cell_angle_gamma 90",
        "_symmetry_space_group_name_H-M 'P 1'",
        "loop_",
        "_atom_site_label",
        "_atom_site_type_symbol",
        "_atom_site_fract_x",
        "_atom_site_fract_y",
        "_atom_site_fract_z",
        *SITES,
        "",
    ]
)
STRUCTURE = {"structure_content": FE_200, "structure_name": "Fe200.cif"}


def call(method: str, path: str, body: dict | None = None):
    request = urllib.request.Request(
        BASE + path,
        data=None if body is None else json.dumps(body).encode(),
        method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=900) as response:
            text = response.read().decode()
            return response.status, json.loads(text) if text else None
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()[:500]


def phase(name: str, run) -> None:
    record = {"phase": name, "t_start": time.time()}
    record |= run()
    record["t_end"] = time.time()
    print(json.dumps(record), flush=True)
    time.sleep(2)


def explain() -> dict:
    _, caps = call("GET", "/capabilities")
    body = {
        **STRUCTURE,
        "code": caps["codes"][0]["id"],
        "task": "scf_single_point",
        "hpc": None,
        "overrides": {},
        "fetch_missing": False,
    }
    status, result = call("POST", "/explain", body)
    if status != 200:
        return {"status": status, "error": result}
    record = result["records"].get("is_magnetic", {})
    return {
        "status": status,
        "is_magnetic": record.get("value"),
        "source": record.get("source"),
    }


def rank() -> dict:
    status, job = call("POST", "/magnetic-orderings/rank", STRUCTURE)
    if status != 202:
        return {"status": status, "error": job}
    deadline = time.time() + 20 * 60
    while time.time() < deadline:
        status, job = call("GET", f"/magnetic-orderings/rank/{job['job_id']}")
        if job["state"] in ("done", "failed"):
            report = job.get("report") or {}
            return {
                "state": job["state"],
                "candidates": len(report.get("candidates", [])),
                "error": job.get("error"),
            }
        time.sleep(3)
    return {"state": "timed out after 20 minutes"}


phase("core explain Fe 200", explain)
phase("core rank Fe 200", rank)
