"""MLIP Playground's five calculations (single point, geometry optimisation,
equation of state, NEB, phonons), run with janus-core in a pre-warmed worker
process (`workers.py`, `mlip-cli/worker.py`; #162).

janus-core lives only in `./mlip-cli`'s isolated environment, never in this
process (design doc 15). Each `run_*` here builds a job from its arguments,
hands it to a worker, and turns the worker's result into its result model:
the worker answers in the models' own field names, computed through
janus-core's Python API, so nothing here parses janus's output files.

History: 2026-09-15 a vendored FastAPI wrapper (`janus-api`), the same day
replaced by one `janus` CLI process per call, which parsed janus's output
files and reloaded the MACE model every time. 2026-12-01 (Junwen) the
worker replaced the CLI.

The environment itself (janus-core, torch, the MACE model) is installed at
server startup by `environment.py`, never here: calculations refuse at once
while that install runs or after it failed (#22).
"""

from __future__ import annotations

import asyncio
import re

from goldilocks_agent.config import (
    mlip_cli_path,
    read_mlip_device,
    read_mlip_enabled,
    read_mlip_gpu_pool_gb,
    read_shared_deployment_enabled,
)
from goldilocks_agent.tools.mlip_playground import environment, limits, workers
from goldilocks_agent.tools.mlip_playground.models import (
    EosResult,
    GeomOptResult,
    NebResult,
    PhononsResult,
    SinglePointResult,
)


def _require_enabled() -> None:
    if not read_mlip_enabled():
        raise RuntimeError(
            "MLIP not enabled -- set GOLDILOCKS_AGENT_MLIP_ENABLED=1 to "
            "allow MLIP Playground to run local MACE calculations (the "
            "server then installs janus-core[mace] into ./mlip-cli at "
            "startup, which downloads several GB the first time)."
        )
    path = mlip_cli_path()
    if not path.is_dir():
        raise RuntimeError(f"mlip-cli directory missing: {path}")
    environment.check_ready()
    if not environment.janus_installed(path):
        raise RuntimeError(
            "janus-core isn't installed in ./mlip-cli: restart the server "
            "with MLIP Playground enabled, or run `uv run poe install-mlip`."
        )
    # Fail closed (#20): on the shared server only the GPU, with its budget,
    # bounds what a job may hold; on the CPU nothing would.
    if read_shared_deployment_enabled() and (
        read_mlip_device() != "cuda" or read_mlip_gpu_pool_gb() is None
    ):
        raise RuntimeError(
            "MLIP Playground needs GOLDILOCKS_AGENT_MLIP_DEVICE=cuda and "
            "GOLDILOCKS_AGENT_MLIP_GPU_POOL_GB on the shared deployment."
        )


def _require_mace_mp(arch: str) -> None:
    """The worker loads MACE-MP only: the one potential this Tool wires up
    (2026-09-15 scope decision, see `tool.py`)."""
    if arch != "mace_mp":
        raise RuntimeError(
            f"MLIP Playground runs MACE-MP (arch 'mace_mp') only, not {arch!r}."
        )


def _structure(name: str, content: str) -> dict:
    """A structure file for the worker, `{"name", "content"}`. `name` comes
    from the request or the LLM: characters outside `[A-Za-z0-9._-]` (path
    separators included) become `_` and leading dots are dropped, so the
    worker's file is always a direct child of its input directory. The name
    is kept rather than replaced because ASE, in the worker, picks the
    reader from it: by extension, or by the whole name for extension-less
    VASP files such as `POSCAR`."""
    file_name = re.sub(r"[^A-Za-z0-9._-]", "_", name).lstrip(".") or "structure"
    return {"name": file_name, "content": content}


async def _run(calculation: str, arch: str, params: dict, **structures) -> dict:
    """Checks the job against the size gate (raising
    `limits.MlipRequestRejected` before anything starts) and runs it with
    its GPU reservation (`limits.MlipBusy` if no room comes free)."""
    _require_enabled()
    _require_mace_mp(arch)
    job = {"calculation": calculation, "params": params, **structures}
    size = await asyncio.to_thread(limits.size_job, job)
    return await workers.run_job(job, size.gpu_gib())


async def run_singlepoint(
    structure_content: str, structure_name: str, arch: str = "mace_mp"
) -> SinglePointResult:
    result = await _run(
        "singlepoint",
        arch,
        {},
        structure=_structure(structure_name, structure_content),
    )
    return SinglePointResult(**result)


async def run_geometry_optimization(
    structure_content: str,
    structure_name: str,
    arch: str = "mace_mp",
    fmax: float = 0.1,
    steps: int = 1000,
    relax_mode: str = "ionic",
) -> GeomOptResult:
    """`relax_mode`: "ionic" relaxes positions only, "cell" adds a hydrostatic
    (volume-only) cell relaxation, "full" relaxes the whole cell."""
    result = await _run(
        "geomopt",
        arch,
        {"fmax": fmax, "steps": steps, "relax_mode": relax_mode},
        structure=_structure(structure_name, structure_content),
    )
    return GeomOptResult(**result)


async def run_equation_of_state(
    structure_content: str,
    structure_name: str,
    arch: str = "mace_mp",
    min_volume: float = 0.95,
    max_volume: float = 1.05,
    n_volumes: int = 7,
) -> EosResult:
    result = await _run(
        "eos",
        arch,
        {"min_volume": min_volume, "max_volume": max_volume, "n_volumes": n_volumes},
        structure=_structure(structure_name, structure_content),
    )
    return EosResult(**result)


async def run_neb(
    init_structure_content: str,
    init_structure_name: str,
    final_structure_content: str,
    final_structure_name: str,
    arch: str = "mace_mp",
    n_images: int = 15,
    fmax: float = 0.1,
) -> NebResult:
    """The worker writes the two endpoints into separate directories, so two
    files with the same name (two POSCARs) stay separate."""
    result = await _run(
        "neb",
        arch,
        {"n_images": n_images, "fmax": fmax},
        init_structure=_structure(init_structure_name, init_structure_content),
        final_structure=_structure(final_structure_name, final_structure_content),
    )
    return NebResult(**result)


async def run_phonons(
    structure_content: str,
    structure_name: str,
    arch: str = "mace_mp",
    supercell: int = 2,
    displacement: float = 0.01,
) -> PhononsResult:
    """Thermal properties in phonopy's own units (kJ/mol, J/K/mol, not eV),
    and `band_yaml`: phonopy band YAML with eigenvectors, written by
    janus-core, for the phonon visualizer."""
    result = await _run(
        "phonons",
        arch,
        {"supercell": supercell, "displacement": displacement},
        structure=_structure(structure_name, structure_content),
    )
    return PhononsResult(**result)
