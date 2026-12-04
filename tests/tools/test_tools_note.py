"""The note telling the chat model what the user changed in the Tools since
its last turn (#196): what it says about a DFT Workbench draft, when there
is one, and where it goes in the user's message."""

from __future__ import annotations

import asyncio

from goldilocks_agent import store
from goldilocks_agent.tools import note
from goldilocks_agent.tools.dft_workbench.note import (
    changes,
    ranking_line,
    seen_form,
)
from goldilocks_agent.tools.mlip_playground.note import run_line
from goldilocks_agent.tools.structure_search.models import (
    CandidateGroup,
    GroupedSearchResult,
)
from goldilocks_agent.tools.structure_search.note import search_line

SI = {"structure_content": "data_Si\n", "structure_name": "Si.cif"}


def _draft(**fields) -> dict:
    return {
        "vocabulary": "6",
        "structure": SI,
        "code": "quantum_espresso",
        "task": "scf_single_point",
        "hpc": None,
        "overrides": {},
        **fields,
    }


def _changes(seen: dict | None, current: dict) -> list[str]:
    return changes(None if seen is None else seen_form(seen), seen_form(current))


def test_a_draft_the_model_hasnt_seen_is_listed_in_full() -> None:
    assert _changes(None, _draft(overrides={"ecutwfc_ry": 60})) == [
        "opened Si.cif",
        "code: quantum_espresso",
        "task: scf_single_point",
        "HPC profile: none",
        "ecutwfc_ry: 60",
    ]


def test_each_change_reads_old_to_new() -> None:
    seen = _draft(overrides={"ecutwfc_ry": 60, "functional": "PBE"})
    current = _draft(
        task="band",
        hpc="scarf",
        overrides={"functional": "PBEsol", "k_spacing": 0.2},
    )
    assert _changes(seen, current) == [
        "task: scf_single_point → band",
        "HPC profile: none → scarf",
        "ecutwfc_ry: 60 → automatic",
        'functional: "PBE" → "PBEsol"',
        "k_spacing: automatic → 0.2",
    ]


def test_another_structure_is_named_with_the_one_it_replaced() -> None:
    nio = {"structure_content": "data_NiO\n", "structure_name": "NiO.cif"}
    edited = {**SI, "structure_content": "data_Si\n# edited\n"}
    assert _changes(_draft(), _draft(structure=nio)) == ["opened NiO.cif (was Si.cif)"]
    assert _changes(_draft(), _draft(structure=edited)) == [
        "opened another Si.cif, with different contents"
    ]


def test_a_draft_from_another_core_vocabulary_is_listed_in_full() -> None:
    assert _changes(_draft(vocabulary="5"), _draft()) == _changes(None, _draft())


def test_the_note_goes_ahead_of_the_users_text_which_the_bubble_keeps() -> None:
    sent = {"role": "user", "content": "What is set?"}
    assert note.with_note(sent, "NOTE") == {
        "role": "user",
        "content": "NOTE\n\nWhat is set?",
        "display": "What is set?",
        "tools_note": "NOTE",
    }
    attached = {
        **sent,
        "content": "Open it.\n\n[Attached file: Si.cif]",
        "display": "Open it.",
    }
    assert note.with_note(attached, "NOTE")["display"] == "Open it."
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}
    pictured = {
        "role": "user",
        "content": [{"type": "text", "text": "What is it?"}, image],
    }
    assert note.with_note(pictured, "NOTE") == {
        "role": "user",
        "content": [{"type": "text", "text": "NOTE\n\nWhat is it?"}, image],
        "display": "What is it?",
        "tools_note": "NOTE",
    }


def test_a_note_is_taken_once_per_change(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "goldilocks.db")

    async def scenario():
        async with store.open_store() as db:
            notes = [await note.take(db, "t")]
            await store.put_dft_draft(db, "t", _draft(), 0)
            notes.append(await note.take(db, "t"))
            notes.append(await note.take(db, "t"))
            await store.put_dft_draft(db, "t", _draft(task="band"), 1)
            notes.append(await note.take(db, "t"))
            await store.delete_dft_draft(db, "t")
            return notes, await store.get_dft_draft_seen(db, "t")

    (before, first, again, changed), seen = asyncio.run(scenario())
    assert before is None and again is None
    assert first.startswith(note.HEADER + "\nDFT Workbench:\n- opened Si.cif\n")
    assert changed == f"{note.HEADER}\nDFT Workbench:\n- task: scf_single_point → band"
    assert seen is None


def test_a_panel_run_names_its_structure_model_and_settings() -> None:
    assert run_line(
        "a.cif → b.cif", "mace_mp", {"n_images": 7}, "NEB barrier: 0.4 eV."
    ) == ("a.cif → b.cif with mace_mp (n_images=7): NEB barrier: 0.4 eV.")
    assert run_line("Si.cif", "mace_mp", {}, "Single-point energy: -5 eV.") == (
        "Si.cif with mace_mp: Single-point energy: -5 eV."
    )


def test_a_panel_search_names_what_it_found_and_what_it_didnt_show() -> None:
    group = CandidateGroup(formula="Si", spacegroup=None, sources=["NOMAD"], entries=[])
    result = GroupedSearchResult(
        query_formula="Si",
        groups=[group],
        ungrouped=[],
        truncated_group_count=4,
        errors={},
    )
    assert search_line(result, ["band_gap"]) == (
        "searched for Si (properties: band_gap): "
        "Si (space group unknown) (NOMAD), 4 more not shown"
    )
    empty = result.model_copy(update={"groups": [], "truncated_group_count": 0})
    assert search_line(empty, None) == "searched for Si: no structures found"


def test_a_panel_ranking_says_why_a_candidate_has_no_energy() -> None:
    report = {
        "candidates": [
            {"label": "afm-1", "energy_per_atom_ev": None, "status": "failed"},
            {"label": "fm", "energy_per_atom_ev": -8.2, "is_recommended": True},
        ]
    }
    assert ranking_line(report, "Fe.cif") == (
        "ranked the magnetic orderings of Fe.cif with mMACE: "
        "fm lowest, recommended; afm-1 failed"
    )


def test_a_note_lists_the_newest_panel_events(tmp_path, monkeypatch) -> None:
    """However many times the user clicked, the note stays short."""
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "goldilocks.db")

    async def scenario():
        async with store.open_store() as db:
            for i in range(note.MAX_EVENTS + 3):
                await store.add_tool_note_event(db, "t", "dft_workbench", f"d{i}")
            return await note.take(db, "t")

    lines = asyncio.run(scenario()).splitlines()
    assert lines[2] == "- d3"  # d0..d2 left out
    assert lines[-2] == f"- d{note.MAX_EVENTS + 2}"
    assert lines[-1] == "(3 earlier actions in the panels not listed)"
