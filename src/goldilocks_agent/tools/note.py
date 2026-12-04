"""The note that tells the chat model what the user did in the Tools'
panels since its last turn (#196, design doc 12.5).

The server builds it at the start of a turn from state it keeps, not with a
model, and puts it ahead of the user's text in the user message's content:
it then stays in the chat's history, and no chat template meets a system
message mid-history. The message keeps the user's own text as its
`display` and the note as `tools_note`, which the chat shows on the
message, so the user sees what the model was told.

It lists what changed in DFT Workbench's draft (`dft_workbench/note.py`),
then the events each panel recorded (`tool_note_events`): MLIP Playground's
runs, Find in Databases' searches, DFT Workbench's downloads and mMACE
rankings. What the chat's own tools did is in the model's tool results, so
it is never noted.
"""

from __future__ import annotations

import aiosqlite

from goldilocks_agent import store
from goldilocks_agent.tools.dft_workbench import note as dft_note

HEADER = (
    "[A note from goldilocks-agent, not part of the user's message: since "
    "your last turn, the user did the following in the Tools' panels.]"
)

# The most panel events one note lists, newest kept: a note goes into the
# model's context, however many times the user clicked meanwhile.
MAX_EVENTS = 20

# The Tools a note can name, in the order it names them, with the names the
# user sees.
TOOL_NAMES = {
    "dft_workbench": "DFT Workbench",
    "mlip_playground": "MLIP Playground",
    "structure_search": "Find in Databases",
}


async def _draft_changes(db: aiosqlite.Connection, thread_id: str) -> list[str]:
    """What changed in the chat's draft since the model last saw it; records
    the draft as seen."""
    row = await store.get_dft_draft(db, thread_id)
    if row is None:
        return []
    current = dft_note.seen_form(row)
    seen = await store.get_dft_draft_seen(db, thread_id)
    if seen == current:
        return []
    await store.put_dft_draft_seen(db, thread_id, current)
    return dft_note.changes(seen, current)


async def take(db: aiosqlite.Connection, thread_id: str) -> str | None:
    """The note for `thread_id`'s next turn, or None if the user did
    nothing in the panels. Records what it notes as seen by the model. Of
    the panel events, it lists the newest `MAX_EVENTS` and says how many
    earlier ones it left out."""
    sections: dict[str, list[str]] = {tool: [] for tool in TOOL_NAMES}
    sections["dft_workbench"] += await _draft_changes(db, thread_id)
    events = await store.take_tool_note_events(db, thread_id)
    for tool, line in events[-MAX_EVENTS:]:
        sections[tool].append(line)
    if not any(sections.values()):
        return None
    lines = [HEADER]
    for tool, entries in sections.items():
        if entries:
            lines += [f"{TOOL_NAMES[tool]}:", *(f"- {entry}" for entry in entries)]
    left_out = len(events) - MAX_EVENTS
    if left_out > 0:
        lines.append(f"({left_out} earlier actions in the panels not listed)")
    return "\n".join(lines)


def with_note(message: dict, note: str) -> dict:
    """`message`, a user message as /api/chat takes it, with `note` ahead of
    its text in `content`, and the bubble's text (its `display`, else its
    text) and the note kept beside it. Neither of those reaches the model."""
    content = message["content"]
    display = message.get("display")
    if isinstance(content, str):
        display = display or content
        content = f"{note}\n\n{content}"
    else:
        index = next(
            (i for i, part in enumerate(content) if part.get("type") == "text"), None
        )
        if index is None:
            content = [{"type": "text", "text": note}, *content]
        else:
            text = content[index]["text"]
            display = display or text
            content = [
                *content[:index],
                {**content[index], "text": f"{note}\n\n{text}"},
                *content[index + 1 :],
            ]
    return {
        **message,
        "content": content,
        **({"display": display} if display else {}),
        "tools_note": note,
    }
