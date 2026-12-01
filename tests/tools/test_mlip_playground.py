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
import os
from pathlib import Path

import pytest

from goldilocks_agent.agent_profile import LOCAL, WEB
from goldilocks_agent.tools import (
    CONFIRMATION_REQUIRED_TOOLS,
    TOOL_DISPATCH,
)
from goldilocks_agent.tools.mlip_playground import (
    EosResult,
    GeomOptResult,
    NebResult,
    PhononsResult,
    SinglePointResult,
    client,
    environment,
    run_equation_of_state,
    run_geometry_optimization,
    run_neb,
    run_phonons,
    run_singlepoint,
)
from goldilocks_agent.tools.mlip_playground.tool import (
    TOOL_DISPATCH as MLIP_TOOL_DISPATCH,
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


def _record_janus_inputs(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Replaces every `./mlip-cli` subprocess with a no-op. Each `janus` call
    appends its arguments, its run directory (the `--file-prefix` parent)
    and, per structure flag, the input path and the content it holds at call
    time."""
    calls = []

    async def fake_run_in_mlip_cli(executable: str, *args: str) -> None:
        if executable != "janus":
            return
        argv = list(args)
        inputs = {}
        for flag in ("--struct", "--init-struct", "--final-struct"):
            if flag in argv:
                path = Path(argv[argv.index(flag) + 1])
                inputs[flag] = (path, path.read_text())
        run_dir = Path(argv[argv.index("--file-prefix") + 1]).parent
        calls.append({"argv": argv, "run_dir": run_dir, "inputs": inputs})

    monkeypatch.setattr(client, "_run_in_mlip_cli", fake_run_in_mlip_cli)
    return calls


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
def test_structure_name_only_names_a_file_inside_the_run_directory(
    monkeypatch: pytest.MonkeyPatch, name: str, file_name: str
) -> None:
    calls = _record_janus_inputs(monkeypatch)

    asyncio.run(run_singlepoint(_NACL_CIF, name))

    run_dir, inputs = calls[0]["run_dir"], calls[0]["inputs"]
    assert inputs["--struct"] == (run_dir / "input" / file_name, _NACL_CIF)


@pytest.mark.parametrize(
    "run",
    [run_singlepoint, run_geometry_optimization, run_equation_of_state, run_phonons],
)
def test_every_calculation_writes_its_structure_inside_the_run_directory(
    monkeypatch: pytest.MonkeyPatch, run
) -> None:
    calls = _record_janus_inputs(monkeypatch)

    asyncio.run(run(_NACL_CIF, "../outside.cif"))

    run_dir, inputs = calls[0]["run_dir"], calls[0]["inputs"]
    assert inputs["--struct"] == (run_dir / "input" / "_outside.cif", _NACL_CIF)


def test_neb_endpoints_with_the_same_name_stay_separate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two uploads called POSCAR used to share one path, so the final
    structure overwrote the initial one and NEB ran final -> final."""
    calls = _record_janus_inputs(monkeypatch)

    asyncio.run(
        run_neb(_AL_VACANCY_INIT_CIF, "POSCAR", _AL_VACANCY_FINAL_CIF, "POSCAR")
    )

    run_dir, inputs = calls[0]["run_dir"], calls[0]["inputs"]
    assert inputs["--init-struct"] == (
        run_dir / "init" / "POSCAR",
        _AL_VACANCY_INIT_CIF,
    )
    assert inputs["--final-struct"] == (
        run_dir / "final" / "POSCAR",
        _AL_VACANCY_FINAL_CIF,
    )


@pytest.mark.parametrize(
    "run",
    [run_singlepoint, run_geometry_optimization, run_equation_of_state, run_phonons],
)
def test_mace_mp_runs_name_the_model_the_install_downloaded(
    monkeypatch: pytest.MonkeyPatch, run
) -> None:
    """janus gets `--model` explicitly, so it never picks (and downloads,
    inside a request) a model other than the one installed at startup."""
    calls = _record_janus_inputs(monkeypatch)

    asyncio.run(run(_NACL_CIF, "NaCl.cif"))

    argv = calls[0]["argv"]
    assert argv[argv.index("--arch") + 1] == "mace_mp"
    assert argv[argv.index("--model") + 1] == environment.MACE_MP_MODEL


def _fake_mlip_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, janus_installed: bool
) -> list[list[str]]:
    """Points the client at a stand-in `./mlip-cli` in `tmp_path`, enables
    MLIP, and replaces subprocess creation with a recorder of each argv that
    exits 0."""
    cli_path = tmp_path / "mlip-cli"
    (cli_path / ".venv" / "bin").mkdir(parents=True)
    if janus_installed:
        (cli_path / ".venv" / "bin" / "janus").touch()
    monkeypatch.setenv("GOLDILOCKS_AGENT_MLIP_ENABLED", "1")
    monkeypatch.setattr(client, "mlip_cli_path", lambda: cli_path)
    spawned: list[list[str]] = []

    class _Done:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def fake_exec(*args, **kwargs):
        spawned.append(list(args))
        return _Done()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    return spawned


def test_janus_runs_without_syncing_its_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A calculation never installs anything: `uv run --no-sync`, so its
    timeout covers the calculation alone (#22)."""
    spawned = _fake_mlip_cli(monkeypatch, tmp_path, janus_installed=True)

    asyncio.run(client._run_janus("singlepoint", "--struct", "x.cif"))

    cli_path = str(tmp_path / "mlip-cli")
    janus = ["uv", "run", "--no-sync", "--project", cli_path, "janus"]
    assert spawned == [[*janus, "singlepoint", "--struct", "x.cif"]]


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
    spawned = _fake_mlip_cli(monkeypatch, tmp_path, janus_installed=True)
    monkeypatch.setattr(environment, "_status", status)
    monkeypatch.setattr(environment, "_failure", failure)

    with pytest.raises(RuntimeError, match=message):
        asyncio.run(run_singlepoint(_NACL_CIF, "NaCl.cif"))
    assert spawned == []


def test_calculations_refuse_when_janus_isnt_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No startup install ran in this process and `./mlip-cli` has no janus:
    say how to install it rather than letting `uv run --no-sync` fail."""
    spawned = _fake_mlip_cli(monkeypatch, tmp_path, janus_installed=False)
    monkeypatch.setattr(environment, "_status", "not_started")

    with pytest.raises(RuntimeError, match="poe install-mlip"):
        asyncio.run(run_singlepoint(_NACL_CIF, "NaCl.cif"))
    assert spawned == []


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


@pytest.mark.integration
@requires_mlip_enabled
def test_run_singlepoint_against_real_janus_cli() -> None:
    result = asyncio.run(run_singlepoint(_NACL_CIF, "NaCl.cif"))
    assert result.energy is not None


@pytest.mark.integration
@requires_mlip_enabled
def test_run_geomopt_against_real_janus_cli() -> None:
    result = asyncio.run(
        run_geometry_optimization(_NACL_CIF, "NaCl.cif", fmax=0.2, steps=50)
    )
    assert result.final_energy is not None
    assert result.optimised_structure


@pytest.mark.integration
@requires_mlip_enabled
def test_run_eos_against_real_janus_cli() -> None:
    result = asyncio.run(run_equation_of_state(_NACL_CIF, "NaCl.cif"))
    assert result.bulk_modulus is not None
    assert result.bulk_modulus > 0
    assert result.v_0 is not None
    assert result.e_0 is not None
    assert result.volumes and result.energies
    assert len(result.volumes) == len(result.energies) == 7
    assert result.eos_svg and "<svg" in result.eos_svg


@pytest.mark.integration
@requires_mlip_enabled
def test_run_neb_against_real_janus_cli() -> None:
    """First-ever real run of `run_neb` (previously only checked against
    source, never executed) -- an Al FCC nearest-neighbour vacancy hop, the
    smallest structure that still makes a legitimate two-endpoint NEB case
    (see `_AL_VACANCY_INIT_CIF`'s comment for why this structure)."""
    result = asyncio.run(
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
def test_run_phonons_against_real_janus_cli() -> None:
    result = asyncio.run(run_phonons(_NACL_CIF, "NaCl.cif"))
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
    # band_yaml is best-effort (render_band_yaml.py's own phonopy
    # post-processing subprocess, see client.py's docstring) -- assert it
    # actually succeeded here rather than silently accepting None, since a
    # real run is exactly what should catch that step regressing. "nqpoint"
    # is phonopy's own band.yaml top-level key (verified against a real
    # render_band_yaml.py run), not something we're inventing here.
    assert result.band_yaml and "nqpoint" in result.band_yaml
