"""Apply compiled graph operations to a private copy; never write a revision."""

import copy
from typing import Any

from app.core.authoring.graph_edit.operations import (
    AddEnding,
    AddTransition,
    AppendNpcLine,
    GraphOperation,
    RebindClueSource,
    RebindRouteStep,
    RebindTransition,
    RemoveTransition,
    SetApproachField,
    SetNodeField,
    SetNpcLine,
)


def _find_unique_node(adventure: dict[str, Any], node_id: str) -> dict[str, Any]:
    matches = [
        node
        for turn in adventure.get("turns") or []
        for node in (turn.get("nodes") or [])
        if isinstance(node, dict) and node.get("id") == node_id
    ]
    if len(matches) != 1:
        raise ValueError(f"Узел «{node_id}» не найден однозначно")
    return matches[0]


def execute_operations(author_document: dict[str, Any], operations: list[GraphOperation]) -> dict[str, Any]:
    candidate = copy.deepcopy(author_document)
    adventure = candidate["adventure"]
    turns = {turn["number"]: turn for turn in adventure["turns"]}
    transition_edits = {
        op.transition_id: op for op in operations if isinstance(op, RebindTransition | RemoveTransition)
    }
    kept_transitions = []
    for transition in adventure["transitions"]:
        edit = transition_edits.get(transition["id"])
        if isinstance(edit, RemoveTransition):
            continue
        if isinstance(edit, RebindTransition):
            transition.update(
                to_node_id=edit.to_node_id,
                trigger={"kind": "approach", "approach_id": edit.approach_id, "outcome": edit.outcome},
            )
        kept_transitions.append(transition)
    adventure["transitions"] = kept_transitions
    for operation in operations:
        if isinstance(operation, AddEnding):
            target = operation.target
            turns[operation.turn]["nodes"].append({
                "id": target.node_id,
                "kind": "ending",
                "title": target.title,
                "description": target.description,
                **({"branch_id": target.branch_id} if target.branch_id is not None else {}),
            })
        elif isinstance(operation, AddTransition):
            adventure["transitions"].append({
                "id": operation.transition_id,
                "from_node_id": operation.from_node_id,
                "to_node_id": operation.to_node_id,
                "trigger": {"kind": "approach", "approach_id": operation.approach_id, "outcome": operation.outcome},
            })
        elif isinstance(operation, RebindRouteStep):
            task = next(t for t in adventure["tasks"] if t["id"] == operation.task_id)
            route = next(r for r in task["routes"] if r["id"] == operation.route_id)
            _replace_action_reference(route["steps"], operation)
        elif isinstance(operation, RebindClueSource):
            clue = next(c for c in adventure["clues"] if c["id"] == operation.clue_id)
            _replace_action_reference(clue["sources"], operation)
            if operation.add_effect:
                scene = next(
                    n for turn in adventure["turns"] for n in turn["nodes"]
                    if n["id"] == operation.expected.node_id
                )
                approach = next(a for a in scene["approaches"] if a["id"] == operation.approach_id)
                approach.setdefault(operation.effect_field, []).append({
                    "kind": "reveal_clue", "target_id": operation.clue_id,
                })
        elif isinstance(operation, SetNodeField):
            node = _find_unique_node(adventure, operation.node_id)
            if operation.field == "author_notes" and not operation.value.strip():
                node.pop("author_notes", None)
            else:
                node[operation.field] = operation.value
        elif isinstance(operation, SetNpcLine):
            node = _find_unique_node(adventure, operation.node_id)
            npc_lines = node.setdefault("npc_lines", [])
            if operation.line_index is not None:
                if operation.line_index < 0 or operation.line_index >= len(npc_lines):
                    raise ValueError(f"Индекс реплики {operation.line_index} вне границ узла «{operation.node_id}»")
                if npc_lines[operation.line_index].get("npc_id") != operation.npc_id:
                    raise ValueError(f"Реплика {operation.line_index} не принадлежит NPC «{operation.npc_id}»")
                npc_lines[operation.line_index]["text"] = operation.text
            else:
                existing = next((line for line in npc_lines if line.get("npc_id") == operation.npc_id), None)
                if existing is not None:
                    existing["text"] = operation.text
                else:
                    npc_lines.append({"npc_id": operation.npc_id, "text": operation.text})
        elif isinstance(operation, AppendNpcLine):
            node = _find_unique_node(adventure, operation.node_id)
            if not isinstance(node.get("npc_lines"), list):
                node["npc_lines"] = []
            node["npc_lines"].append({"npc_id": operation.npc_id, "text": operation.text})
        elif isinstance(operation, SetApproachField):
            node = _find_unique_node(adventure, operation.node_id)
            approaches = node.get("approaches") or []
            approach = next(
                (item for item in approaches if isinstance(item, dict) and item.get("id") == operation.approach_id),
                None,
            )
            if approach is None:
                raise ValueError(f"Способ «{operation.approach_id}» не найден в узле «{operation.node_id}»")
            approach[operation.field] = operation.value
        elif not isinstance(operation, RebindTransition | RemoveTransition):
            raise TypeError("Unsupported graph operation")
    return candidate


def _replace_action_reference(
    entries: list[dict[str, Any]], operation: RebindRouteStep | RebindClueSource,
) -> None:
    expected = operation.expected.model_dump()
    entry = next(row for row in entries if all(row.get(key) == value for key, value in expected.items()))
    entry["approach_id"] = operation.approach_id
