"""Runs one MLIP Playground calculation with janus-core, in a process that
loaded its model before the job arrived (#162).

The agent (`goldilocks_agent.tools.mlip_playground.workers`) keeps one of
these warm as a standby and hands each job to it, so a calculation doesn't
wait for torch, janus-core and the MACE model to load. One job per process:
the process exits afterwards, returning its memory and GPU memory, and a
timeout or cancellation kills only that job's process.

Protocol, one JSON object per line:

1. At start this loads `--model` (MACE-MP) on `--device`, runs one single
   point on a 2-atom cell so the device and its kernels are initialised,
   then writes `{"status": "ready"}`, or `{"error": ...}` and exits.
2. It reads one job from stdin: `{"calculation", "params",
   "gpu_memory_gib"}`, plus `"structure"` (or NEB's `"init_structure"` and
   `"final_structure"`), each `{"name", "content"}` of a structure file.
   On the GPU, a `gpu_memory_gib` caps what the job may hold, model and
   cache included (#20): past it, the job fails alone. EOF instead of a job
   means the agent went away: it exits.
3. It writes `{"result": ...}`, whose keys are the fields of the agent's
   result model for that calculation (`mlip_playground/models.py`), or
   `{"error": ...}`, and exits.

Library output (janus-core, MACE, torch) goes to stderr: the protocol keeps
its own copy of stdout. On Linux the worker makes itself the kernel's first
choice to kill if memory runs out (`oom_score_adj` 1000), ahead of
goldilocks-core and the agent server.

The calculations are janus-core's own classes with the loaded calculator
attached to the structure and no `arch`, which makes janus-core use that
calculator (`janus_core.helpers.struct_io.input_structs`). Their other
arguments are the same as the `janus` CLI's defaults (checked against
janus-core 0.9.9), so results match what the CLI gave for the same inputs.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

import numpy as np


def _plain(value: Any) -> Any:
    """JSON fallback for numpy arrays and scalars."""
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    raise TypeError(f"{type(value).__name__} is not JSON serialisable")


def _reply(protocol: io.TextIOBase, message: dict) -> None:
    protocol.write(json.dumps(message, default=_plain) + "\n")
    protocol.flush()


def _load_calculator(device: str, model: str):
    """Loads MACE-MP and runs one single point on a 2-atom cell with it."""
    import torch
    from ase.build import bulk
    from janus_core.helpers.mlip_calculators import choose_calculator

    if device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError(
            "device cuda requested, but torch sees no usable GPU (no GPU "
            "visible to this process, or a CPU-only torch build)"
        )
    calc = choose_calculator(arch="mace_mp", device=device, model=model)
    warm = bulk("NaCl", "rocksalt", a=5.64)
    warm.calc = calc
    warm.get_stress()
    if device == "cuda":
        # A waiting worker holds only its CUDA context and the model.
        torch.cuda.empty_cache()
    return calc


def _cap_gpu_memory(gib: float) -> None:
    """Caps the GPU memory torch's allocator may hold from now on, what it
    already holds included, at `gib`."""
    import torch

    total = torch.cuda.get_device_properties(0).total_memory
    torch.cuda.set_per_process_memory_fraction(min(1.0, gib * 2**30 / total))


def _out_of_gpu_memory(exc: Exception) -> bool:
    """Whether `exc` is the allocator refusing memory. MACE's model is
    TorchScript, which reraises torch's `OutOfMemoryError` as a plain
    `RuntimeError` with the original message (seen on the A100,
    2026-12-01), so the message decides."""
    return type(exc).__name__ == "OutOfMemoryError" or (
        "CUDA out of memory" in str(exc)
    )


def _make_first_to_kill() -> None:
    """Raises this process's `oom_score_adj` to the maximum, which needs no
    privilege. Linux only; elsewhere there's no such file."""
    with contextlib.suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text("1000")


def _read_structure(structure: dict, directory: Path, calc):
    """Writes a `{"name", "content"}` structure file into `directory` and
    reads it with ASE, which picks the reader from the name. The agent
    already reduced the name to a plain file name; `Path.name` keeps it
    inside `directory` regardless."""
    from ase.io import read

    name = Path(structure["name"]).name
    if name in ("", ".", ".."):
        raise ValueError(f"invalid structure file name: {structure['name']!r}")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(structure["content"])
    atoms = read(path)
    atoms.calc = calc
    return atoms


def _text(path: Path | str) -> str | None:
    path = Path(path)
    return path.read_text() if path.exists() else None


def _cif(atoms) -> str:
    """The structure as CIF, without the calculator's extra info and arrays
    (ASE's CIF writer chokes on or bloats with them)."""
    from ase import Atoms
    from ase.io import write

    clean = Atoms(
        symbols=atoms.get_chemical_symbols(),
        positions=atoms.get_positions(),
        cell=atoms.get_cell(),
        pbc=atoms.get_pbc(),
    )
    buffer = io.BytesIO()
    write(buffer, clean, format="cif")
    return buffer.getvalue().decode("utf-8")


def _singlepoint(job: dict, run_dir: Path, calc) -> dict:
    from janus_core.calculations.single_point import SinglePoint

    atoms = _read_structure(job["structure"], run_dir / "input", calc)
    SinglePoint(struct=atoms, track_carbon=False, file_prefix=run_dir / "result").run()
    return {
        "energy": atoms.get_potential_energy(),
        "forces": atoms.get_forces(),
        "stress": atoms.get_stress(voigt=False),
    }


# relax_mode -> GeomOpt arguments, as the CLI sets them: "ionic" relaxes
# positions only (no filter), "cell" adds a hydrostatic cell relaxation
# (--opt-cell-lengths), "full" the whole cell (--opt-cell-fully).
_RELAX_MODES = {
    "ionic": {"filter_class": None},
    "cell": {"filter_kwargs": {"hydrostatic_strain": True}},
    "full": {},
}


def _geomopt(job: dict, run_dir: Path, calc) -> dict:
    from janus_core.calculations.geom_opt import GeomOpt

    params = job["params"]
    relax_mode = params["relax_mode"]
    if relax_mode not in _RELAX_MODES:
        raise ValueError(
            f"relax_mode must be one of {', '.join(_RELAX_MODES)}, not {relax_mode!r}"
        )
    atoms = _read_structure(job["structure"], run_dir / "input", calc)
    optimizer = GeomOpt(
        struct=atoms,
        fmax=params["fmax"],
        steps=params["steps"],
        track_carbon=False,
        file_prefix=run_dir / "result",
        **_RELAX_MODES[relax_mode],
    )
    optimizer.run()
    final = optimizer.struct
    forces = final.get_forces()
    return {
        "final_energy": final.get_potential_energy(),
        "max_force": float(np.max(np.linalg.norm(forces, axis=1))),
        "optimised_structure": _cif(final),
    }


def _eos(job: dict, run_dir: Path, calc) -> dict:
    from janus_core.calculations.eos import EoS

    params = job["params"]
    atoms = _read_structure(job["structure"], run_dir / "input", calc)
    eos = EoS(
        struct=atoms,
        min_volume=params["min_volume"],
        max_volume=params["max_volume"],
        n_volumes=params["n_volumes"],
        plot_to_file=True,
        track_carbon=False,
        file_prefix=run_dir / "result",
    )
    results = eos.run()
    return {
        "bulk_modulus": results["bulk_modulus"],
        "v_0": results["v_0"],
        "e_0": results["e_0"],
        "volumes": list(eos.volumes),
        "energies": list(eos.energies),
        "eos_svg": _text(eos.plot_kwargs["filename"]),
    }


def _neb(job: dict, run_dir: Path, calc) -> dict:
    from janus_core.calculations.neb import NEB

    params = job["params"]
    neb = NEB(
        init_struct=_read_structure(job["init_structure"], run_dir / "init", calc),
        final_struct=_read_structure(job["final_structure"], run_dir / "final", calc),
        n_images=params["n_images"],
        fmax=params["fmax"],
        minimize=True,
        write_band=True,
        plot_band=True,
        track_carbon=False,
        file_prefix=run_dir / "result",
    )
    results = neb.run()
    return {
        "barrier": results["barrier"],
        "delta_e": results["delta_E"],
        "max_force": results["max_force"],
        "neb_svg": _text(neb.plot_file),
        "neb_traj": _text(neb.write_kwargs["filename"]),
    }


def _phonons(job: dict, run_dir: Path, calc) -> dict:
    """Thermal properties in phonopy's own units (kJ/mol, J/K/mol), and the
    band structure along janus-core's seekpath path as phonopy band YAML
    with eigenvectors (`write_full`), for the phonon visualizer."""
    from janus_core.calculations.phonons import Phonons

    params = job["params"]
    phonons = Phonons(
        struct=_read_structure(job["structure"], run_dir / "input", calc),
        supercell=params["supercell"],
        displacement=params["displacement"],
        calcs=("bands", "thermal"),
        hdf5=False,
        write_full=True,
        plot_to_file=True,
        track_carbon=False,
        enable_progress_bar=False,
        file_prefix=run_dir / "result",
    )
    phonons.run()
    thermal = phonons.results["thermal_properties"]
    return {
        "temperatures": thermal["temperatures"],
        "heat_capacity": thermal["heat_capacity"],
        "entropy": thermal["entropy"],
        "free_energy": thermal["free_energy"],
        "band_svg": _text(phonons.bands_plot_file),
        "band_yaml": _text(phonons.bands_file),
    }


_CALCULATIONS = {
    "singlepoint": _singlepoint,
    "geomopt": _geomopt,
    "eos": _eos,
    "neb": _neb,
    "phonons": _phonons,
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--device", choices=("cpu", "cuda"), required=True)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()

    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "w")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    _make_first_to_kill()

    try:
        calc = _load_calculator(args.device, args.model)
    # Whatever stops the start is the agent's to report: say why, then exit.
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        _reply(protocol, {"error": f"{type(exc).__name__}: {exc}"})
        return 1
    _reply(protocol, {"status": "ready"})

    line = sys.stdin.readline()
    if not line:
        return 0
    gib = None
    try:
        job = json.loads(line)
        calculation = _CALCULATIONS[job["calculation"]]
        gib = job.get("gpu_memory_gib")
        if gib and args.device == "cuda":
            _cap_gpu_memory(gib)
        with tempfile.TemporaryDirectory() as tmp:
            result = calculation(job, Path(tmp), calc)
            _reply(protocol, {"result": result})
    # Any failure of the job is its result: the agent shows it to the user.
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        if gib and args.device == "cuda" and _out_of_gpu_memory(exc):
            message = (
                f"The calculation needed more GPU memory than its {gib:.1f} GiB "
                "share. Try a smaller structure or supercell."
            )
        else:
            message = f"{type(exc).__name__}: {exc}"
        _reply(protocol, {"error": message})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
