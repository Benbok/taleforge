"""Shared helpers for reading and traversing schema_version=2 story graphs."""

from __future__ import annotations

from typing import Any


def is_v2(document: dict[str, Any]) -> bool:
    return document.get("schema_version") == 2


def v2_nodes_index(document: dict[str, Any]) -> dict[str, tuple[int, dict[str, Any]]]:
    index: dict[str, tuple[int, dict[str, Any]]] = {}
    for turn in document["adventure"].get("turns") or []:
        num = int(turn["number"])
        for node in turn.get("nodes") or []:
            index[node["id"]] = (num, node)
    return index


def v2_opening_node(document: dict[str, Any]) -> dict[str, Any]:
    for turn in document["adventure"].get("turns") or []:
        if turn["number"] == 0 and turn.get("nodes"):
            return turn["nodes"][0]
    raise KeyError("В сценарии v2 отсутствует стартовый узел хода 0")


def v2_active_node(document: dict[str, Any], state: dict[str, Any]) -> tuple[int, dict[str, Any] | None]:
    nodes = v2_nodes_index(document)
    node_id = state.get("node_id") or state.get("situation_id")
    if node_id and node_id in nodes:
        return nodes[node_id]
    opening = v2_opening_node(document)
    return 0, opening


def v2_branch_title(document: dict[str, Any], node: dict[str, Any]) -> str | None:
    branch_id = node.get("branch_id")
    if not branch_id:
        return "Общий узел" if node.get("shared") else None
    for branch in document["adventure"].get("branches") or []:
        if branch["id"] == branch_id:
            return branch["title"]
    return branch_id


def v2_find_transition(
    document: dict[str, Any],
    from_node_id: str,
    *,
    ready: bool = False,
    approach_id: str | None = None,
    outcome: str | None = None,
) -> dict[str, Any] | None:
    for tr in document["adventure"].get("transitions") or []:
        if tr["from_node_id"] != from_node_id:
            continue
        trig = tr["trigger"]
        if ready and trig.get("kind") == "ready":
            return tr
        if (
            not ready
            and trig.get("kind") == "approach"
            and trig.get("approach_id") == approach_id
            and trig.get("outcome") == outcome
        ):
            return tr
    return None


def v2_authored_npc_blocks(
    node: dict[str, Any], document: dict[str, Any], state: dict[str, Any]
) -> list[dict[str, str]]:
    """Build journal NPC blocks from authored node npc_lines for NPCs present in the current location."""
    npcs_by_id = {npc["id"]: npc for npc in document["world"]["npcs"]}
    npcs_state = state.get("npcs") or {}
    cur_loc = state.get("location_id")
    allowed = set(node.get("npc_ids") or [])
    blocks: list[dict[str, str]] = []
    for line in node.get("npc_lines") or []:
        npc_id = line["npc_id"]
        if npc_id not in allowed:
            continue
        nst = npcs_state.get(npc_id)
        if cur_loc and nst and nst.get("location_id") != cur_loc:
            continue
        text = str(line.get("text") or "").strip()
        if not text:
            continue
        quote = text if text.startswith("«") and text.endswith("»") else f"«{text}»"
        title = npcs_by_id.get(npc_id, {}).get("title") or npc_id
        blocks.append({"role": "npc", "speaker_id": npc_id, "speaker": title, "text": quote})
    return blocks
