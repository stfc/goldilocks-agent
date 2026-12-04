"""MLIP Playground's part of the note that tells the chat model what the
user did in the Tools since its last turn (#196, `tools/note.py`): a run
started from the panel, which the model otherwise learns of only if the
user clicks Discuss. A run the chat started is in the model's own tool
result, so it is never noted."""

from __future__ import annotations


def run_line(structure: str, arch: str, settings: dict, summary: str) -> str:
    """One run: the structure (for NEB, both end points), the model, the
    settings the panel sent, and the run's own summary."""
    given = ", ".join(f"{key}={value}" for key, value in settings.items())
    return (
        f"{structure} with {arch}" + (f" ({given})" if given else "") + f": {summary}"
    )
