"""Describe what changed in the checked documents, not what the decisions requested."""

from typing import Any

from app.core.authoring.graph_edit.changes import ABSENT, diff_documents


def _preview_delta(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    def without_transitions(document: dict[str, Any]) -> dict[str, Any]:
        return {**document, "adventure": {k: v for k, v in document["adventure"].items() if k != "transitions"}}

    old_edges = before["adventure"]["transitions"]
    new_edges = after["adventure"]["transitions"]
    old_by_id = {edge["id"]: edge for edge in old_edges}
    new_by_id = {edge["id"]: edge for edge in new_edges}
    unique_edges = len(old_by_id) == len(old_edges) and len(new_by_id) == len(new_edges)
    # Keep object identity for edge removals so shifts do not look like unrelated rewrites.
    changes = (
        diff_documents(without_transitions(before), without_transitions(after))
        if unique_edges else diff_documents(before, after)
    )
    result = [
        {
            "path": change.path, "kind": change.kind, "entity_id": None,
            "before": None if change.baseline_value is ABSENT else change.baseline_value,
            "after": None if change.author_value is ABSENT else change.author_value,
        }
        for change in changes
    ]
    if unique_edges:
        for transition_id in dict.fromkeys([*old_by_id, *new_by_id]):
            old = old_by_id.get(transition_id)
            new = new_by_id.get(transition_id)
            if old != new:
                result.append({
                    "path": f"adventure.transitions[id={transition_id}]",
                    "kind": "added" if old is None else "removed" if new is None else "changed",
                    "entity_id": transition_id, "before": old, "after": new,
                })
    return result


def preview_delta(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Compute structural delta entries between two adventure documents."""
    return _preview_delta(before, after)


def build_preview(
    before: dict[str, Any], author: dict[str, Any], candidate: dict[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    return {
        "author": _preview_delta(before, author),
        "links": _preview_delta(author, candidate),
        "total": _preview_delta(before, candidate),
    }
