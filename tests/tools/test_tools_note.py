"""The note telling the chat model what the user changed in the Tools since
its last turn (#196): what it says about a DFT Workbench draft, when there
is one, and where it goes in the user's message."""

from __future__ import annotations

import asyncio

from goldilocks_agent import store
from goldilocks_agent.tools import note
from goldilocks_agent.tools.dft_workbench.note import changes, seen_form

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
