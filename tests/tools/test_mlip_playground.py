"""MLIP Playground (design doc 12.4 · implementation plan Step 7,
2026-09-15 confirmed as the next piece to build; same-day rewrite from
vendored-janus-api/HTTP to a direct `janus` CLI subprocess, see
`client.py`'s docstring).

Model shape/trimming is tested directly (pure Python, no network or
subprocess needed). Actually running a calculation needs `./mlip-cli`
installed (`uv run poe install-mlip`: several GB for torch/mace, plus the
MACE model) -- that's a per-developer setup step, not something CI or a
fresh clone has, so the real run is `integration`-marked and skipped unless
`GOLDILOCKS_AGENT_MLIP_ENABLED` is set (same pattern as
`requires_anthropic_key`/`requires_local_model` in test_graph.py).
AGENTS.md's testing philosophy: verify real behavior when it's available,
don't mock the CLI's own file-writing contract just to have *a* test for
it.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path

import pytest
from ase.build import bulk
from ase.io import write
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from goldilocks_agent.agent_profile import LOCAL, WEB
from goldilocks_agent.config import read_mlip_device
from goldilocks_agent.tools import (
    CONFIRMATION_REQUIRED_TOOLS,
    TOOL_DISPATCH,
)
from goldilocks_agent.tools.context import ToolContext
from goldilocks_agent.tools.mlip_playground import (
    EosResult,
    GeomOptResult,
    NebResult,
    PhononsResult,
    SinglePointResult,
    client,
    environment,
    limits,
    run_equation_of_state,
    run_geometry_optimization,
    run_neb,
    run_phonons,
    run_singlepoint,
    workers,
)
from goldilocks_agent.tools.mlip_playground.tool import (
    CONFIRMATION_LABELS as MLIP_CONFIRMATION_LABELS,
    TOOL_DISPATCH as MLIP_TOOL_DISPATCH,
    TOOL_SCHEMA as MLIP_TOOL_SCHEMA,
    run_mlip_geometry_optimization,
    run_mlip_neb,
    run_mlip_singlepoint,
)

requires_mlip_enabled = pytest.mark.skipif(
    not os.environ.get("GOLDILOCKS_AGENT_MLIP_ENABLED"),
    reason="GOLDILOCKS_AGENT_MLIP_ENABLED not set -- MLIP Playground opt-in",
)

_NACL_CIF = """\
data_NaCl
_cell_length_a 5.6402
_cell_length_b 5.6402
_cell_length_c 5.6402
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_symmetry_space_group_name_H-M "P 1"
loop_
_atom_site_label
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
Na 0.0 0.0 0.0
Cl 0.5 0.5 0.5
"""

# Smallest realistic NEB case: nearest-neighbour vacancy hop in a 2x1x1 FCC
# Al supercell (7 atoms -- 8-atom conventional cubic cell minus one vacancy).
# Both endpoints have the same 7 atoms; only the vacancy site differs (atom
# at (0, 0.5, 0.5) in the init structure has hopped to the vacant (0, 0, 0)
# site in the final structure, the FCC nearest-neighbour distance, ~2.86 Å
# for a=4.05 Å). Verified live against the real `janus neb` CLI before
# adding here: converges in ~7s with `--n-images 3 --fmax 0.5`, "ase"/idpp
# interpolation (janus-core's own default) avoids clashing with neighbouring
# atoms along the path, and gives a barrier (~0.76 eV) in the right
# ballpark for known Al vacancy-migration energies (~0.6-0.7 eV,
# experiment/DFT) -- plausible, not exact, since this is an unrelaxed,
# single-vacancy, non-cubic-shaped small supercell, not a converged
# calculation.
_AL_VACANCY_INIT_CIF = """\
data_image0
_chemical_formula_structural       Al7
_chemical_formula_sum              "Al7"
_cell_length_a       8.1
_cell_length_b       4.05
_cell_length_c       4.05
_cell_angle_alpha    90.0
_cell_angle_beta     90.0
_cell_angle_gamma    90.0

_space_group_name_H-M_alt    "P 1"
_space_group_IT_number       1

loop_
  _space_group_symop_operation_xyz
  'x, y, z'

loop_
  _atom_site_type_symbol
  _atom_site_label
  _atom_site_symmetry_multiplicity
  _atom_site_fract_x
  _atom_site_fract_y
  _atom_site_fract_z
  _atom_site_occupancy
  Al  Al1       1.0  0.0  0.5  0.5  1.0000
  Al  Al2       1.0  0.25  0.0  0.5  1.0000
  Al  Al3       1.0  0.25  0.5  0.0  1.0000
  Al  Al4       1.0  0.5  0.0  0.0  1.0000
  Al  Al5       1.0  0.5  0.5  0.5  1.0000
  Al  Al6       1.0  0.75  0.0  0.5  1.0000
  Al  Al7       1.0  0.75  0.5  0.0  1.0000
"""

_AL_VACANCY_FINAL_CIF = """\
data_image0
_chemical_formula_structural       Al7
_chemical_formula_sum              "Al7"
_cell_length_a       8.1
_cell_length_b       4.05
_cell_length_c       4.05
_cell_angle_alpha    90.0
_cell_angle_beta     90.0
_cell_angle_gamma    90.0

_space_group_name_H-M_alt    "P 1"
_space_group_IT_number       1

loop_
  _space_group_symop_operation_xyz
  'x, y, z'

loop_
  _atom_site_type_symbol
  _atom_site_label
  _atom_site_symmetry_multiplicity
  _atom_site_fract_x
  _atom_site_fract_y
  _atom_site_fract_z
  _atom_site_occupancy
  Al  Al1       1.0  0.0  0.0  0.0  1.0000
  Al  Al2       1.0  0.25  0.0  0.5  1.0000
  Al  Al3       1.0  0.25  0.5  0.0  1.0000
  Al  Al4       1.0  0.5  0.0  0.0  1.0000
  Al  Al5       1.0  0.5  0.5  0.5  1.0000
  Al  Al6       1.0  0.75  0.0  0.5  1.0000
  Al  Al7       1.0  0.75  0.5  0.0  1.0000
"""


def test_only_the_local_version_offers_mlip_tools_to_the_llm() -> None:
    """MLIP Playground runs MACE on the user's own machine: the local version
    offers its tools, the shared web deployment doesn't (2026-11-09). Its
    dispatch and confirmation entries stay registered; graph.call_tool
    refuses a tool the deployment didn't offer before reaching them."""
    mlip_names = set(MLIP_TOOL_DISPATCH)

    assert set(LOCAL.tools) >= mlip_names
    assert set(WEB.tools) & mlip_names == set()
    assert set(TOOL_DISPATCH) >= mlip_names
    assert mlip_names <= CONFIRMATION_REQUIRED_TOOLS


def _chat(*messages) -> ToolContext:
    """A ToolContext over `messages`, the only part MLIP's tools read."""
    return ToolContext(
        thread_id="t",
        messages=list(messages),
        emit=lambda event: None,
        store=None,
        core=None,
    )


def _attached(name: str, content: str) -> str:
    return f"[Attached file: {name}]\n```cif\n{content}```"


def test_no_mlip_tool_takes_structure_content() -> None:
    """#140: the model names a structure file; re-typing one into a tool
    call is slow, and smaller models truncate or alter it (#73)."""
    for schema in MLIP_TOOL_SCHEMA:
        properties = schema["function"]["parameters"]["properties"]
        assert not any("content" in name for name in properties), properties
        assert any(name.endswith("file_name") for name in properties)


def test_an_mlip_tool_reads_an_attached_file_by_its_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = _record_jobs(monkeypatch)
    chat = _chat(
        HumanMessage(content=f"Relax this.\n{_attached('NaCl.cif', _NACL_CIF)}")
    )

    asyncio.run(run_mlip_singlepoint(chat, file_name="NaCl.cif"))

    assert jobs[0]["structure"] == {"name": "NaCl.cif", "content": _NACL_CIF}


def test_an_mlip_tool_reads_a_structure_get_structure_fetched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = _record_jobs(monkeypatch)
    call = {"name": "get_structure", "args": {}, "id": "c1"}
    chat = _chat(
        HumanMessage(content="Find NaCl."),
        AIMessage(content="", tool_calls=[call]),
        ToolMessage(
            content=json.dumps({"filename": "mp-22862.cif", "content": _NACL_CIF}),
            tool_call_id="c1",
        ),
    )

    asyncio.run(
        run_mlip_neb(
            chat, init_file_name="mp-22862.cif", final_file_name="mp-22862.cif"
        )
    )

    assert jobs[0]["init_structure"]["content"] == _NACL_CIF
    assert jobs[0]["final_structure"]["name"] == "mp-22862.cif"


def test_a_relaxed_structure_becomes_a_chat_file_the_next_tool_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#160: a chat geometry optimisation keeps its relaxed structure in the
    chat as geo-opt-<name>.cif. The model sees the name, never the CIF, and
    the next tool (another MLIP run, or dft_open_structure) finds it by it."""
    from goldilocks_agent.graph import _chat_file, _tool_message, _tool_result_event

    jobs = _record_jobs(monkeypatch)

    async def relaxed(job: dict, gpu_gib: float) -> dict:
        jobs.append(job)
        if job["calculation"] != "geomopt":
            return {}
        return {
            "final_energy": -6.8,
            "max_force": 0.01,
            "optimised_structure": _NACL_CIF,
        }

    monkeypatch.setattr(workers, "run_job", relaxed)
    attached = HumanMessage(content=f"Relax this.\n{_attached('NaCl.cif', _NACL_CIF)}")
    call = {"name": "run_mlip_geometry_optimization", "args": {}, "id": "c1"}

    result = asyncio.run(
        run_mlip_geometry_optimization(_chat(attached), file_name="NaCl.cif")
    )
    stored = _tool_message(
        {"messages": [attached]}, call, result.model_dump_for_llm(), _chat_file(result)
    )

    file = {"filename": "geo-opt-NaCl.cif", "content": _NACL_CIF}
    assert json.loads(stored["content"])["optimised_file_name"] == "geo-opt-NaCl.cif"
    assert _NACL_CIF not in stored["content"]
    assert stored["artifact"] == {"file": file}
    assert _tool_result_event(call, result)["file"] == file

    chat = _chat(
        attached,
        AIMessage(content="", tool_calls=[call]),
        ToolMessage(
            content=stored["content"], tool_call_id="c1", artifact=stored["artifact"]
        ),
    )
    asyncio.run(run_mlip_singlepoint(chat, file_name="geo-opt-NaCl.cif"))
    assert jobs[-1]["structure"] == {"name": "geo-opt-NaCl.cif", "content": _NACL_CIF}


def test_an_unknown_file_name_lists_the_chat_s_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = _record_jobs(monkeypatch)
    chat = _chat(HumanMessage(content=_attached("NaCl.cif", _NACL_CIF)))

    with pytest.raises(ValueError) as refused:
        asyncio.run(run_mlip_singlepoint(chat, file_name="nacl.cif"))
    assert '"NaCl.cif"' in str(refused.value)
    assert "run_mlip_singlepoint" in str(refused.value)
    assert jobs == []


def test_the_confirmation_card_names_the_files() -> None:
    assert MLIP_CONFIRMATION_LABELS["run_mlip_phonons"]({"file_name": "Si.cif"}) == (
        "Run a phonon calculation on 'Si.cif' with MACE?"
    )
    assert (
        MLIP_CONFIRMATION_LABELS["run_mlip_neb"](
            {"init_file_name": "a.cif", "final_file_name": "b.cif"}
        )
        == "Run a nudged elastic band calculation from 'a.cif' to 'b.cif' with MACE?"
    )


def test_singlepoint_result_trims_forces_for_llm_but_keeps_them_for_panel() -> None:
    result = SinglePointResult(energy=-3.5, forces=[[0.1, 0.0, 0.0]], stress=[0.01])

    full = result.model_dump()
    trimmed = result.model_dump_for_llm()

    assert full["forces"] == [[0.1, 0.0, 0.0]]
    assert "forces" not in trimmed
    assert trimmed["energy"] == -3.5
    assert "eV" in result.summary()


def test_geomopt_result_trims_optimised_structure_for_llm() -> None:
    result = GeomOptResult(
        final_energy=-10.0, max_force=0.02, optimised_structure=_NACL_CIF
    )

    trimmed = result.model_dump_for_llm()

    assert "optimised_structure" not in trimmed
    assert result.model_dump()["optimised_structure"] == _NACL_CIF
    assert "final energy" in result.summary()


def test_eos_result_trims_arrays_and_svg_for_llm() -> None:
    result = EosResult(
        bulk_modulus=24.5,
        v_0=45.0,
        e_0=-3.2,
        volumes=[40.0, 45.0, 50.0],
        energies=[-3.0, -3.2, -3.1],
        eos_svg="<svg></svg>",
    )

    trimmed = result.model_dump_for_llm()

    assert set(trimmed) == {"bulk_modulus", "v_0", "e_0"}
    assert "bulk modulus" in result.summary()


def test_neb_result_trims_svg_and_traj_for_llm() -> None:
    result = NebResult(
        barrier=0.5, delta_e=0.1, max_force=0.05, neb_svg="<svg/>", neb_traj="...xyz..."
    )

    trimmed = result.model_dump_for_llm()

    assert set(trimmed) == {"barrier", "delta_e", "max_force"}
    assert "barrier" in result.summary()


def test_phonons_result_trims_band_svg_and_yaml_for_llm() -> None:
    result = PhononsResult(
        temperatures=[0.0, 300.0],
        heat_capacity=[0.0, 12.3],
        entropy=[0.0, 5.0],
        free_energy=[1.0, 0.5],
        band_svg="<svg/>",
        band_yaml="phonopy: {}",
    )

    trimmed = result.model_dump_for_llm()

    assert "band_svg" not in trimmed
    assert "band_yaml" not in trimmed
    assert trimmed["temperatures"] == [0.0, 300.0]
    assert "2 temperature points" in result.summary()


def test_result_summaries_degrade_gracefully_with_no_data() -> None:
    assert "no energy" in SinglePointResult().summary()
    assert "no final energy" in GeomOptResult().summary()
    assert "no bulk modulus" in EosResult().summary()
    assert "no barrier" in NebResult().summary()
    assert "no thermal properties" in PhononsResult().summary()


def _record_jobs(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Replaces the size gate and the worker with recorders: every job is
    sized as 2 atoms, appended, and answered with an empty result (every
    result model field is optional)."""
    jobs: list[dict] = []

    async def fake_run_job(job: dict, gpu_gib: float) -> dict:
        jobs.append(job)
        return {}

    monkeypatch.setattr(client, "_require_enabled", lambda: None)
    monkeypatch.setattr(limits, "size_job", lambda job: limits.JobSize(2, 64))
    monkeypatch.setattr(workers, "run_job", fake_run_job)
    return jobs


@pytest.mark.parametrize(
    ("name", "file_name"),
    [
        ("NaCl.cif", "NaCl.cif"),
        ("POSCAR", "POSCAR"),
        ("Si (1).vasp", "Si__1_.vasp"),
        ("../../outside.cif", "_.._outside.cif"),
        ("/etc/outside.cif", "_etc_outside.cif"),
        ("..\\outside.cif", "_outside.cif"),
        ("..", "structure"),
        ("", "structure"),
    ],
)
def test_a_structure_reaches_the_worker_as_a_plain_file_name(
    monkeypatch: pytest.MonkeyPatch, name: str, file_name: str
) -> None:
    """The name comes from the request or the LLM; the worker writes the file
    under it, so no separator or leading dot may survive."""
    jobs = _record_jobs(monkeypatch)

    asyncio.run(run_singlepoint(_NACL_CIF, name))

    assert jobs[0]["structure"] == {"name": file_name, "content": _NACL_CIF}


@pytest.mark.parametrize(
    ("run", "kwargs", "calculation", "params"),
    [
        (run_singlepoint, {}, "singlepoint", {}),
        (
            run_geometry_optimization,
            {"fmax": 0.05, "steps": 20, "relax_mode": "cell"},
            "geomopt",
            {"fmax": 0.05, "steps": 20, "relax_mode": "cell"},
        ),
        (
            run_equation_of_state,
            {"min_volume": 0.9, "max_volume": 1.1, "n_volumes": 5},
            "eos",
            {"min_volume": 0.9, "max_volume": 1.1, "n_volumes": 5},
        ),
        (
            run_phonons,
            {"supercell": 3, "displacement": 0.02},
            "phonons",
            {"supercell": 3, "displacement": 0.02},
        ),
    ],
)
def test_each_calculation_sends_its_structure_and_parameters(
    monkeypatch: pytest.MonkeyPatch, run, kwargs: dict, calculation: str, params: dict
) -> None:
    jobs = _record_jobs(monkeypatch)

    asyncio.run(run(_NACL_CIF, "../outside.cif", **kwargs))

    assert jobs == [
        {
            "calculation": calculation,
            "params": params,
            "structure": {"name": "_outside.cif", "content": _NACL_CIF},
        }
    ]


def test_neb_sends_both_endpoints_even_with_the_same_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two uploads called POSCAR used to share one path, so the final
    structure overwrote the initial one and NEB ran final -> final. The
    worker writes each endpoint into its own directory."""
    jobs = _record_jobs(monkeypatch)

    asyncio.run(
        run_neb(
            _AL_VACANCY_INIT_CIF,
            "POSCAR",
            _AL_VACANCY_FINAL_CIF,
            "POSCAR",
            n_images=5,
            fmax=0.2,
        )
    )

    assert jobs == [
        {
            "calculation": "neb",
            "params": {"n_images": 5, "fmax": 0.2},
            "init_structure": {"name": "POSCAR", "content": _AL_VACANCY_INIT_CIF},
            "final_structure": {"name": "POSCAR", "content": _AL_VACANCY_FINAL_CIF},
        }
    ]


def test_only_mace_mp_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The worker loads MACE-MP only; another arch fails before any job."""
    jobs = _record_jobs(monkeypatch)

    with pytest.raises(RuntimeError, match="MACE-MP"):
        asyncio.run(run_singlepoint(_NACL_CIF, "NaCl.cif", arch="chgnet"))
    assert jobs == []


def test_a_worker_result_becomes_the_result_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker answers in the result model's own field names."""
    monkeypatch.setattr(client, "_require_enabled", lambda: None)

    async def fake_run_job(job: dict, gpu_gib: float) -> dict:
        return {"final_energy": -3.28, "max_force": 0.01, "optimised_structure": "x"}

    monkeypatch.setattr(workers, "run_job", fake_run_job)

    result = asyncio.run(run_geometry_optimization(_NACL_CIF, "NaCl.cif"))

    assert result == GeomOptResult(
        final_energy=-3.28, max_force=0.01, optimised_structure="x"
    )


@pytest.mark.parametrize(
    ("value", "device"), [(None, "cpu"), ("", "cpu"), ("CUDA", "cuda")]
)
def test_workers_load_the_installed_model_on_the_configured_device(
    monkeypatch: pytest.MonkeyPatch, value: str | None, device: str
) -> None:
    """The worker runs in ./mlip-cli's environment without syncing it (#22),
    loads the model the startup install downloaded, on
    GOLDILOCKS_AGENT_MLIP_DEVICE."""
    if value is None:
        monkeypatch.delenv("GOLDILOCKS_AGENT_MLIP_DEVICE", raising=False)
    else:
        monkeypatch.setenv("GOLDILOCKS_AGENT_MLIP_DEVICE", value)
    cli_path = environment.mlip_cli_path()

    assert workers._worker_command() == [
        *("uv", "run", "--no-sync", "--project", str(cli_path), "python"),
        str(cli_path / "worker.py"),
        *("--device", device, "--model", environment.MACE_MP_MODEL),
    ]


def test_an_unknown_mlip_device_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """No mps: MACE-MP runs in float64, which MPS doesn't support."""
    monkeypatch.setenv("GOLDILOCKS_AGENT_MLIP_DEVICE", "mps")

    with pytest.raises(ValueError, match="cpu, cuda"):
        read_mlip_device()


def _fake_mlip_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, janus_installed: bool
) -> list[dict]:
    """Points the client at a stand-in `./mlip-cli` in `tmp_path` and enables
    MLIP; jobs that reach the worker are recorded."""
    cli_path = tmp_path / "mlip-cli"
    (cli_path / ".venv" / "bin").mkdir(parents=True)
    if janus_installed:
        (cli_path / ".venv" / "bin" / "janus").touch()
    monkeypatch.setenv("GOLDILOCKS_AGENT_MLIP_ENABLED", "1")
    monkeypatch.setattr(client, "mlip_cli_path", lambda: cli_path)
    jobs: list[dict] = []

    async def fake_run_job(job: dict, gpu_gib: float) -> dict:
        jobs.append(job)
        return {}

    monkeypatch.setattr(workers, "run_job", fake_run_job)
    return jobs


@pytest.mark.parametrize(
    ("status", "failure", "message"),
    [
        ("installing", None, "still installing"),
        ("failed", "network unreachable", "install failed: network unreachable"),
    ],
)
def test_calculations_refuse_during_or_after_a_failed_startup_install(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    status: str,
    failure: str | None,
    message: str,
) -> None:
    jobs = _fake_mlip_cli(monkeypatch, tmp_path, janus_installed=True)
    monkeypatch.setattr(environment, "_status", status)
    monkeypatch.setattr(environment, "_failure", failure)

    with pytest.raises(RuntimeError, match=message):
        asyncio.run(run_singlepoint(_NACL_CIF, "NaCl.cif"))
    assert jobs == []


@pytest.mark.parametrize(
    ("device", "pool"), [(None, "20"), ("cuda", None), ("cpu", "20")]
)
def test_the_shared_deployment_refuses_mlip_without_a_gpu_budget(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, device, pool
) -> None:
    """#20, fail closed: on the shared server only the GPU, with its pool,
    bounds what a job holds."""
    jobs = _fake_mlip_cli(monkeypatch, tmp_path, janus_installed=True)
    monkeypatch.setattr(environment, "_status", "not_started")
    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "1")
    for name, value in [
        ("GOLDILOCKS_AGENT_MLIP_DEVICE", device),
        ("GOLDILOCKS_AGENT_MLIP_GPU_POOL_GB", pool),
    ]:
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    with pytest.raises(RuntimeError, match="on the shared deployment"):
        asyncio.run(run_singlepoint(_NACL_CIF, "NaCl.cif"))
    assert jobs == []


def _extxyz(atoms) -> str:
    buffer = io.StringIO()
    write(buffer, atoms, format="extxyz")
    return buffer.getvalue()


def _job(calculation: str, content: str, name: str = "x.extxyz", **params) -> dict:
    return {
        "calculation": calculation,
        "params": params,
        "structure": {"name": name, "content": content},
    }


_CU_500 = bulk("Cu", "fcc", a=3.61, cubic=True).repeat((5, 5, 5))


def test_the_size_gate_counts_atoms_and_pairs_within_the_cutoff() -> None:
    """MACE's memory follows the pairs within its 6 Å cutoff: fcc Cu has more
    than twice the pairs per atom of rock-salt NaCl."""
    nacl = bulk("NaCl", "rocksalt", a=5.64, cubic=True).repeat((3, 3, 3))

    nacl_size = limits.size_job(_job("singlepoint", _extxyz(nacl)))
    cu_size = limits.size_job(_job("singlepoint", _extxyz(_CU_500)))

    assert nacl_size == limits.JobSize(216, 6912)
    assert cu_size == limits.JobSize(500, 39000)
    assert cu_size.gpu_gib() > nacl_size.gpu_gib()


def test_the_size_gate_allows_500_atoms_and_refuses_501() -> None:
    assert limits.size_job(_job("singlepoint", _extxyz(_CU_500))).atoms == 500
    bigger = _CU_500.copy()
    bigger.append("Cu")

    with pytest.raises(limits.MlipRequestRejected, match="501 atoms in the cell"):
        limits.size_job(_job("singlepoint", _extxyz(bigger)))


def test_phonons_are_sized_by_their_supercell() -> None:
    """A 2-atom cell at supercell 6 evaluates 432 atoms; at 7, 686."""
    assert (
        limits.size_job(
            _job("phonons", _NACL_CIF, "x.cif", supercell=6, displacement=0.01)
        ).atoms
        == 432
    )

    with pytest.raises(
        limits.MlipRequestRejected, match="686 atoms after the supercell"
    ):
        limits.size_job(
            _job("phonons", _NACL_CIF, "x.cif", supercell=7, displacement=0.01)
        )


@pytest.mark.parametrize(
    ("job", "message"),
    [
        (
            _job("geomopt", _NACL_CIF, "x.cif", fmax=0.1, steps=0, relax_mode="ionic"),
            "steps must be positive",
        ),
        (
            _job("phonons", _NACL_CIF, "x.cif", supercell=0, displacement=0.01),
            "supercell must be positive",
        ),
        (
            _job(
                "eos", _NACL_CIF, "x.cif", min_volume=0.95, max_volume=-1, n_volumes=7
            ),
            "max_volume must be positive",
        ),
        (
            _job("singlepoint", "not a structure", "x.cif"),
            "Couldn't read the structure",
        ),
        (
            {
                "calculation": "neb",
                "params": {"n_images": 16, "fmax": 0.1},
                "init_structure": {"name": "a.cif", "content": _NACL_CIF},
                "final_structure": {"name": "b.cif", "content": _NACL_CIF},
            },
            "16 images: the limit is 15",
        ),
    ],
)
def test_the_size_gate_refuses_what_cant_run(job: dict, message: str) -> None:
    with pytest.raises(limits.MlipRequestRejected, match=message):
        limits.size_job(job)


def test_neb_is_sized_by_its_larger_endpoint() -> None:
    job = {
        "calculation": "neb",
        "params": {"n_images": 5, "fmax": 0.1},
        "init_structure": {"name": "a.cif", "content": _AL_VACANCY_INIT_CIF},
        "final_structure": {"name": "b.extxyz", "content": _extxyz(_CU_500)},
    }

    assert limits.size_job(job) == limits.JobSize(500, 39000)


def test_an_oversized_job_never_reaches_a_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(client, "_require_enabled", lambda: None)
    reached = []

    async def fake_run_job(job: dict, gpu_gib: float) -> dict:
        reached.append(job)
        return {}

    monkeypatch.setattr(workers, "run_job", fake_run_job)

    with pytest.raises(limits.MlipRequestRejected):
        asyncio.run(run_phonons(_NACL_CIF, "NaCl.cif", supercell=8))
    assert reached == []


def test_calculations_refuse_when_janus_isnt_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No startup install ran in this process and `./mlip-cli` has no janus:
    say how to install it rather than starting a worker that can't import
    janus-core."""
    jobs = _fake_mlip_cli(monkeypatch, tmp_path, janus_installed=False)
    monkeypatch.setattr(environment, "_status", "not_started")

    with pytest.raises(RuntimeError, match="poe install-mlip"):
        asyncio.run(run_singlepoint(_NACL_CIF, "NaCl.cif"))
    assert jobs == []


def _record_install_steps(
    monkeypatch: pytest.MonkeyPatch, *, failing_step: int | None = None
) -> list[list[str]]:
    """Replaces subprocess creation in `environment` with a recorder of each
    argv. Step `failing_step` (0-based) exits 1 with an error on stderr."""
    steps: list[list[str]] = []

    class _Step:
        def __init__(self, failed: bool) -> None:
            self.returncode = 1 if failed else 0
            self._stderr = b"error: the lockfile needs to be updated" if failed else b""

        async def communicate(self):
            return b"", self._stderr

    async def fake_exec(*args, **kwargs):
        steps.append(list(args))
        return _Step(failed=len(steps) - 1 == failing_step)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(environment, "_status", "not_started")
    monkeypatch.setattr(environment, "_failure", None)
    monkeypatch.setattr(environment, "_install_task", None)
    return steps


def test_install_syncs_the_lockfile_then_downloads_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    steps = _record_install_steps(monkeypatch)

    async def install_in_background() -> None:
        await environment.start_install()

    asyncio.run(install_in_background())

    cli_path = environment.mlip_cli_path()
    assert steps == [
        ["uv", "sync", "--locked", "--project", str(cli_path)],
        [
            *("uv", "run", "--no-sync", "--project", str(cli_path), "python"),
            *(str(cli_path / "download_model.py"), environment.MACE_MP_MODEL),
        ],
    ]
    environment.check_ready()


def test_a_failed_startup_install_is_kept_for_calculations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sync that fails (here, a lockfile out of date with pyproject.toml)
    stops the install before the model download, and every later
    calculation names the reason."""
    steps = _record_install_steps(monkeypatch, failing_step=0)

    async def install_in_background() -> None:
        await environment.start_install()

    asyncio.run(install_in_background())

    assert len(steps) == 1
    with pytest.raises(RuntimeError, match="lockfile needs to be updated"):
        environment.check_ready()


def test_the_committed_lockfile_matches_the_janus_core_pin() -> None:
    """`uv sync --locked` refuses a lockfile that doesn't match
    pyproject.toml, which would fail every startup install."""
    cli_path = environment.mlip_cli_path()
    pin = next(
        line
        for line in (cli_path / "pyproject.toml").read_text().splitlines()
        if '"janus-core[mace]==' in line
    )
    version = pin.split("==")[1].strip('",')
    lock = (cli_path / "uv.lock").read_text()

    assert f'name = "janus-core"\nversion = "{version}"' in lock


def _run_with_worker(calculation):
    """Runs a real calculation on its own event loop, then kills the standby
    worker it left warming, on the same loop."""

    async def run_then_shut_down():
        try:
            return await calculation
        finally:
            await workers.shutdown()

    return asyncio.run(run_then_shut_down())


@pytest.mark.integration
@requires_mlip_enabled
def test_run_singlepoint_against_real_janus_core() -> None:
    result = _run_with_worker(run_singlepoint(_NACL_CIF, "NaCl.cif"))
    assert result.energy is not None
    assert result.forces and len(result.forces) == 2
    assert result.stress and len(result.stress) == 3


@pytest.mark.integration
@requires_mlip_enabled
@pytest.mark.parametrize("relax_mode", ["ionic", "cell", "full"])
def test_run_geomopt_against_real_janus_core(relax_mode: str) -> None:
    """Every relax mode the panel offers. "cell" failed through the `janus`
    CLI, which rejected `hydrostatic_strain` passed in `filter_kwargs` next
    to `--opt-cell-lengths` (#162)."""
    result = _run_with_worker(
        run_geometry_optimization(
            _NACL_CIF, "NaCl.cif", fmax=0.2, steps=50, relax_mode=relax_mode
        )
    )
    assert result.final_energy is not None
    assert result.optimised_structure


@pytest.mark.integration
@requires_mlip_enabled
def test_run_eos_against_real_janus_core() -> None:
    result = _run_with_worker(run_equation_of_state(_NACL_CIF, "NaCl.cif"))
    assert result.bulk_modulus is not None
    assert result.bulk_modulus > 0
    assert result.v_0 is not None
    assert result.e_0 is not None
    assert result.volumes and result.energies
    assert len(result.volumes) == len(result.energies) == 7
    assert result.eos_svg and "<svg" in result.eos_svg


@pytest.mark.integration
@requires_mlip_enabled
def test_run_neb_against_real_janus_core() -> None:
    """First-ever real run of `run_neb` (previously only checked against
    source, never executed) -- an Al FCC nearest-neighbour vacancy hop, the
    smallest structure that still makes a legitimate two-endpoint NEB case
    (see `_AL_VACANCY_INIT_CIF`'s comment for why this structure)."""
    result = _run_with_worker(
        run_neb(
            _AL_VACANCY_INIT_CIF,
            "Al_vacancy_init.cif",
            _AL_VACANCY_FINAL_CIF,
            "Al_vacancy_final.cif",
            n_images=3,
            fmax=0.5,
        )
    )
    assert result.barrier is not None
    assert result.barrier > 0
    assert result.delta_e is not None
    assert result.max_force is not None
    assert result.neb_svg and "<svg" in result.neb_svg
    assert result.neb_traj and "Lattice" in result.neb_traj


@pytest.mark.integration
@requires_mlip_enabled
def test_run_phonons_against_real_janus_core() -> None:
    result = _run_with_worker(run_phonons(_NACL_CIF, "NaCl.cif"))
    assert result.temperatures
    assert result.heat_capacity and len(result.heat_capacity) == len(
        result.temperatures
    )
    assert result.entropy and result.free_energy
    # heat capacity must rise from 0 at T=0 towards the Dulong-Petit limit --
    # a real physical constraint, not just "some numbers came back".
    assert result.heat_capacity[0] == pytest.approx(0.0, abs=1e-6)
    assert result.heat_capacity[-1] > result.heat_capacity[0]
    assert result.band_svg and "<svg" in result.band_svg
    # The phonon visualizer reads phonopy band YAML with eigenvectors:
    # "nqpoint" is its top-level key, "eigenvector" what `write_full` adds.
    assert result.band_yaml and "nqpoint" in result.band_yaml
    assert "eigenvector" in result.band_yaml
