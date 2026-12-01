"""Smoke test for MLIP Playground on the website, and a replay of the
2026-10-09 incident (README.md "The GPU", RECORDS.md "The 2026-10-09
incident").

1. A single-point energy of rock-salt NaCl must come back (HTTP 200).
2. `--burst N` (default 25) posts N single points of 500-atom fcc Cu at once,
   the incident's 25 MLIP requests at the size limit. Every answer must be
   200 (it ran) or 429 (no room within the minute's wait), never a 5xx or a
   dropped connection, and NaCl must still run afterwards.

Run it on the VM against the agent directly, so nginx's rate limit doesn't
turn the burst into 429s before the server sees it:

    python3 mlip_smoke.py http://127.0.0.1:8080 [--burst 25]

Watch `nvidia-smi` and `docker stats` in another terminal while it runs: GPU
memory stays under 80 GB and the agent container under its 32 GB limit.
Standard library only.
"""

import argparse
import json
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

NACL = """data_NaCl
_cell_length_a 5.64
_cell_length_b 5.64
_cell_length_c 5.64
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_symmetry_space_group_name_H-M 'P 1'
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
Na1 Na 0 0 0
Na2 Na 0.5 0.5 0
Na3 Na 0.5 0 0.5
Na4 Na 0 0.5 0.5
Cl1 Cl 0.5 0 0
Cl2 Cl 0 0.5 0
Cl3 Cl 0 0 0.5
Cl4 Cl 0.5 0.5 0.5
"""


def cu_supercell(n: int = 5, a: float = 3.61) -> str:
    """fcc Cu, the conventional cell repeated n times along each axis:
    4 n^3 atoms (500 for n = 5)."""
    basis = [(0, 0, 0), (0.5, 0.5, 0), (0.5, 0, 0.5), (0, 0.5, 0.5)]
    rows = [
        f"Cu{len(basis) * ((i * n + j) * n + k) + b + 1} Cu "
        f"{(i + x) / n:.6f} {(j + y) / n:.6f} {(k + z) / n:.6f}"
        for i in range(n)
        for j in range(n)
        for k in range(n)
        for b, (x, y, z) in enumerate(basis)
    ]
    length = a * n
    return "\n".join(
        [
            "data_Cu",
            f"_cell_length_a {length}",
            f"_cell_length_b {length}",
            f"_cell_length_c {length}",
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
            *rows,
            "",
        ]
    )


def singlepoint(base: str, name: str, content: str) -> tuple[int, float, str]:
    """POST one single point; returns the status, seconds and a short detail."""
    body = json.dumps({"structure_content": content, "structure_name": name})
    request = urllib.request.Request(
        f"{base}/api/mlip/singlepoint",
        data=body.encode(),
        headers={"Content-Type": "application/json"},
    )
    start = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=900) as response:
            result = json.load(response)
            return response.status, time.monotonic() - start, result["summary"]
    except urllib.error.HTTPError as error:
        detail = json.loads(error.read() or b"{}").get("detail", "")
        return error.code, time.monotonic() - start, str(detail)[:120]
    except OSError as error:
        return 0, time.monotonic() - start, f"connection failed: {error}"


def check_nacl(base: str) -> None:
    status, seconds, detail = singlepoint(base, "NaCl.cif", NACL)
    print(f"NaCl: {status} in {seconds:.1f} s: {detail}")
    assert status == 200, detail


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("base", help="the agent, e.g. http://127.0.0.1:8080")
    parser.add_argument("--burst", type=int, default=25)
    args = parser.parse_args()
    base = args.base.rstrip("/")

    check_nacl(base)
    if args.burst:
        cu = cu_supercell()
        print(f"burst: {args.burst} single points of 500-atom Cu at once")
        with ThreadPoolExecutor(max_workers=args.burst) as pool:
            answers = list(
                pool.map(
                    lambda _: singlepoint(base, "Cu500.cif", cu), range(args.burst)
                )
            )
        statuses = Counter(status for status, _, _ in answers)
        slowest = max(seconds for _, seconds, _ in answers)
        print(f"statuses: {dict(statuses)}, slowest {slowest:.1f} s")
        for status, _, detail in answers:
            if status not in (200, 429):
                print(f"  {status}: {detail}")
        assert set(statuses) <= {200, 429}, statuses
        check_nacl(base)
    print("MLIP SMOKE OK")


if __name__ == "__main__":
    main()
