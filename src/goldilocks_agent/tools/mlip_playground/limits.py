"""What an MLIP Playground job may ask for, and how much GPU memory it
reserves (#20). Both entry points, the panel's `/api/mlip/*` routes and the
chat's `run_mlip_*` tools, go through `size_job()` before anything starts.

**Size gate.** At most `MAX_EVALUATED_ATOMS` atoms in the cell MACE
evaluates -- phonons: the supercell; NEB: the larger endpoint -- at most
`MAX_NEB_IMAGES` images, and positive counts. One oversized request was
enough on its own on 2026-10-09: a single janus held ~84 GiB.

**GPU memory.** MACE's memory grows with the atoms and with the atom pairs
within its cutoff, not with the atom count alone: at ~500 atoms fcc Cu has
39,000 such pairs and rock-salt NaCl 16,384. A job reserves
`base + per atom * atoms + per pair * pairs`, with a margin; its worker caps
itself there (`mlip-cli/worker.py`), and `workers.py` starts it once the
reservation fits in the pool. Per evaluation the cost doesn't depend on the
calculation: every MACE call computes energy, forces and stress, and
geomopt, EoS, NEB and phonons only call it more times, one cell at a time.
"""

from __future__ import annotations

import math
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ase.io import read
from ase.neighborlist import neighbor_list

MAX_EVALUATED_ATOMS = 500  # Junwen, 2026-12-01
MAX_NEB_IMAGES = 15
# MACE-MP small's cutoff (`r_max`), Å.
MACE_CUTOFF = 6.0

# GiB, measured on the A100 on 2026-12-01 (deploy/stfc-cloud/mlip-gpu-measure/,
# MACE-MP small, float64, torch 2.14 CUDA 13): a worker's peak GPU memory, as
# nvidia-smi reports it, was 595 MiB + 0.951 MiB per atom + 0.0477 MiB per
# pair within 1.5% for rock salt and fcc Cu of 8-512 atoms. Geomopt, EoS,
# phonons and NEB peaked exactly as a single point of the cell they
# evaluate. 500-atom fcc Cu peaked at 2,940 MiB. BASE is the worker's CUDA
# context and model, the same as a standby's footprint (592 MiB).
_BASE_GIB = 0.581
_PER_ATOM_GIB = 0.000929
_PER_PAIR_GIB = 0.0000466
# The largest measured/predicted ratio was 1.015; the margin also covers
# structures unlike those measured.
_MARGIN = 1.2
# A standby worker's GPU memory while it waits: CUDA context and model, its
# warm-up's cache emptied. Measured 592 MiB on the A100, 2026-12-01.
STANDBY_GIB = 0.6


class MlipRequestRejected(RuntimeError):
    """A request that can't run as asked: too large, a non-positive count,
    an unreadable structure. The panel gets 422."""


class MlipBusy(RuntimeError):
    """No room for the job within the wait. The panel gets 429."""


@dataclass(frozen=True)
class JobSize:
    """The largest cell a job evaluates: its atoms, and its atom pairs within
    MACE's cutoff."""

    atoms: int
    pairs: int

    def gpu_gib(self) -> float:
        """The GPU memory this job reserves, model and CUDA context included."""
        raw = _BASE_GIB + _PER_ATOM_GIB * self.atoms + _PER_PAIR_GIB * self.pairs
        return round(raw * _MARGIN, 2)


def _measure(structure: dict) -> JobSize:
    """Reads a `{"name", "content"}` structure file with ASE, as the worker
    will, and counts its atoms and its pairs within the cutoff."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / structure["name"]
        path.write_text(structure["content"])
        try:
            atoms = read(path)
        # ASE's readers raise many kinds of error for a malformed file; any
        # of them means the user's structure, not the server, is at fault.
        except Exception as exc:  # noqa: BLE001
            raise MlipRequestRejected(
                f"Couldn't read the structure {structure['name']!r}: {exc}"
            ) from None
    return JobSize(len(atoms), len(neighbor_list("i", atoms, MACE_CUTOFF)))


def _require_positive(params: dict, *names: str) -> None:
    for name in names:
        value = params[name]
        if not (isinstance(value, int | float) and math.isfinite(value) and value > 0):
            raise MlipRequestRejected(f"{name} must be positive, not {value!r}.")


def size_job(job: dict) -> JobSize:
    """Checks a worker job (see `mlip-cli/worker.py`) against the size gate
    and returns the size of the largest cell it evaluates. Raises
    `MlipRequestRejected`, naming the limit, before anything starts."""
    params = job["params"]
    calculation = job["calculation"]
    if calculation == "neb":
        _require_positive(params, "n_images", "fmax")
        if params["n_images"] > MAX_NEB_IMAGES:
            raise MlipRequestRejected(
                f"NEB with {params['n_images']} images: the limit is {MAX_NEB_IMAGES}."
            )
        init = _measure(job["init_structure"])
        final = _measure(job["final_structure"])
        size = JobSize(max(init.atoms, final.atoms), max(init.pairs, final.pairs))
    else:
        size = _measure(job["structure"])
        if calculation == "geomopt":
            _require_positive(params, "fmax", "steps")
        elif calculation == "eos":
            _require_positive(params, "min_volume", "max_volume", "n_volumes")
        elif calculation == "phonons":
            _require_positive(params, "supercell", "displacement")
            cells = params["supercell"] ** 3
            size = JobSize(size.atoms * cells, size.pairs * cells)
    if size.atoms > MAX_EVALUATED_ATOMS:
        what = "after the supercell" if calculation == "phonons" else "in the cell"
        raise MlipRequestRejected(
            f"{size.atoms} atoms {what}: MLIP Playground's limit is "
            f"{MAX_EVALUATED_ATOMS}."
        )
    return size
