"""Find in Databases' part of the note that tells the chat model what the
user did in the Tools since its last turn (#196, `tools/note.py`): a search
made in the panel, which the model otherwise learns of only through ✦. A
structure the user imports goes to the model attached to their next
message, so it isn't noted."""

from __future__ import annotations

from goldilocks_agent.tools.structure_search.models import GroupedSearchResult


def search_line(result: GroupedSearchResult, properties: list[str] | None) -> str:
    """One search: the formula and property filters, each distinct
    structure found (formula, space group, databases), and the databases
    that failed."""
    asked = f"searched for {result.query_formula}"
    if properties:
        asked += f" (properties: {', '.join(properties)})"
    found = [
        f"{group.formula} {group.spacegroup or '(space group unknown)'} "
        f"({', '.join(group.sources)})"
        for group in result.groups
    ]
    parts = [f"{asked}: " + ("; ".join(found) if found else "no structures found")]
    if result.truncated_group_count:
        parts.append(f"{result.truncated_group_count} more not shown")
    if result.ungrouped:
        parts.append(f"{len(result.ungrouped)} entries with no space group")
    if result.errors:
        parts.append("failed: " + ", ".join(sorted(result.errors)))
    return ", ".join(parts)
