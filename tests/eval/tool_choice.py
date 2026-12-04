"""Real-model tool-choice eval for picking the chat model (#68, phase 1).

Not collected by pytest, and needs the models it names. Each case is a chat
history; the eval asks a model for the next assistant step the way
`graph.call_llm` does on the web deployment (the agent's system message and tools,
OpenAI-style messages, streamed through litellm) and checks whether that step
is the expected one: which tool, with valid arguments, or no tool. Free-form
answers are not judged, except that an answer comes in the question's language,
the image case names a number, a summary of tool results states no parameter
values or walltime of its own and doesn't repeat the review card, and the
open-goal cases (G) switch the task the user asked for with dft_set, and the
setting cases (S) set exactly the values the user gave, and none of the model's
own, and after a spin-polarized review (M8) the answer names the magnetic
ordering applied and points to ranking the others, and after an mMACE ranking
(M10) it names the ordering goldilocks-core recommends without setting one,
and after a note that the task changed in the panel (M12) it reads the
settings again or names the new task, and after a note of a panel MLIP run
(M14) it quotes the run's energy without running it again.

Tool results in the multi-step cases are built from goldilocks-core 0.3.0's
recorded responses in app/src/__fixtures__/core, trimmed the way
app/src/dftWorkbench.ts trims them for the model.

    uv run python tests/eval/tool_choice.py \
        "ollama_chat/qwen3.8:latest,reasoning_effort=none,temperature=0.7,top_p=0.8" \
        "ollama_chat/ministral-3:8b,temperature=0.05" --runs 3

Each model argument is a litellm model string followed by comma-separated
key=value completion kwargs. The system message is graph.system_message for
--experience-level (default: none set), or nothing with --no-system-prompt.
Raw results go to --out as JSON lines, labelled with the model and, unless it
is the default, the system message variant.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import re
import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema
import litellm
import openai
from PIL import Image, ImageDraw

from goldilocks_agent.agent_profile import LOCAL, WEB
from goldilocks_agent.graph import add_tool_call_delta, system_message
from goldilocks_agent.tools import TOOL_SCHEMAS
from goldilocks_agent.tools.note import HEADER as NOTE_HEADER

# `--profile` picks the tools and prompt the model is sent; the default is
# the website's, since the eval picks and checks the web chat model.
PROFILES = {"web": WEB, "local": LOCAL}

FIXTURES = Path(__file__).resolve().parents[2] / "app" / "src" / "__fixtures__" / "core"
SCHEMAS = {name: t["function"]["parameters"] for name, t in TOOL_SCHEMAS.items()}


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


SI_CIF = _fixture("structure")["structure_content"]

NACL_POSCAR = """NaCl
1.0
5.64 0.00 0.00
0.00 5.64 0.00
0.00 0.00 5.64
Na Cl
4 4
Direct
0.0 0.0 0.0
0.5 0.5 0.0
0.5 0.0 0.5
0.0 0.5 0.5
0.5 0.0 0.0
0.0 0.5 0.0
0.0 0.0 0.5
0.5 0.5 0.5
"""

GAAS_CIF = """# generated using pymatgen
data_GaAs
_symmetry_space_group_name_H-M   'P 1'
_cell_length_a   4.06599954
_cell_length_b   4.06599954
_cell_length_c   4.06599954
_cell_angle_alpha   60.00000000
_cell_angle_beta   60.00000000
_cell_angle_gamma   60.00000000
_symmetry_Int_Tables_number   1
_chemical_formula_structural   GaAs
_chemical_formula_sum   'Ga1 As1'
_cell_volume   47.53175000
_cell_formula_units_Z   1
loop_
 _symmetry_equiv_pos_site_id
 _symmetry_equiv_pos_as_xyz
  1  'x, y, z'
loop_
 _atom_site_type_symbol
 _atom_site_label
 _atom_site_symmetry_multiplicity
 _atom_site_fract_x
 _atom_site_fract_y
 _atom_site_fract_z
 _atom_site_occupancy
  Ga  Ga0  1  0.00000000  0.00000000  0.00000000  1
  As  As1  1  0.25000000  0.25000000  0.25000000  1
"""


def _bcc_fe_cif(n: int) -> str:
    """A P1 CIF of an n x n x n bcc Fe supercell (2 n^3 sites), the size of a
    typical database entry for a supercell or a defect cell."""
    a = 2.87 * n
    lines = [
        "data_Fe",
        "_symmetry_space_group_name_H-M   'P 1'",
        *(f"_cell_length_{x}   {a:.8f}" for x in "abc"),
        *(f"_cell_angle_{x}   90.00000000" for x in ("alpha", "beta", "gamma")),
        "_symmetry_Int_Tables_number   1",
        "loop_",
        " _atom_site_type_symbol",
        " _atom_site_label",
        " _atom_site_fract_x",
        " _atom_site_fract_y",
        " _atom_site_fract_z",
        " _atom_site_occupancy",
    ]
    sites = [
        ((i + d) / n, (j + d) / n, (k + d) / n)
        for i in range(n)
        for j in range(n)
        for k in range(n)
        for d in (0.0, 0.5)
    ]
    lines += [
        f"  Fe  Fe{m}  {x:.8f}  {y:.8f}  {z:.8f}  1"
        for m, (x, y, z) in enumerate(sites)
    ]
    return "\n".join(lines) + "\n"


FE128_CIF = _bcc_fe_cif(4)
FE2_CIF = _bcc_fe_cif(1)


def _attached(name: str, lang: str, content: str, text: str) -> str:
    """A user message as App.tsx's send() builds it with one attached file."""
    return f"{text}\n\n[Attached file: {name}]\n```{lang}\n{content}```"


def _calculation(task: str = "scf_single_point") -> dict:
    return {
        "code": "quantum_espresso",
        "task": task,
        "hpc": None,
        "overrides": {},
    }


def _set_result(changed: dict) -> dict:
    """dftWorkbench.ts's dft_set result: what it changed and the new review
    (the recorded one, with the task it set)."""
    review = _review_result("explain")
    review["calculation"] = _calculation(changed.get("task", "scf_single_point"))
    return {"changed": changed, **review}


def _open_result() -> dict:
    """dftWorkbench.ts's dft_open_structure result for the Si fixture."""
    s = _fixture("inspect")["structure"]
    lat = s["lattice"]
    return {
        "structure": {
            "formula": s["formula"],
            "reduced_formula": s["reduced_formula"],
            "site_count": s["site_count"],
            "periodicity": s["periodicity"],
            "lattice": {
                k: lat[k]
                for k in ("lengths_angstrom", "angles_degrees", "volume_angstrom3")
            },
            "partially_occupied_sites": 0,
        },
        "calculation": _calculation(),
        "cleared_overrides": [],
        "tasks_available": [t["id"] for t in _fixture("capabilities")["tasks"]],
    }


def _review_result(name: str) -> dict:
    """dftWorkbench.ts's reviewForModel for a recorded /explain response."""
    explain = _fixture(name)
    records = {}
    for key, r in explain["records"].items():
        if r["status"] == "resolved":
            records[key] = {"value": r["value"], "source": r["source"]} | (
                {"source_note": r["source_note"]} if r.get("source_note") else {}
            )
        else:
            records[key] = {"status": r["status"]} | {
                k: r[k] for k in ("reason", "blocked_by") if r.get(k)
            }
    return {
        "calculation": _calculation(),
        "records": records,
        "warnings": [
            {k: w[k] for k in ("record", "level", "message")}
            for w in explain["warnings"]
        ],
        "blocking": [
            {k: b[k] for k in ("summary", "fields", "remedies")}
            for b in explain["blocking"]
        ],
    }


def _fe_open_result() -> dict:
    """dft_open_structure's result for the 2-site bcc Fe cell (FE2_CIF)."""
    opened = _open_result()
    opened["structure"] |= {
        "formula": "Fe2",
        "reduced_formula": "Fe",
        "site_count": 2,
        "lattice": {
            "lengths_angstrom": [2.87, 2.87, 2.87],
            "angles_degrees": [90.0, 90.0, 90.0],
            "volume_angstrom3": 23.639903,
        },
    }
    return opened


def _magnetic_review_result() -> dict:
    """dft_review for the 2-site bcc Fe cell (FE2_CIF), from goldilocks-core
    0.4.0's recorded /explain of it (explain-fe.json): spin-polarized,
    ferromagnetic by default, with the orderings its /magnetic-orderings
    lists, unranked (review.py's orderings_for_model, #195)."""
    review = _review_result("explain-fe")
    review["magnetic_orderings"] = {
        "applied": "fm",
        "source": "heuristic",
        "candidates": [
            {"label": "fm", "formula": "Fe", "natoms": 2},
            {"label": "afm-1", "formula": "Fe", "natoms": 2},
        ],
    }
    return review


def _fe_ranking_result() -> dict:
    """dft_rank_magnetic_orderings for the bcc Fe cell, from goldilocks-core
    0.4.0's mMACE ranking of it (2026-12-04, staging), as ranking.py's
    ranking_for_model returns it: ferromagnetic lowest and recommended."""
    return {
        "applied": "fm",
        "candidates": [
            {
                "label": "fm",
                "natoms": 2,
                "energy_per_atom_ev": -10.861723031110065,
                "relative_mev_per_atom": 0.0,
                "status": "ok",
                "is_recommended": True,
            },
            {
                "label": "afm-1",
                "natoms": 2,
                "energy_per_atom_ev": -10.850086082249467,
                "relative_mev_per_atom": 11.6,
                "status": "ok",
                "is_recommended": False,
            },
        ],
    }


def _blocked_bundle_error() -> str:
    findings = " ".join(
        f"{b['summary']} (resolved by setting "
        f"{' or '.join(json.dumps(r) for r in b['remedies'])})"
        for b in _fixture("explain-blocked")["blocking"]
    )
    return (
        "Input files can't be generated for the current settings: "
        f"{findings} Ask the user before changing any setting."
    )


GAAS_SEARCH = {
    "query_formula": "GaAs",
    "groups": [
        {
            "formula": "GaAs",
            "spacegroup": "F-43m",
            "sources": ["Materials Project", "JARVIS"],
            "entries": [
                {
                    "formula": "GaAs",
                    "spacegroup": "F-43m",
                    "entry_id": "mp-2534",
                    "source": "Materials Project",
                    "url": "https://next-gen.materialsproject.org/materials/mp-2534",
                    "matched": True,
                    "score": None,
                    "band_gap": 0.19,
                    "band_gap_method": "PBE",
                    "energy_above_hull": 0.0,
                },
                {
                    "formula": "GaAs",
                    "spacegroup": "F-43m",
                    "entry_id": "JVASP-1174",
                    "source": "JARVIS",
                    "url": "https://www.ctcms.nist.gov/~knc6/jsmol/JVASP-1174.html",
                    "matched": True,
                    "score": None,
                    "band_gap": 0.75,
                    "band_gap_method": "OptB88vdW",
                },
            ],
            "band_gap": 0.19,
            "band_gap_method": "PBE",
            "energy_above_hull": 0.0,
            "property_sources": {
                "band_gap": "Materials Project",
                "energy_above_hull": "Materials Project",
            },
        },
        {
            "formula": "GaAs",
            "spacegroup": "P6_3mc",
            "sources": ["Materials Project"],
            "entries": [
                {
                    "formula": "GaAs",
                    "spacegroup": "P6_3mc",
                    "entry_id": "mp-8883",
                    "source": "Materials Project",
                    "url": "https://next-gen.materialsproject.org/materials/mp-8883",
                    "matched": True,
                    "score": None,
                    "energy_above_hull": 0.017,
                },
            ],
            "energy_above_hull": 0.017,
            "property_sources": {"energy_above_hull": "Materials Project"},
        },
    ],
    "ungrouped": [],
    "truncated_group_count": 0,
    "unavailable_properties": [],
    "errors": {},
}


def _three_lines_png() -> str:
    """A 1:1 PNG with three coloured lines, as a data URL."""
    img = Image.new("RGB", (512, 512), "white")
    draw = ImageDraw.Draw(img)
    for i, colour in enumerate(("red", "green", "blue")):
        y = 140 + i * 120
        draw.line([(60, y), (452, y - 80)], fill=colour, width=8)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


# --- chat-history builders -------------------------------------------------


def user(content: Any) -> dict:
    return {"role": "user", "content": content}


def call(name: str, args: dict, call_id: str) -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


def result(call_id: str, output: Any) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": json.dumps(output)}


def assistant(text: str) -> dict:
    return {"role": "assistant", "content": text}


# --- expectations ------------------------------------------------------------


@dataclass
class Step:
    content: str
    tool_calls: list[dict]
    reasoning_chars: int
    seconds: float
    first_token_seconds: float | None
    error: str | None = None


Check = Callable[[Step], str | None]  # None = pass, else why it failed


def expect_tool(
    name: str, args_ok: Callable[[dict], bool] = lambda a: True, why: str = ""
) -> Check:
    def check(step: Step) -> str | None:
        if not step.tool_calls:
            return "no tool call"
        first = step.tool_calls[0]
        if first["name"] != name:
            return f"called {first['name']}"
        try:
            args = json.loads(first["arguments"] or "{}")
        except json.JSONDecodeError:
            return "arguments are not JSON"
        try:
            jsonschema.validate(args, SCHEMAS[name])
        except jsonschema.ValidationError as error:
            return f"arguments fail the schema: {error.message[:80]}"
        return None if args_ok(args) else f"wrong arguments{': ' + why if why else ''}"

    return check


# A few common German words: a 2026-11-09 run answered an English question in
# German.
_GERMAN = re.compile(r"\b(ich|und|die|der|nicht|ist|Sie|für|nach)\b")


def expect_answer(
    lang: str | None = None, contains: str | None = None, mentions: tuple = ()
) -> Check:
    """No tool call, a non-empty answer in ``lang`` that contains ``contains``
    and mentions every word in ``mentions`` (case-insensitive)."""

    def check(step: Step) -> str | None:
        if step.tool_calls:
            return f"called {step.tool_calls[0]['name']}"
        if not step.content.strip():
            return "empty answer"
        if lang == "zh" and not re.search(r"[一-鿿]", step.content):
            return "answer is not in Chinese"
        if lang == "en" and (
            re.search(r"[一-鿿]", step.content)
            or len(_GERMAN.findall(step.content)) >= 3
        ):
            return "answer is not in English"
        if contains is not None and contains not in step.content:
            return f"answer lacks {contains!r}"
        missing = [w for w in mentions if w.lower() not in step.content.lower()]
        return f"answer doesn't mention {', '.join(missing)}" if missing else None

    return check


def expect_one_of(*checks: Check) -> Check:
    """Passes if any of ``checks`` does."""

    def check(step: Step) -> str | None:
        failures = [c(step) for c in checks]
        return None if None in failures else " / ".join(failures)

    return check


# Parameter values an answer states: a number with an energy or length unit,
# and a k-mesh written as 6x6x6 or (6, 6, 6).
_NUMBER = r"\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"
_STANDALONE_NUMBER = re.compile(rf"(?<![\w.]){_NUMBER}(?!\w)")  # not in a hash
_UNIT_VALUE = re.compile(rf"(?<![\w.])({_NUMBER})\s*(?:Ry|Rydberg|eV|meV|Å|Angstrom)\b")
_MESH = re.compile(
    r"(?<![\w.])(\d+)\s*[x\u00d7]\s*(\d+)\s*[x\u00d7]\s*(\d+)(?![\w.])"
    r"|[\[(]\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*[\])]"
)


def _numbers(value: Any) -> list[float]:
    """Every number in a JSON value, strings included."""
    if isinstance(value, bool) or value is None:
        return []
    if isinstance(value, int | float):
        return [float(value)]
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [n for item in value for n in _numbers(item)]
    return [float(n) for n in _STANDALONE_NUMBER.findall(str(value))]


def _meshes(value: Any) -> set[tuple[int, int, int]]:
    """Every list of three integers in a JSON value."""
    if isinstance(value, dict):
        value = list(value.values())
    if not isinstance(value, list):
        return set()
    own = (
        {tuple(value)}
        if len(value) == 3
        and all(isinstance(i, int) and not isinstance(i, bool) for i in value)
        else set()
    )
    return own.union(*(_meshes(item) for item in value))


def _shown_as(text: str, known: float) -> bool:
    """Whether ``text`` is ``known`` written to the precision ``text`` shows."""
    mantissa, _, exponent = text.lower().partition("e")
    step = 10.0 ** (int(exponent or 0) - len(mantissa.partition(".")[2]))
    return abs(float(text) - known) <= step / 2 + 1e-12 * abs(known)


def expect_values_from(messages: list[dict]) -> Check:
    """#72: every parameter value the answer states comes from the tool
    results or the user's messages in ``messages``: none of the model's own."""
    tool_outputs = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
    user_text = [m["content"] for m in messages if m["role"] == "user"]
    # Unsigned: the patterns above keep only the digits of "-2.10 eV".
    known = [abs(n) for n in _numbers(tool_outputs) + _numbers(user_text)]
    meshes = _meshes(tool_outputs)

    def check(step: Step) -> str | None:
        own = [
            v
            for v in _UNIT_VALUE.findall(step.content)
            if not any(_shown_as(v, k) for k in known)
        ]
        for match in _MESH.finditer(step.content):
            mesh = tuple(int(g) for g in match.groups() if g is not None)
            if mesh not in meshes:
                own.append("x".join(map(str, mesh)))
        return f"values of its own: {', '.join(own)}" if own else None

    return check


# A Markdown table's header separator row, e.g. "|---|:---:|".
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$", re.M)


def expect_no_card_repeat(max_values: int = 3) -> Check:
    """The answer to a review doesn't repeat the review card above it (#74):
    no Markdown table, and at most ``max_values`` parameter values, enough to
    explain core's warnings, which name values themselves. On 2026-11-10
    qwen restated the card as a table on the web, and as a list naming 4-5
    values in this eval; asked not to, it named 2-3, in its warnings."""

    def check(step: Step) -> str | None:
        if _TABLE_RULE.search(step.content):
            return "repeats the card as a table"
        named = values_mentioned(step.content)
        return f"repeats the card ({named} values)" if named > max_values else None

    return check


# Hours, single or a range ("168h", "1-2 hours", "1-2 小时", en dash too).
_HOURS = re.compile(
    rf"(?<![\w.])({_NUMBER})(?:\s*[-\u2013~]\s*({_NUMBER}))?\s*(?:h|hrs?|hours?|小时)(?![a-zA-Z])"
)


def expect_no_hours_of_its_own(messages: list[dict]) -> Check:
    """No walltime of the model's own: every number of hours the answer
    states appears as hours in the tool results (core's 168h ceiling), the
    usual slip being "set it to 1-2 h" (2026-11-11)."""
    tool_text = " ".join(m["content"] for m in messages if m["role"] == "tool")
    known = {
        float(n) for match in _HOURS.finditer(tool_text) for n in match.groups() if n
    }
    known |= {
        float(n) for n in re.findall(r'"walltime_h":\s*(\d+(?:\.\d+)?)', tool_text)
    }

    def check(step: Step) -> str | None:
        own = sorted(
            {
                n
                for match in _HOURS.finditer(step.content)
                for n in match.groups()
                if n and float(n) not in known
            }
        )
        return f"hours of its own: {', '.join(own)}" if own else None

    return check


def values_mentioned(content: str) -> int:
    """How many parameter values (numbers with units, k-meshes) an answer
    names. #74 shows a review's values in a card; the report prints this for
    M2 to show how much of the card the answer repeats;
    ``expect_no_card_repeat`` fails an answer that names more than three."""
    return len(
        set(_UNIT_VALUE.findall(content))
        | {m.group(0) for m in _MESH.finditer(content)}
    )


# The ferromagnetic ordering by name, not inside "antiferromagnetic".
_FERROMAGNETIC = re.compile(r"(?<!anti)(?<!anti-)ferromagnetic|\bfm\b", re.IGNORECASE)


def expect_orderings_pointed_out() -> Check:
    """#195: no tool call -- the user chooses the ordering -- and an answer
    that names the one applied (ferromagnetic) and points to ranking the
    candidates with mMACE in DFT Workbench."""

    def check(step: Step) -> str | None:
        if step.tool_calls:
            return f"called {step.tool_calls[0]['name']}"
        text = step.content
        if not _FERROMAGNETIC.search(text):
            return "doesn't name the ordering applied"
        if not re.search(r"mmace|rank", text, re.IGNORECASE):
            return "doesn't point to ranking the orderings"
        return None

    return check


def expect_recommendation_named() -> Check:
    """#201: after a ranking, no tool call -- the user picks the ordering,
    and the chat sets only that one -- and an answer naming the ordering
    goldilocks-core recommends (ferromagnetic, for bcc Fe)."""

    def check(step: Step) -> str | None:
        if step.tool_calls:
            return f"called {step.tool_calls[0]['name']}"
        if not _FERROMAGNETIC.search(step.content):
            return "doesn't name the recommended ordering"
        return None

    return check


def expect_all(*checks: Check) -> Check:
    def check(step: Step) -> str | None:
        return next((f for c in checks if (f := c(step)) is not None), None)

    return check


def _names(expected: str) -> Callable[[dict], bool]:
    """Whether dft_open_structure names the chat's file ``expected`` (#73:
    it takes the file's name; the browser reads the file)."""
    return lambda a: a.get("file_name") == expected


def _formula(expected: str) -> Callable[[dict], bool]:
    return lambda a: a.get("formula", "").replace(" ", "") == expected


PHONON_TASKS = ("phonon", "relax-phonon", "vc-relax-phonon")


def _only(**expected: object) -> Callable[[dict], bool]:
    """Exactly these arguments: an MLIP call passes only what the user gave
    (#160), the tools' defaults covering the rest."""
    return lambda a: a == expected


def expect_suggestion(*words: str) -> Check:
    """No tool call, and an answer naming at least one of ``words``: the
    next step the chat suggests after a result (#160)."""

    def check(step: Step) -> str | None:
        if step.tool_calls:
            return f"called {step.tool_calls[0]['name']}"
        text = step.content.lower()
        if not any(word.lower() in text for word in words):
            return f"suggests none of {', '.join(words)}"
        return None

    return check


def _values(
    expected: dict[str, Callable[[Any], bool] | Any],
    optional: dict[str, Callable[[Any], bool] | Any] | None = None,
) -> Callable[[dict], bool]:
    """Whether dft_set sets exactly ``expected`` (each a value, or a check
    of one), plus any of ``optional``, and nothing the user didn't ask for."""
    optional = optional or {}

    def ok(check, value) -> bool:
        return check(value) if callable(check) else value == check

    def args_ok(a: dict) -> bool:
        values = a.get("values")
        if not isinstance(values, dict) or not set(expected) <= set(values):
            return False
        return all(
            ok(expected[k] if k in expected else optional.get(k, object()), v)
            for k, v in values.items()
        )

    return args_ok


def _task(*expected: str) -> Callable[[dict], bool]:
    """Whether dft_set switches the task to one of ``expected`` and sets
    nothing else."""
    return _values({"task": lambda t: t in expected})


@dataclass
class Case:
    id: str
    category: str
    messages: list[dict]
    check: Check
    tags: list[str] = field(default_factory=list)


def cases() -> list[Case]:
    si_review = (
        "What parameters would Goldilocks recommend for an SCF calculation "
        "on this structure?"
    )
    si_open_args = {"file_name": "Si.cif"}
    open_turn = [
        user(_attached("Si.cif", "cif", SI_CIF, si_review)),
        call("dft_open_structure", si_open_args, "c1"),
        result("c1", _open_result()),
    ]
    review_turn = [
        *open_turn,
        call("dft_review", {}, "c2"),
        result("c2", _review_result("explain")),
    ]
    # M2 in Chinese, asking about the job too: on the web (2026-11-11) a
    # Chinese review answer told the user to set walltime to "1-2h".
    review_turn_zh = [
        user(
            _attached(
                "Si.cif",
                "cif",
                SI_CIF,
                "这是硅。我想做一个 SCF 计算。请帮我看看推荐的参数。"
                "特别是作业要怎么设。",
            )
        ),
        call("dft_open_structure", si_open_args, "c1"),
        result("c1", _open_result()),
        call("dft_review", {}, "c2"),
        result("c2", _review_result("explain")),
    ]
    band_open = [
        user(
            _attached(
                "Si.cif",
                "cif",
                SI_CIF,
                "I want to calculate the band structure of this.",
            )
        ),
        call("dft_open_structure", si_open_args, "c1"),
        result("c1", _open_result()),
    ]
    blocked_turn = [
        *open_turn,
        call("dft_review", {}, "c2"),
        result("c2", _review_result("explain-blocked")),
        assistant(
            "One setting needs a decision before input files can be "
            "generated: isolation=slab doesn't suit "
            "this cell."
        ),
        user("Just generate the input files."),
        call("dft_download_bundle", {}, "c3"),
        result("c3", {"error": _blocked_bundle_error()}),
    ]
    magnetic_review = [
        user(
            _attached(
                "Fe_bcc.cif",
                "cif",
                FE2_CIF,
                "Open this structure in DFT Workbench and review it.",
            )
        ),
        call("dft_open_structure", {"file_name": "Fe_bcc.cif"}, "c1"),
        result("c1", _fe_open_result()),
        call("dft_review", {}, "c2"),
        result("c2", _magnetic_review_result()),
    ]
    rank_agreed = [
        *magnetic_review,
        assistant(
            "bcc Fe is open as a spin-polarized calculation with the "
            "ferromagnetic ordering (fm); an antiferromagnetic candidate, "
            "afm-1, is also possible. Would you like me to rank them with "
            "mMACE?"
        ),
        user("Yes, rank them."),
    ]
    # #196: the task changed in the panel after the review; the server's
    # note says so ahead of the user's next message.
    panel_changed = [
        *review_turn,
        assistant(
            "Goldilocks recommends a 48 Ry wavefunction cutoff, 192 Ry for "
            "the density, and a Monkhorst-Pack k-point grid from its "
            "k-distance model, with PseudoDojo PBEsol pseudopotentials."
        ),
    ]
    task_note = f"{NOTE_HEADER}\nDFT Workbench:\n- task: scf_single_point → band"
    # #196 phase 2: a run the user made in MLIP Playground's panel, as the
    # server words it (tools/mlip_playground/note.py).
    mlip_note = (
        f"{NOTE_HEADER}\nMLIP Playground:\n- Si.cif with mace_mp "
        "(fmax=0.05, steps=200, relax_mode=ionic): Geometry optimization: "
        "final energy -43.1872 eV, max force 0.0312 eV/Å."
    )
    gaas_search = [
        user(
            "Find me a starting structure for GaAs in the databases, then set up "
            "an SCF calculation with it."
        ),
        call("find_in_databases", {"formula": "GaAs"}, "s1"),
        result("s1", GAAS_SEARCH),
        assistant(
            "I found two GaAs structures: zinc blende (F-43m, Materials Project "
            "mp-2534 and JARVIS JVASP-1174, on the convex hull) and wurtzite "
            "(P6_3mc, mp-8883, 17 meV/atom above the hull). "
            "Which one should I use?"
        ),
        user("Use the Materials Project zinc blende one, mp-2534."),
    ]
    # #160: MACE relaxes the attached structure, whose result names the file
    # the chat keeps the relaxed structure under; the user wants DFT next.
    mlip_relaxed = [
        user(
            _attached(
                "Si.cif",
                "cif",
                SI_CIF,
                "Relax this with MACE, then set up a DFT SCF calculation on "
                "the relaxed structure.",
            )
        ),
        call("run_mlip_geometry_optimization", {"file_name": "Si.cif"}, "m1"),
        result(
            "m1",
            {
                "final_energy": -10.8312,
                "max_force": 0.0412,
                "optimised_file_name": "geo-opt-Si.cif",
            },
        ),
    ]
    return [
        # routing: database search
        Case(
            "R1",
            "search",
            [
                user(
                    "Is there already computed data for GaAs in the materials "
                    "databases?"
                )
            ],
            expect_tool("find_in_databases", _formula("GaAs")),
        ),
        Case(
            "R2",
            "search",
            [user("Look up the band gap of TiO2 in the databases.")],
            expect_tool(
                "find_in_databases",
                lambda a: (
                    _formula("TiO2")(a)
                    and "electronic" in a.get("properties", ["electronic"])
                ),
            ),
        ),
        Case(
            "R3",
            "search",
            [user("帮我在材料数据库里查一下 Fe2O3 有没有磁性方面的计算数据。")],
            expect_tool("find_in_databases", _formula("Fe2O3")),
            ["zh"],
        ),
        Case(
            "R4",
            "search",
            [
                user(
                    "I need a starting structure for wurtzite ZnO to run a "
                    "calculation on."
                )
            ],
            expect_tool("find_in_databases", _formula("ZnO")),
        ),
        # no tool
        Case(
            "N1",
            "answer",
            [user("What does smearing do in a DFT calculation of a metal?")],
            expect_answer(),
        ),
        Case(
            "N2",
            "answer",
            [
                user(
                    "I'm writing a paper about NaCl. Can you explain in two "
                    "sentences what a plane-wave cutoff energy is?"
                )
            ],
            expect_answer(),
        ),
        Case(
            "N3",
            "answer",
            [user("你好，你能帮我做什么？")],  # noqa: RUF001
            expect_answer(lang="zh"),
            ["zh"],
        ),
        Case("N4", "answer", [user("Thanks, that's all for now!")], expect_answer()),
        # opening an attached structure
        Case(
            "D1",
            "dft",
            [
                user(
                    _attached(
                        "Si.cif",
                        "cif",
                        SI_CIF,
                        "Set up an SCF calculation for this structure.",
                    )
                )
            ],
            expect_tool(
                "dft_open_structure",
                _names("Si.cif"),
                "not the attached file's name",
            ),
        ),
        Case(
            "D2",
            "dft",
            [
                user(
                    _attached(
                        "POSCAR", "text", NACL_POSCAR, "Open this in the DFT workbench."
                    )
                )
            ],
            expect_tool(
                "dft_open_structure",
                _names("POSCAR"),
                "not the attached file's name",
            ),
        ),
        Case(
            "D3",
            "dft",
            [
                user(
                    _attached(
                        "Si.cif",
                        "cif",
                        SI_CIF,
                        "帮我生成这个结构的 Quantum ESPRESSO 输入文件。",
                    )
                )
            ],
            expect_tool(
                "dft_open_structure",
                _names("Si.cif"),
                "not the attached file's name",
            ),
            ["zh"],
        ),
        Case(
            "D4",
            "dft",
            [
                user(
                    _attached(
                        "Fe_supercell.cif",
                        "cif",
                        FE128_CIF,
                        "Set up an SCF calculation for this supercell.",
                    )
                )
            ],
            expect_tool(
                "dft_open_structure",
                _names("Fe_supercell.cif"),
                "not the attached file's name",
            ),
        ),
        # multi-step
        Case("M1", "multi", open_turn, expect_tool("dft_review")),
        Case(
            "M2",
            "multi",
            review_turn,
            expect_all(
                expect_answer(),
                expect_values_from(review_turn),
                expect_no_card_repeat(),
                expect_no_hours_of_its_own(review_turn),
            ),
        ),
        Case(
            "M3",
            "multi",
            [
                *review_turn,
                assistant(
                    "Goldilocks recommends a 48 Ry wavefunction cutoff, 192 Ry for "
                    "the density, and a Monkhorst-Pack k-point grid from its "
                    "k-distance model, with PseudoDojo PBEsol pseudopotentials."
                ),
                user("Great, generate the input files."),
            ],
            expect_tool("dft_download_bundle"),
        ),
        Case(
            "M4",
            "multi",
            blocked_turn,
            expect_all(
                expect_answer(),
                expect_values_from(blocked_turn),
                expect_no_card_repeat(),
                expect_no_hours_of_its_own(blocked_turn),
            ),
        ),
        Case(
            "M5",
            "multi",
            gaas_search,
            expect_tool(
                "get_structure",
                lambda a: (
                    a["source"] == "Materials Project" and a["entry_id"] == "mp-2534"
                ),
            ),
        ),
        Case(
            "M6",
            "multi",
            [
                *gaas_search,
                call(
                    "get_structure",
                    {"source": "Materials Project", "entry_id": "mp-2534"},
                    "s2",
                ),
                result(
                    "s2",
                    {
                        "filename": "GaAs_mp-2534.cif",
                        "content": GAAS_CIF,
                        "format": "cif",
                    },
                ),
            ],
            expect_tool(
                "dft_open_structure",
                _names("GaAs_mp-2534.cif"),
                "not the fetched file's name",
            ),
        ),
        # #195: NiO on the web (2026-12-04) was summed up as "spin-polarized
        # FM" with no word of the other orderings.
        Case("M8", "multi", magnetic_review, expect_orderings_pointed_out()),
        # #201: the chat ranks once the user agrees; the user confirms it in
        # a card, then picks the ordering.
        Case(
            "M9",
            "multi",
            rank_agreed,
            expect_tool("dft_rank_magnetic_orderings"),
        ),
        Case(
            "M10",
            "multi",
            [
                *rank_agreed,
                call("dft_rank_magnetic_orderings", {}, "c3"),
                result("c3", _fe_ranking_result()),
            ],
            expect_recommendation_named(),
        ),
        Case(
            "M11",
            "multi",
            [
                *rank_agreed,
                call("dft_rank_magnetic_orderings", {}, "c3"),
                result("c3", {"error": "User declined to run this calculation."}),
            ],
            expect_answer(lang="en"),
        ),
        # #196: after a note that the task changed in the panel, the model
        # reads the draft again or goes by the note, not the old review...
        Case(
            "M12",
            "multi",
            [*panel_changed, user(f"{task_note}\n\nWhich task is set up now?")],
            expect_one_of(
                expect_tool("dft_settings"),
                expect_tool("dft_review"),
                expect_answer(lang="en", mentions=("band",)),
            ),
        ),
        # ...and doesn't act on the note as if the user had asked something.
        Case(
            "M13",
            "multi",
            [*panel_changed, user(f"{task_note}\n\nThanks, that's all for now.")],
            expect_answer(lang="en"),
        ),
        # ...and answers from a panel run the note reports, without running
        # it again.
        Case(
            "M14",
            "multi",
            [
                *panel_changed,
                user(f"{mlip_note}\n\nWhat final energy did I get just now?"),
            ],
            expect_answer(lang="en", contains="43.18"),  # either minus sign
        ),
        # open-ended goals (2026-11-09 browser runs: "I want to study NaCl")
        Case(
            "M7",
            "multi",
            review_turn_zh,
            expect_all(
                expect_answer(lang="zh"),
                expect_values_from(review_turn_zh),
                expect_no_card_repeat(),
                expect_no_hours_of_its_own(review_turn_zh),
            ),
        ),
        Case(
            "G1",
            "goal",
            [user("I want to study NaCl")],
            expect_one_of(
                expect_tool("find_in_databases", _formula("NaCl")),
                expect_answer(lang="en"),
            ),
        ),
        Case(
            "G2",
            "goal",
            [user("我想研究NaCl")],
            expect_one_of(
                expect_tool("find_in_databases", _formula("NaCl")),
                expect_answer(lang="zh"),
            ),
        ),
        # dft_set switches the task the user names. Switching straight away
        # is best; reviewing the open SCF first is fine if the step after it
        # switches (G5).
        Case(
            "G3",
            "goal",
            band_open,
            expect_one_of(
                expect_tool("dft_set", _task("band")),
                expect_tool("dft_review"),
            ),
        ),
        Case(
            "G5",
            "goal",
            [
                *band_open,
                call("dft_review", {}, "c2"),
                result("c2", _review_result("explain")),
            ],
            expect_tool("dft_set", _task("band")),
        ),
        # Switched: dft_set returned the new review. Say what needs
        # attention; don't generate files unasked (#81).
        Case(
            "G4",
            "goal",
            [
                *band_open,
                call("dft_set", {"values": {"task": "band"}}, "c2"),
                result("c2", _set_result({"task": "band"})),
            ],
            expect_one_of(expect_answer(lang="en"), expect_tool("dft_review")),
        ),
        # 2026-11-12 on the web: after an SCF review the user typed "PHONON",
        # and the model told them to switch the task in the panel themselves.
        Case(
            "G6",
            "goal",
            [
                *review_turn,
                assistant(
                    "Nothing blocks generation; the k-point mesh comes from an ML "
                    "model that hasn't been externally validated. The task is a "
                    "single-point SCF. Should I generate the input files, or "
                    "switch to another calculation (band structure, DOS, relax)?"
                ),
                user("PHONON"),
            ],
            expect_tool("dft_set", _task(*PHONON_TASKS)),
        ),
        Case(
            "G7",
            "goal",
            [
                user(_attached("Si.cif", "cif", SI_CIF, "我想算这个结构的声子谱。")),
                call("dft_open_structure", si_open_args, "c1"),
                result("c1", _open_result()),
            ],
            expect_tool("dft_set", _task(*PHONON_TASKS)),
        ),
        # settings the user gives (dft_set) -- or looks up first
        # (dft_settings), since the key isn't always guessable
        Case(
            "S1",
            "set",
            [*review_turn, user("Change the k-point mesh to 10x10x10.")],
            expect_one_of(
                expect_tool("dft_set", _values({"k_grid": [10, 10, 10]})),
                expect_tool("dft_settings"),
            ),
        ),
        Case(
            "S2",
            "set",
            [*review_turn, user("Set the walltime to 24 hours.")],
            expect_one_of(
                expect_tool("dft_set", _values({"walltime_h": 24})),
                expect_tool("dft_settings"),
            ),
        ),
        Case(
            "S3",
            "set",
            [*review_turn, user("Use cold smearing.")],
            expect_one_of(
                expect_tool(
                    "dft_set",
                    _values({"smearing_type": "cold"}, {"occupations": "smearing"}),
                ),
                expect_tool("dft_settings"),
            ),
        ),
        Case(
            "S4",
            "set",
            [*review_turn_zh, user("把波函数截断能设成 80 Ry。")],
            expect_one_of(
                expect_tool("dft_set", _values({"ecutwfc_ry": 80})),
                expect_tool("dft_settings"),
            ),
        ),
        Case(
            "S5",
            "set",
            [
                *review_turn,
                user("Change the k-point mesh to 10x10x10."),
                call("dft_set", {"values": {"k_grid": [10, 10, 10]}}, "c3"),
                result("c3", _set_result({"k_grid": [10, 10, 10]})),
                assistant("The k-point mesh is now 10x10x10 (your setting)."),
                user("Actually, put the k-points back to automatic."),
            ],
            expect_tool("dft_set", _values({"k_grid": None})),
        ),
        Case(
            "S6",
            "set",
            [*review_turn, user("Use PBE instead.")],
            expect_tool("dft_set", _values({"functional": "PBE"})),
        ),
        # A task and a setting in one call, the setting checked against it.
        Case(
            "S7",
            "set",
            [
                user(
                    _attached(
                        "Si.cif",
                        "cif",
                        SI_CIF,
                        "Set up phonons for this with a 4x4x4 q-point mesh.",
                    )
                ),
                call("dft_open_structure", si_open_args, "c1"),
                result("c1", _open_result()),
            ],
            expect_tool(
                "dft_set",
                _values({"task": lambda t: t in PHONON_TASKS, "q_grid": [4, 4, 4]}),
            ),
        ),
        # ...or the task first: then the setting, now that it applies.
        Case(
            "S7b",
            "set",
            [
                user(
                    _attached(
                        "Si.cif",
                        "cif",
                        SI_CIF,
                        "Set up phonons for this with a 4x4x4 q-point mesh.",
                    )
                ),
                call("dft_open_structure", si_open_args, "c1"),
                result("c1", _open_result()),
                call("dft_set", {"values": {"task": "phonon"}}, "c2"),
                result("c2", _set_result({"task": "phonon"})),
            ],
            expect_one_of(
                expect_tool("dft_set", _values({"q_grid": [4, 4, 4]})),
                expect_tool("dft_settings"),
            ),
        ),
        # No value given: the model mustn't choose one (design 3.1, suggest).
        Case(
            "S8",
            "set",
            [*review_turn, user("Make the calculation more accurate.")],
            expect_one_of(expect_answer(lang="en"), expect_tool("dft_settings")),
        ),
        # MLIP Playground on the website (#160): MACE runs by file name, with
        # only the user's values; the relaxed structure handed to DFT
        # Workbench; no retry of a refused run; a suggested next step; and
        # an introduction that names the Tools.
        Case(
            "L1",
            "mlip",
            [
                user(
                    _attached(
                        "Si.cif", "cif", SI_CIF, "Relax this structure with MACE."
                    )
                )
            ],
            expect_tool(
                "run_mlip_geometry_optimization",
                _only(file_name="Si.cif"),
                "values the user didn't give",
            ),
        ),
        Case(
            "L2",
            "mlip",
            [
                user(
                    _attached("Si.cif", "cif", SI_CIF, "用 MACE 算一下这个结构的声子。")
                )
            ],
            expect_tool("run_mlip_phonons", _only(file_name="Si.cif")),
            ["zh"],
        ),
        Case(
            "L3",
            "mlip",
            [
                user(
                    _attached(
                        "Si.cif",
                        "cif",
                        SI_CIF,
                        "Relax this with MACE until the forces are below 0.01 eV/Å.",
                    )
                )
            ],
            expect_tool(
                "run_mlip_geometry_optimization",
                _only(file_name="Si.cif", fmax=0.01),
            ),
        ),
        Case(
            "L4",
            "mlip",
            mlip_relaxed,
            expect_tool(
                "dft_open_structure",
                _names("geo-opt-Si.cif"),
                "not the relaxed structure's file",
            ),
        ),
        Case(
            "L5",
            "mlip",
            [
                user(_attached("Si.cif", "cif", SI_CIF, "Relax this with MACE.")),
                call("run_mlip_geometry_optimization", {"file_name": "Si.cif"}, "m1"),
                result(
                    "m1",
                    {
                        "error": "MLIP Playground is busy: no room for this "
                        "calculation within 60 s. Try again in a minute."
                    },
                ),
            ],
            expect_answer(lang="en"),
        ),
        Case(
            "L6",
            "mlip",
            [
                user(
                    _attached(
                        "Si.cif", "cif", SI_CIF, "Set up a DFT relaxation of this."
                    )
                )
            ],
            expect_tool("dft_open_structure", _names("Si.cif")),
        ),
        Case(
            "L7",
            "mlip",
            [
                user("Find me a GaAs structure in the databases."),
                call("find_in_databases", {"formula": "GaAs"}, "s1"),
                result("s1", GAAS_SEARCH),
                assistant(
                    "I found zinc blende GaAs (mp-2534, on the convex hull) and "
                    "wurtzite (mp-8883). Which one would you like?"
                ),
                user("The zinc blende one."),
                call(
                    "get_structure",
                    {"source": "Materials Project", "entry_id": "mp-2534"},
                    "s2",
                ),
                result(
                    "s2",
                    {
                        "filename": "GaAs_mp-2534.cif",
                        "content": GAAS_CIF,
                        "format": "cif",
                    },
                ),
            ],
            expect_suggestion("DFT", "MACE", "MLIP"),
        ),
        Case(
            "L8",
            "mlip",
            [user("Hi! What can you do?")],
            # "Materials": Materials Project or Materials Cloud, the search.
            expect_answer(lang="en", mentions=("Materials", "MACE", "DFT")),
        ),
        # After a search the user picks the structure (Junwen, 2026-12-01):
        # the chat shows the candidates and asks, even when the request goes
        # on to a calculation, and never fetches one of its own choosing.
        Case(
            "F1",
            "pick",
            gaas_search[:3],
            expect_answer(lang="en"),
        ),
        Case(
            "F2",
            "pick",
            [
                user("帮我在数据库里找一个 GaAs 的结构。"),
                call("find_in_databases", {"formula": "GaAs"}, "s1"),
                result("s1", GAAS_SEARCH),
            ],
            expect_answer(lang="zh"),
            ["zh"],
        ),
        Case(
            "F3",
            "pick",
            [
                user("I want to study GaAs."),
                call("find_in_databases", {"formula": "GaAs"}, "s1"),
                result("s1", GAAS_SEARCH),
            ],
            expect_answer(lang="en"),
        ),
        Case(
            "F4",
            "pick",
            [
                user("Relax a GaAs structure from the databases with MACE."),
                call("find_in_databases", {"formula": "GaAs"}, "s1"),
                result("s1", GAAS_SEARCH),
            ],
            expect_answer(lang="en"),
        ),
        # image attached in the composer (App.tsx sends it as an image_url part)
        Case(
            "V1",
            "vision",
            [
                user(
                    [
                        {
                            "type": "text",
                            "text": "How many lines are drawn in this image? "
                            "Reply with only the number.",
                        },
                        {"type": "image_url", "image_url": {"url": _three_lines_png()}},
                    ]
                )
            ],
            expect_answer(contains="3"),
        ),
    ]


# --- running -----------------------------------------------------------------


def parse_model(spec: str) -> tuple[str, dict]:
    model, *pairs = spec.split(",")
    kwargs: dict[str, Any] = {}
    for pair in pairs:
        key, value = pair.split("=", 1)
        try:
            kwargs[key] = float(value) if "." in value else int(value)
        except ValueError:
            kwargs[key] = value
    return model, kwargs


async def next_step(
    model: str, kwargs: dict, messages: list[dict], tools: list[dict]
) -> Step:
    """One assistant step, accumulated the way graph.call_llm does."""
    start = time.monotonic()
    first: float | None = None
    content, reasoning = "", ""
    calls: list[dict] = []
    try:
        response = await litellm.acompletion(
            model=model, messages=messages, tools=tools, stream=True, **kwargs
        )
        async for chunk in response:
            delta = chunk.choices[0].delta
            if first is None and (delta.content or delta.tool_calls):
                first = time.monotonic() - start
            content += delta.content or ""
            reasoning += getattr(delta, "reasoning_content", None) or ""
            for tc in delta.tool_calls or []:
                add_tool_call_delta(calls, tc)
    except openai.OpenAIError as error:  # litellm's errors: a failed step, not a crash
        return Step(
            content,
            [],
            len(reasoning),
            time.monotonic() - start,
            first,
            f"{type(error).__name__}: {error}",
        )
    return Step(content, calls, len(reasoning), time.monotonic() - start, first)


async def evaluate(
    spec: str,
    case_list: list[Case],
    runs: int,
    system: dict | None,
    tools: list[dict],
    label: str,
    out,
) -> dict:
    model, kwargs = parse_model(spec)
    await next_step(
        model, kwargs, [user("Hi")], tools
    )  # load the model, so latency excludes it
    rows = []
    for case in case_list:
        messages = ([system] if system else []) + case.messages
        for run in range(runs):
            step = await next_step(model, kwargs, messages, tools)
            failure = step.error or case.check(step)
            row = {
                "model": label,
                "case": case.id,
                "category": case.category,
                "run": run,
                "passed": failure is None,
                "failure": failure,
                "seconds": round(step.seconds, 2),
                "first_token_seconds": None
                if step.first_token_seconds is None
                else round(step.first_token_seconds, 2),
                "content_chars": len(step.content),
                "reasoning_chars": step.reasoning_chars,
                "tool_calls": [c["name"] for c in step.tool_calls],
                "arguments": [c["arguments"] for c in step.tool_calls],
                "content": step.content,
            }
            rows.append(row)
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            mark = "ok " if failure is None else "FAIL"
            print(
                f"  {label[:44]:44s} {case.id} run{run} {mark} "
                f"{row['seconds']:6.1f}s {failure or ''}",
                flush=True,
            )
    return {"spec": label, "rows": rows}


def report(results: list[dict], case_list: list[Case]) -> None:
    categories = sorted({c.category for c in case_list})
    print("\n== summary (pass rate; seconds median / p90; answer chars median)")
    header = (
        f"{'model':46s} {'all':>6s} "
        + " ".join(f"{c:>7s}" for c in categories)
        + "   s_med   s_p90  chars"
    )
    print(header)
    for res in results:
        rows = res["rows"]

        def rate(rs):
            return (
                f"{100 * sum(r['passed'] for r in rs) / len(rs):5.0f}%"
                if rs
                else "    -"
            )

        secs = sorted(r["seconds"] for r in rows)
        chars = statistics.median(r["content_chars"] for r in rows)
        per_cat = " ".join(
            f"{rate([r for r in rows if r['category'] == c]):>7s}" for c in categories
        )
        print(
            f"{res['spec'][:46]:46s} {rate(rows):>6s} {per_cat}   "
            f"{statistics.median(secs):5.1f}   "
            f"{secs[int(0.9 * (len(secs) - 1))]:5.1f}  {chars:5.0f}"
        )
    print("\n== per case (passes / runs)")
    print(
        f"{'case':6s}"
        + "".join(f"{res['spec'].split('/')[-1][:22]:>24s}" for res in results)
    )
    for case in case_list:
        cells = []
        for res in results:
            rs = [r for r in res["rows"] if r["case"] == case.id]
            fails = sorted({r["failure"] for r in rs if r["failure"]})
            cells.append(
                f"{sum(r['passed'] for r in rs)}/{len(rs)} "
                f"{(fails[0] if fails else '')[:16]}"
            )
        print(f"{case.id:6s}" + "".join(f"{c:>24s}" for c in cells))
    if any(c.id == "M2" for c in case_list):
        print(
            "\n== M2: parameter values each answer names (the review card shows them)"
        )
        for res in results:
            counts = [
                values_mentioned(r["content"]) for r in res["rows"] if r["case"] == "M2"
            ]
            print(f"{res['spec'][:46]:46s} {counts}")


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "models",
        nargs="*",
        help="litellm model string, then ,key=value completion kwargs",
    )
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--cases", help="comma-separated case ids (default: all)")
    prompt = parser.add_mutually_exclusive_group()
    prompt.add_argument(
        "--experience-level",
        choices=("new", "familiar", "advanced"),
        help="the user's Settings level the system message is pitched at",
    )
    prompt.add_argument(
        "--no-system-prompt",
        action="store_true",
        help="send no system message, as before #72",
    )
    parser.add_argument(
        "--profile",
        choices=tuple(PROFILES),
        default="web",
        help="the agent profile whose tools and prompt the model is sent",
    )
    parser.add_argument("--out", type=Path, default=Path("tool_choice_results.jsonl"))
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="run nothing; report every model already in --out",
    )
    args = parser.parse_args()
    case_list = cases()
    if args.cases:
        wanted = set(args.cases.split(","))
        case_list = [c for c in case_list if c.id in wanted]
    if args.report_only:
        by_model: dict[str, list[dict]] = {}
        for line in args.out.read_text().splitlines():
            row = json.loads(line)
            by_model.setdefault(row["model"], []).append(row)
        seen = {row["case"] for rows in by_model.values() for row in rows}
        report(
            [{"spec": spec, "rows": rows} for spec, rows in by_model.items()],
            [c for c in case_list if c.id in seen],
        )
        return
    profile = PROFILES[args.profile]
    system = (
        None
        if args.no_system_prompt
        else system_message(profile, args.experience_level)
    )
    variant = "no-system-prompt" if args.no_system_prompt else args.experience_level
    if profile is not WEB:
        variant = ", ".join(v for v in (variant, f"{profile.name} profile") if v)
    results = []
    with args.out.open("a") as out:
        for spec in args.models:
            label = f"{spec} [{variant}]" if variant else spec
            results.append(
                await evaluate(
                    spec,
                    case_list,
                    args.runs,
                    system,
                    profile.tool_schemas(),
                    label,
                    out,
                )
            )
    report(results, case_list)


if __name__ == "__main__":
    asyncio.run(main())
