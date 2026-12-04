"""DFT Workbench's part of the note that tells the chat model what the user
changed in the Tools since its last turn (#196, `tools/note.py`).

The chat's draft (`dft_drafts`) also changes in the panel, where the model
doesn't see it. Each chat keeps the form of the draft the model last saw
(`dft_drafts_seen`), recorded when a turn's note is taken and when a chat
tool saves the draft: `dft_open_structure` and `dft_set` return the draft's
calculation, so the model has seen it then. A panel edit made after that,
between turns or while a reply streams, goes in the next turn's note.

What the panel does besides editing the draft reaches the note as events
(`tool_note_events`): a download (the panel's own Download, which reuses
the preview it already fetched, so only the browser sees it) and an mMACE
ranking (seen by the server's proxy to core).
"""

from __future__ import annotations

import json

from goldilocks_agent.dft_draft import StructureInput, structure_key
from goldilocks_agent.tools.dft_workbench import ranking

_FIELDS = (("code", "code"), ("task", "task"), ("hpc", "HPC profile"))


def seen_form(draft: dict) -> dict:
    """The fields of a draft (a `dft_drafts` row, or a `DftDraft` dumped)
    that the note compares, with the structure as its name and
    `structure_key`, not its file."""
    structure = draft.get("structure")
    return {
        "vocabulary": draft.get("vocabulary"),
        "structure": None
        if structure is None
        else {
            "name": structure["structure_name"],
            "key": structure_key(StructureInput(**structure)),
        },
        "code": draft["code"],
        "task": draft["task"],
        "hpc": draft.get("hpc"),
        "overrides": dict(draft.get("overrides") or {}),
    }


def _value(value: object) -> str:
    return "none" if value is None else str(value)


def _override(value: object) -> str:
    return "automatic" if value is None else json.dumps(value)


def changes(seen: dict | None, current: dict) -> list[str]:
    """What changed from the draft the model last saw (`seen`, None if it
    has seen none) to `current`, one line each; both are `seen_form`s.
    Values are as the draft holds them, and an override taken away reads
    "automatic". Against no draft, or one from another core vocabulary,
    whose overrides meant something else, each field is listed with its
    value."""
    if seen is not None and seen["vocabulary"] != current["vocabulary"]:
        seen = None
    lines = []
    before = seen["structure"] if seen else None
    after = current["structure"]
    if after is None and before is not None:
        lines.append(f"closed {before['name']}")
    elif after is not None and before is None:
        lines.append(f"opened {after['name']}")
    elif after is not None and after["key"] != before["key"]:
        lines.append(
            f"opened {after['name']} (was {before['name']})"
            if after["name"] != before["name"]
            else f"opened another {after['name']}, with different contents"
        )
    for field, label in _FIELDS:
        if seen is None:
            lines.append(f"{label}: {_value(current[field])}")
        elif seen[field] != current[field]:
            lines.append(f"{label}: {_value(seen[field])} → {_value(current[field])}")
    old = seen["overrides"] if seen else {}
    new = current["overrides"]
    for key in sorted(old.keys() | new.keys()):
        if seen is None:
            lines.append(f"{key}: {_override(new[key])}")
        elif old.get(key) != new.get(key):
            was, now = _override(old.get(key)), _override(new.get(key))
            lines.append(f"{key}: {was} → {now}")
    return lines


def download_line(filename: str) -> str:
    """A file the user downloaded from the panel."""
    return f"downloaded {filename}"


def ranking_line(report: dict, structure_name: str | None) -> str:
    """An mMACE ranking the panel ran: each candidate, lowest energy first,
    how far above the lowest it is, and goldilocks-core's recommendation."""

    def candidate(row: dict) -> str:
        relative = row["relative_mev_per_atom"]
        if relative is None:
            energy = row["status"] if row["status"] not in (None, "ok") else "no energy"
        else:
            energy = "lowest" if relative == 0 else f"+{relative} meV/atom"
        return f"{row['label']} {energy}" + (
            ", recommended" if row["is_recommended"] else ""
        )

    rows = ranking.ranking_for_model(None, report)["candidates"]
    ranked = f" of {structure_name}" if structure_name else ""
    return f"ranked the magnetic orderings{ranked} with mMACE: " + "; ".join(
        candidate(row) for row in rows
    )
