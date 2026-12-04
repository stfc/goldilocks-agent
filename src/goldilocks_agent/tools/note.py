"""The note that tells the chat model what the user changed in the Tools
since its last turn (#196, design doc 12.5).

The server builds it at the start of a turn from state it keeps, not with a
model, and puts it ahead of the user's text in the user message's content:
it then stays in the chat's history, and no chat template meets a system
message mid-history. The message keeps the user's own text as its
`display` and the note as `tools_note`, which the chat shows on the
message, so the user sees what the model was told. Phase 1 covers DFT
Workbench (`dft_workbench/note.py`).
"""

from __future__ import annotations

import aiosqlite

from goldilocks_agent import store
from goldilocks_agent.tools.dft_workbench import note as dft_note

HEADER = (
    "[A note from goldilocks-agent, not part of the user's message: since "
    "your last turn, the user changed the following in the Tools' panels.]"
)


async def take(db: aiosqlite.Connection, thread_id: str) -> str | None:
    """The note for `thread_id`'s next turn, or None if nothing changed.
    Records the Tools as the note leaves them, which is what the model has
    then seen."""
    row = await store.get_dft_draft(db, thread_id)
    if row is None:
        return None
    current = dft_note.seen_form(row)
    seen = await store.get_dft_draft_seen(db, thread_id)
    if seen == current:
        return None
    lines = dft_note.changes(seen, current)
    await store.put_dft_draft_seen(db, thread_id, current)
    if not lines:
        return None
    return "\n".join([HEADER, "DFT Workbench:", *(f"- {line}" for line in lines)])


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
