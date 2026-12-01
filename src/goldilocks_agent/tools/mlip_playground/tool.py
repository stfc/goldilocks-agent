"""MLIP Playground's chat tools: its five calculations, each on a structure
file the chat holds, named by the model (#140).

The model names a file -- one the user attached, or the filename a
get_structure call returned -- and the server reads it from the chat
(`tools/chat_structures.py`), as DFT Workbench's `dft_open_structure` does:
re-typing a structure into a tool call is slow, and smaller models truncate
or alter it (#73). The tools take a `ToolContext` for the chat's messages
(`CONTEXT_TOOLS`).

Every call needs the user's confirmation first (`CONFIRMATION_REQUIRED`,
design doc 17.3; every call, not once per chat -- 2026-09-15): it runs a
real MACE calculation. The panel's own "Run calculation" button needs none:
clicking it already is the user's action.

`graph.py` sends the panel each call's arguments with its result and
summary, so the panel shows the calculation, parameters and structure the
chat ran. A geometry optimisation's relaxed structure becomes a file in the
chat (`GeomOptResult.chat_file`), so the next step can take it by name
(#160).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable

from goldilocks_agent.tools.chat_structures import find_structure
from goldilocks_agent.tools.context import ToolContext
from goldilocks_agent.tools.mlip_playground.client import (
    run_equation_of_state,
    run_geometry_optimization,
    run_neb,
    run_phonons,
    run_singlepoint,
)
from goldilocks_agent.tools.mlip_playground.models import (
    EosResult,
    GeomOptResult,
    NebResult,
    PhononsResult,
    SinglePointResult,
)


def _file_name_param(what: str = "The structure") -> dict:
    return {
        "type": "string",
        "description": (
            f"{what}: the exact name of a structure file in this chat, a file "
            "the user attached (the NAME in '[Attached file: NAME]') or the "
            "filename a get_structure call returned. MLIP Playground reads the "
            "file itself, so never pass the file's content."
        ),
    }


async def run_mlip_singlepoint(
    ctx: ToolContext, *, file_name: str
) -> SinglePointResult:
    found = find_structure(ctx.messages, file_name, "run_mlip_singlepoint")
    return await run_singlepoint(found.content, found.name)


async def run_mlip_geometry_optimization(
    ctx: ToolContext,
    *,
    file_name: str,
    fmax: float = 0.1,
    steps: int = 1000,
    relax_mode: str = "ionic",
) -> GeomOptResult:
    found = find_structure(ctx.messages, file_name, "run_mlip_geometry_optimization")
    result = await run_geometry_optimization(
        found.content, found.name, fmax=fmax, steps=steps, relax_mode=relax_mode
    )
    return result.model_copy(
        update={"optimised_file_name": optimised_file_name(found.name)}
    )


def optimised_file_name(structure_name: str) -> str:
    """The chat file a relaxed `structure_name` is kept as: the name the
    panel's Import gives it too (`handleImportMlipStructure`)."""
    return f"geo-opt-{re.sub(r'[.][^.]+$', '', structure_name)}.cif"


async def run_mlip_equation_of_state(
    ctx: ToolContext,
    *,
    file_name: str,
    min_volume: float = 0.95,
    max_volume: float = 1.05,
    n_volumes: int = 7,
) -> EosResult:
    found = find_structure(ctx.messages, file_name, "run_mlip_equation_of_state")
    return await run_equation_of_state(
        found.content,
        found.name,
        min_volume=min_volume,
        max_volume=max_volume,
        n_volumes=n_volumes,
    )


async def run_mlip_neb(
    ctx: ToolContext,
    *,
    init_file_name: str,
    final_file_name: str,
    n_images: int = 15,
    fmax: float = 0.1,
) -> NebResult:
    init = find_structure(ctx.messages, init_file_name, "run_mlip_neb")
    final = find_structure(ctx.messages, final_file_name, "run_mlip_neb")
    return await run_neb(
        init.content,
        init.name,
        final.content,
        final.name,
        n_images=n_images,
        fmax=fmax,
    )


async def run_mlip_phonons(
    ctx: ToolContext,
    *,
    file_name: str,
    supercell: int = 2,
    displacement: float = 0.01,
) -> PhononsResult:
    found = find_structure(ctx.messages, file_name, "run_mlip_phonons")
    return await run_phonons(
        found.content, found.name, supercell=supercell, displacement=displacement
    )


TOOL_SCHEMA: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "run_mlip_singlepoint",
            "description": (
                "Run a MACE (MACE-MP-0) single-point calculation on a structure "
                "file in this chat: energy, forces and stress. A quick "
                "pre-check, e.g. whether a structure looks reasonable, before "
                "DFT. The user confirms each run."
            ),
            "parameters": {
                "type": "object",
                "properties": {"file_name": _file_name_param()},
                "required": ["file_name"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_mlip_geometry_optimization",
            "description": (
                "Run a MACE geometry optimization on a structure file in this "
                "chat: atomic positions only (relax_mode 'ionic'), plus a "
                "hydrostatic cell relaxation ('cell'), or plus the full cell "
                "('full'). Returns the final energy and the largest remaining "
                "force, and keeps the relaxed structure in this chat as the "
                "file named by optimised_file_name, which dft_open_structure "
                "and the other MLIP tools can open. The user confirms each run."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_name": _file_name_param(),
                    "fmax": {
                        "type": "number",
                        "description": "Force convergence, eV/Å. Default 0.1.",
                    },
                    "steps": {
                        "type": "integer",
                        "description": "Maximum optimisation steps. Default 1000.",
                    },
                    "relax_mode": {
                        "type": "string",
                        "enum": ["ionic", "cell", "full"],
                        "description": (
                            "'ionic': atoms only. 'cell': hydrostatic cell "
                            "pressure + atoms. 'full': full cell tensor + "
                            "atoms. Default 'ionic'."
                        ),
                    },
                },
                "required": ["file_name"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_mlip_equation_of_state",
            "description": (
                "Run a MACE equation-of-state scan on a structure file in "
                "this chat: energy against volume over isotropic scalings of "
                "the cell, fitted for the bulk modulus, the equilibrium volume "
                "v_0 and energy e_0. The user confirms each run."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_name": _file_name_param(),
                    "min_volume": {
                        "type": "number",
                        "description": "Minimum volume scaling factor. Default 0.95.",
                    },
                    "max_volume": {
                        "type": "number",
                        "description": "Maximum volume scaling factor. Default 1.05.",
                    },
                    "n_volumes": {
                        "type": "integer",
                        "description": "Number of volume points to sample. Default 7.",
                    },
                },
                "required": ["file_name"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_mlip_neb",
            "description": (
                "Run a MACE nudged elastic band (NEB) calculation between two "
                "structure files in this chat, the states before and after a "
                "hop with the same atoms, to estimate its barrier. The user "
                "confirms each run."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "init_file_name": _file_name_param("The initial state"),
                    "final_file_name": _file_name_param("The final state"),
                    "n_images": {
                        "type": "integer",
                        "description": "Number of intermediate NEB images. Default 15.",
                    },
                    "fmax": {
                        "type": "number",
                        "description": "Force convergence, eV/Å. Default 0.1.",
                    },
                },
                "required": ["init_file_name", "final_file_name"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_mlip_phonons",
            "description": (
                "Run a MACE phonon calculation (Phonopy) on a structure file "
                "in this chat: the band structure and thermal properties "
                "(heat capacity, entropy, free energy) over temperature. The "
                "costliest of the five, since it evaluates a supercell per "
                "displacement; at most 500 atoms in the supercell. The user "
                "confirms each run."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_name": _file_name_param(),
                    "supercell": {
                        "type": "integer",
                        "description": "Supercell scale factor. Default 2.",
                    },
                    "displacement": {
                        "type": "number",
                        "description": "Atomic displacement in Å. Default 0.01.",
                    },
                },
                "required": ["file_name"],
                "additionalProperties": False,
            },
        },
    },
]

TOOL_DISPATCH: dict[str, Callable[..., Awaitable]] = {
    "run_mlip_singlepoint": run_mlip_singlepoint,
    "run_mlip_geometry_optimization": run_mlip_geometry_optimization,
    "run_mlip_equation_of_state": run_mlip_equation_of_state,
    "run_mlip_neb": run_mlip_neb,
    "run_mlip_phonons": run_mlip_phonons,
}

CONFIRMATION_REQUIRED: set[str] = set(TOOL_DISPATCH)
# All five read the chat's structure files.
CONTEXT_TOOLS: set[str] = set(TOOL_DISPATCH)

_CALC_DESCRIPTIONS = {
    "run_mlip_singlepoint": "a single-point energy/forces calculation",
    "run_mlip_geometry_optimization": "a geometry optimization",
    "run_mlip_equation_of_state": "an equation-of-state scan",
    "run_mlip_neb": "a nudged elastic band calculation",
    "run_mlip_phonons": "a phonon calculation",
}


def _confirmation_label(name: str, args: dict) -> str:
    if name == "run_mlip_neb":
        on = f"from {args.get('init_file_name')!r} to {args.get('final_file_name')!r}"
    else:
        on = f"on {args.get('file_name')!r}"
    return f"Run {_CALC_DESCRIPTIONS.get(name, name)} {on} with MACE?"


CONFIRMATION_LABELS: dict[str, Callable[[dict], str]] = {
    name: (lambda args, name=name: _confirmation_label(name, args))
    for name in CONFIRMATION_REQUIRED
}
