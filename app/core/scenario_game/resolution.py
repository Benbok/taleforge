"""Validation and deterministic application of scenario master resolutions."""

from __future__ import annotations

import copy
from collections import deque
from typing import Any

from app.core.scenario_game.graph_v2 import v2_active_node, v2_find_transition, v2_nodes_index, v2_opening_node


class ResolutionError(ValueError):
    """Raised when a proposed master consequence violates scenario boundaries or state."""


def party_owned_items(state: dict[str, Any]) -> set[str]:
    owned = set(state.get("party_item_ids") or [])
    for items in (state.get("inventories") or {}).values():
        owned.update(items)
    owned.difference_update(state.get("consumed_item_ids") or [])
    return owned


def item_owner_map(state: dict[str, Any]) -> dict[str, str]:
    owners: dict[str, str] = {}
    for ch_id, items in (state.get("inventories") or {}).items():
        for item_id in items:
            owners[item_id] = ch_id
    return owners


def evaluate_condition(condition: dict[str, Any], state: dict[str, Any]) -> bool:
    predicates = condition.get("predicates") or []
    if not predicates:
        return condition.get("mode") == "all"

    owned = party_owned_items(state)
    revealed = set(state.get("revealed_clue_ids") or [])
    passages = state.get("passages") or {}
    npcs = state.get("npcs") or {}

    results: list[bool] = []
    for p in predicates:
        kind = p.get("kind")
        target = p.get("target_id")
        if kind == "clue_revealed":
            results.append(target in revealed)
        elif kind == "passage_open":
            results.append(bool((passages.get(target) or {}).get("open", False)))
        elif kind == "party_has_item":
            results.append(target in owned)
        elif kind == "npc_attitude_at_least":
            attitude = int((npcs.get(target) or {}).get("attitude", 0))
            results.append(attitude >= int(p.get("at_least", 0)))
        else:
            results.append(False)

    return all(results) if condition.get("mode") == "all" else any(results)


def accessible_location_ids(document: dict[str, Any], state: dict[str, Any]) -> set[str]:
    """Return all location IDs reachable from the party's current location via currently open passages."""
    start = state.get("location_id")
    if not start:
        return set()
    passages_state = state.get("passages") or {}
    adj: dict[str, list[str]] = {}
    for p in document["world"]["passages"]:
        pst = passages_state.get(p["id"], {})
        if not pst.get("open", p.get("open", False)):
            continue
        adj.setdefault(p["from"], []).append(p["to"])
        if p.get("direction") == "two_way":
            adj.setdefault(p["to"], []).append(p["from"])

    visited: set[str] = {start}
    queue = deque([start])
    while queue:
        cur = queue.popleft()
        for nxt in adj.get(cur, ()):
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    return visited


def _remove_item_from_owner(state: dict[str, Any], item_id: str) -> str | None:
    for ch_id, inv in (state.get("inventories") or {}).items():
        if item_id in inv:
            inv.remove(item_id)
            return ch_id
    party_items = state.get("party_item_ids") or []
    if item_id in party_items:
        party_items.remove(item_id)
        return None
    raise ResolutionError(f"предмет «{item_id}» отсутствует у группы")


def _apply_used_items(
    new_state: dict[str, Any],
    used_items: list[dict[str, Any]] | None,
    items_by_id: dict[str, dict[str, Any]],
) -> None:
    for usage in used_items or []:
        item_id = usage.get("item_id")
        if item_id not in party_owned_items(new_state):
            raise ResolutionError(f"предмет «{item_id}» отсутствует в инвентарях партии")
        transfer_to = usage.get("transfer_to_character_id")
        if transfer_to is not None:
            inventories = new_state.setdefault("inventories", {})
            if transfer_to not in inventories:
                raise ResolutionError(f"получатель «{transfer_to}» не найден среди героев")
            _remove_item_from_owner(new_state, item_id)
            if item_id not in inventories[transfer_to]:
                inventories[transfer_to].append(item_id)
        elif items_by_id.get(item_id, {}).get("consumable", False):
            _remove_item_from_owner(new_state, item_id)
            new_state.setdefault("consumed_item_ids", []).append(item_id)


def _apply_single_effect(
    new_state: dict[str, Any],
    eff: dict[str, Any],
    *,
    clues_by_id: dict[str, dict[str, Any]],
    passages_by_id: dict[str, dict[str, Any]],
    items_by_id: dict[str, dict[str, Any]],
    winning_card: dict[str, Any] | None,
) -> dict[str, Any]:
    kind = eff.get("kind")
    target_id = eff.get("target_id")
    if kind == "reveal_clue":
        if target_id not in clues_by_id:
            raise ResolutionError(f"неизвестная улика «{target_id}»")
        revealed = new_state.setdefault("revealed_clue_ids", [])
        if target_id not in revealed:
            revealed.append(target_id)
        return {"kind": kind, "target_id": target_id}

    if kind == "open_passage":
        if target_id not in passages_by_id:
            raise ResolutionError(f"неизвестный проход «{target_id}»")
        pst = new_state.setdefault("passages", {}).setdefault(target_id, {})
        pst["open"] = True
        pst["hidden"] = False
        return {"kind": kind, "target_id": target_id}

    if kind == "give_item":
        if target_id not in items_by_id:
            raise ResolutionError(f"неизвестный предмет «{target_id}»")
        consumed = set(new_state.get("consumed_item_ids") or [])
        if target_id not in party_owned_items(new_state) and target_id not in consumed:
            new_state.get("item_placements", {}).pop(target_id, None)
            inventories = new_state.setdefault("inventories", {})
            recipient = (winning_card or {}).get("character_id")
            if recipient and recipient in inventories:
                inventories[recipient].append(target_id)
            elif inventories:
                first_ch = next(iter(inventories))
                inventories[first_ch].append(target_id)
            else:
                new_state.setdefault("party_item_ids", []).append(target_id)
        return {"kind": kind, "target_id": target_id}

    if kind == "change_npc_attitude":
        delta = eff.get("delta")
        if type(delta) is not int:
            raise ResolutionError("изменение отношения NPC требует целого числа delta")
        npc_state = new_state.get("npcs", {}).get(target_id)
        if npc_state is None:
            raise ResolutionError(f"неизвестный NPC «{target_id}»")
        npc_state["attitude"] = int(npc_state.get("attitude", 0)) + delta
        return {"kind": kind, "target_id": target_id, "delta": delta}

    raise ResolutionError(f"недопустимая операция «{kind}»")


def v2_approach_effects(
    document: dict[str, Any],
    state: dict[str, Any],
    *,
    approach_id: str,
    success: bool,
    move_to_location_id: str | None = None,
) -> list[dict[str, Any]]:
    """Validate a v2 node approach/fallback/unmatched choice and return its mandatory effects."""
    _, node = v2_active_node(document, state)
    if node is None or node.get("kind") != "scene":
        raise ResolutionError("активный узел не является игровой сценой")
    if approach_id == "$unmatched":
        if success:
            raise ResolutionError("исход $unmatched может быть только провалом")
        return list((node.get("unmatched") or {}).get("on_failure") or [])
    if approach_id == "$improvised":
        fb = node.get("fallback")
        if fb is None:
            raise ResolutionError(f"в узле «{node['id']}» не задан fallback ($improvised)")
        return list(fb.get("on_success" if success else "on_failure") or [])

    approach = next((a for a in node.get("approaches") or [] if a["id"] == approach_id), None)
    if approach is None:
        raise ResolutionError(f"способ «{approach_id}» не входит в узел «{node['id']}»")
    candidate_locations = {move_to_location_id} if move_to_location_id else accessible_location_ids(document, state)
    if not set(approach["location_ids"]).intersection(candidate_locations):
        raise ResolutionError(f"способ «{approach_id}» недоступен в текущей локации")
    if not v2_retry_is_available(approach, state):
        raise ResolutionError(f"способ «{approach_id}» требует провала исходной попытки")
    if not evaluate_condition(approach["requires"], state):
        raise ResolutionError(f"условия способа «{approach_id}» не выполнены")
    if not approach.get("check") and not success:
        raise ResolutionError(f"автоматический способ «{approach_id}» не имеет исхода провала")
    return list(approach.get("on_success" if success else "on_failure") or [])


def v2_retry_is_available(approach: dict[str, Any], state: dict[str, Any]) -> bool:
    retry = approach.get("retry_of")
    if not retry:
        return True
    history = state.get("history") or []
    if not history:
        return False
    previous = history[-1]
    return (
        previous.get("node_id") == retry["node_id"]
        and previous.get("approach_id") == retry["approach_id"]
        and previous.get("success") is False
    )


def v2_destination_location(document: dict[str, Any], state: dict[str, Any], node: dict[str, Any]) -> str:
    accessible = accessible_location_ids(document, state)
    for location_id in node["location_ids"]:
        if location_id in accessible:
            return location_id
    raise ResolutionError(
        f"нет открытого прохода в локации узла «{node['id']}» ({', '.join(node['location_ids'])})"
    )


def apply_intro_transition_v2(
    document: dict[str, Any],
    state: dict[str, Any],
    *,
    team_name: str,
    round_number: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    new_state = copy.deepcopy(state)
    opening = v2_opening_node(document)
    tr = v2_find_transition(document, opening["id"], ready=True)
    if tr is None:
        raise ResolutionError(f"отсутствует переход ready из завязки «{opening['id']}»")
    nodes = v2_nodes_index(document)
    if tr["to_node_id"] not in nodes:
        raise ResolutionError(f"неизвестный целевой узел «{tr['to_node_id']}»")
    next_turn, next_node = nodes[tr["to_node_id"]]

    new_state["node_id"] = next_node["id"]
    new_state["turn_number"] = next_turn
    new_state["party_name"] = team_name
    new_state["intro_completed"] = True
    if next_node.get("kind") == "scene" and next_node.get("location_ids"):
        new_state["location_id"] = v2_destination_location(document, new_state, next_node)
    history = list(new_state.get("history") or [])
    history.append({"round": round_number, "summary": f"Команда «{team_name}» вступает в приключение"})
    new_state["history"] = history[-12:]
    ending_id = next_node["id"] if next_node.get("kind") == "ending" else None
    return new_state, {
        "transitioned_to": next_node["id"],
        "next_turn": next_turn,
        "ending_id": ending_id,
    }


def apply_resolution_v2(
    document: dict[str, Any],
    state: dict[str, Any],
    *,
    winning_card: dict[str, Any] | None = None,
    approach_id: str,
    success: bool,
    move_to_location_id: str | None = None,
    used_items: list[dict[str, Any]] | None = None,
    summary: str = "",
    round_number: int = 0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Deterministically apply mandatory v2 approach effects and advance along the story graph."""
    new_state = copy.deepcopy(state)
    world = document["world"]
    adventure = document["adventure"]
    locations_by_id = {loc["id"]: loc for loc in world["locations"]}
    passages_by_id = {p["id"]: p for p in world["passages"]}
    clues_by_id = {c["id"]: c for c in adventure["clues"]}
    items_by_id = {it["id"]: it for it in world["items"]}

    _, node = v2_active_node(document, new_state)
    if node is None or node.get("kind") != "scene":
        raise ResolutionError("активный узел не является игровой сценой")

    current_loc = new_state.get("location_id")
    if move_to_location_id is not None and move_to_location_id not in locations_by_id:
        raise ResolutionError(f"неизвестная локация «{move_to_location_id}»")

    _apply_used_items(new_state, used_items, items_by_id)
    mandatory_effects = v2_approach_effects(
        document,
        state,
        approach_id=approach_id,
        success=success,
        move_to_location_id=move_to_location_id,
    )
    applied_effects = [
        _apply_single_effect(
            new_state,
            eff,
            clues_by_id=clues_by_id,
            passages_by_id=passages_by_id,
            items_by_id=items_by_id,
            winning_card=winning_card,
        )
        for eff in mandatory_effects
    ]

    if move_to_location_id and move_to_location_id != current_loc:
        if move_to_location_id not in accessible_location_ids(document, new_state):
            raise ResolutionError(f"нет открытого прохода из «{current_loc}» в «{move_to_location_id}»")
        new_state["location_id"] = move_to_location_id

    outcome = "success" if success else "failure"
    tr = v2_find_transition(document, node["id"], approach_id=approach_id, outcome=outcome)
    if tr is None:
        raise ResolutionError(f"отсутствует переход из «{node['id']}» для ({approach_id}, {outcome})")
    nodes = v2_nodes_index(document)
    if tr["to_node_id"] not in nodes:
        raise ResolutionError(f"неизвестный целевой узел «{tr['to_node_id']}»")
    next_turn, next_node = nodes[tr["to_node_id"]]

    new_state["node_id"] = next_node["id"]
    new_state["turn_number"] = next_turn
    ending_id: str | None = None
    if next_node.get("kind") == "ending":
        ending_id = next_node["id"]
    elif next_node.get("kind") == "scene" and next_node.get("location_ids"):
        new_state["location_id"] = v2_destination_location(document, new_state, next_node)

    history = new_state.setdefault("history", [])
    history.append(
        {
            "round_number": round_number,
            "node_id": node["id"],
            "turn_number": state.get("turn_number"),
            "proposal": (winning_card or {}).get("text") or "",
            "approach_id": approach_id,
            "success": success,
            "summary": summary,
        }
    )
    if len(history) > 30:
        new_state["history"] = history[-30:]

    return new_state, {
        "applied_effects": applied_effects,
        "moved_to": move_to_location_id if move_to_location_id != current_loc else None,
        "transitioned_to": next_node["id"],
        "next_turn": next_turn,
        "ending_id": ending_id,
    }


def permitted_approach_effects(
    document: dict[str, Any],
    state: dict[str, Any],
    *,
    approach_id: str | None,
    success: bool,
    move_to_location_id: str | None = None,
) -> list[dict[str, Any]]:
    """Validate the chosen approach and return its allowed effects for this outcome."""
    if approach_id is None:
        return []
    situation = next((s for s in document["adventure"]["situations"] if s["id"] == state.get("situation_id")), None)
    approach = next((a for a in situation["approaches"] if a["id"] == approach_id), None) if situation else None
    if approach is None:
        raise ResolutionError(f"способ «{approach_id}» не входит в текущую ситуацию")
    candidate_locations = accessible_location_ids(document, state)
    if move_to_location_id and move_to_location_id in candidate_locations:
        candidate_locations.add(move_to_location_id)
    if not set(approach["location_ids"]).intersection(candidate_locations):
        raise ResolutionError(f"способ «{approach_id}» недоступен в текущей локации")
    if not evaluate_condition(approach["requires"], state):
        raise ResolutionError(f"условия способа «{approach_id}» не выполнены")
    return list(approach.get("on_success" if success else "on_failure") or [])


def apply_resolution(
    document: dict[str, Any],
    state: dict[str, Any],
    *,
    winning_card: dict[str, Any] | None = None,
    approach_id: str | None = None,
    success: bool = True,
    move_to_location_id: str | None = None,
    used_items: list[dict[str, Any]] | None = None,
    introduce_npc: dict[str, Any] | None = None,
    effects: list[dict[str, Any]] | None = None,
    summary: str = "",
    round_number: int = 0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate and apply a resolution to a copy of ``state``; returns ``(new_state, outcome_meta)``."""
    new_state = copy.deepcopy(state)
    world = document["world"]
    adventure = document["adventure"]

    locations_by_id = {loc["id"]: loc for loc in world["locations"]}
    passages_by_id = {p["id"]: p for p in world["passages"]}
    clues_by_id = {c["id"]: c for c in adventure["clues"]}
    items_by_id = {it["id"]: it for it in world["items"]}
    situations_by_id = {s["id"]: s for s in adventure["situations"]}
    endings_by_id = {e["id"]: e for e in adventure["endings"]}

    sit_id = new_state.get("situation_id")
    situation = situations_by_id.get(sit_id)
    if situation is None:
        raise ResolutionError(f"неизвестная ситуация «{sit_id}»")

    current_loc = new_state.get("location_id")
    accessible_before = accessible_location_ids(document, new_state)
    if move_to_location_id is not None and move_to_location_id not in locations_by_id:
        raise ResolutionError(f"неизвестная локация «{move_to_location_id}»")

    # 1. Validate optional introduced NPC in an existing accessible/situation location.
    if introduce_npc:
        npc_loc = introduce_npc.get("location_id")
        npc_id = str(introduce_npc.get("id") or "").strip()
        npc_title = str(introduce_npc.get("title") or "").strip()
        if not npc_id or not npc_title:
            raise ResolutionError("введённый NPC должен иметь id и имя")
        if npc_loc not in locations_by_id:
            raise ResolutionError(f"NPC размещён в несуществующей локации «{npc_loc}»")
        if npc_loc not in accessible_before and npc_loc not in situation["location_ids"]:
            raise ResolutionError(f"локация «{npc_loc}» недоступна для ввода NPC в этой ситуации")
        existing_npcs = new_state.setdefault("npcs", {})
        if npc_id not in existing_npcs:
            existing_npcs[npc_id] = {
                "location_id": npc_loc,
                "attitude": 0,
                "known_fact_ids": [],
                "dynamic": True,
                "title": npc_title,
                "description": str(introduce_npc.get("description") or "").strip(),
            }

    # 2. Validate and apply personal inventory usage / consumption / transfer.
    for usage in used_items or []:
        item_id = usage.get("item_id")
        if item_id not in party_owned_items(new_state):
            raise ResolutionError(f"предмет «{item_id}» отсутствует в инвентарях партии")
        transfer_to = usage.get("transfer_to_character_id")
        if transfer_to is not None:
            inventories = new_state.setdefault("inventories", {})
            if transfer_to not in inventories:
                raise ResolutionError(f"получатель «{transfer_to}» не найден среди героев")
            _remove_item_from_owner(new_state, item_id)
            if item_id not in inventories[transfer_to]:
                inventories[transfer_to].append(item_id)
        elif items_by_id.get(item_id, {}).get("consumable", False):
            _remove_item_from_owner(new_state, item_id)
            new_state.setdefault("consumed_item_ids", []).append(item_id)

    # 3. Validate proposed effects against the situation's permitted consequences.
    permitted = permitted_approach_effects(
        document,
        state,
        approach_id=approach_id,
        success=success,
        move_to_location_id=move_to_location_id,
    )

    applied_effects: list[dict[str, Any]] = []
    for eff in effects or []:
        kind = eff.get("kind")
        target_id = eff.get("target_id")
        if kind == "reveal_clue":
            if not any(s["kind"] == "reveal_clue" and s["target_id"] == target_id for s in permitted):
                raise ResolutionError(f"раскрытие улики «{target_id}» не допускается в этом исходе")
            if target_id not in clues_by_id:
                raise ResolutionError(f"неизвестная улика «{target_id}»")
            revealed = new_state.setdefault("revealed_clue_ids", [])
            if target_id not in revealed:
                revealed.append(target_id)
            applied_effects.append({"kind": kind, "target_id": target_id})

        elif kind == "open_passage":
            if not any(s["kind"] == "open_passage" and s["target_id"] == target_id for s in permitted):
                raise ResolutionError(f"открытие прохода «{target_id}» не допускается в этом исходе")
            if target_id not in passages_by_id:
                raise ResolutionError(f"неизвестный проход «{target_id}»")
            pst = new_state.setdefault("passages", {}).setdefault(target_id, {})
            pst["open"] = True
            pst["hidden"] = False
            applied_effects.append({"kind": kind, "target_id": target_id})

        elif kind == "give_item":
            if not any(s["kind"] == "give_item" and s["target_id"] == target_id for s in permitted):
                raise ResolutionError(f"выдача предмета «{target_id}» не допускается в этом исходе")
            if target_id not in items_by_id:
                raise ResolutionError(f"неизвестный предмет «{target_id}»")
            consumed = set(new_state.get("consumed_item_ids") or [])
            if target_id not in party_owned_items(new_state) and target_id not in consumed:
                new_state.get("item_placements", {}).pop(target_id, None)
                inventories = new_state.setdefault("inventories", {})
                recipient = (winning_card or {}).get("character_id")
                if recipient and recipient in inventories:
                    inventories[recipient].append(target_id)
                elif inventories:
                    first_ch = next(iter(inventories))
                    inventories[first_ch].append(target_id)
                else:
                    new_state.setdefault("party_item_ids", []).append(target_id)
            applied_effects.append({"kind": kind, "target_id": target_id})

        elif kind == "change_npc_attitude":
            delta = eff.get("delta")
            if type(delta) is not int:
                raise ResolutionError("изменение отношения NPC требует целого числа delta")
            matching = [
                s
                for s in permitted
                if s["kind"] == "change_npc_attitude"
                and s["target_id"] == target_id
                and int(s["min_delta"]) <= delta <= int(s["max_delta"])
            ]
            if not matching:
                raise ResolutionError(f"изменение отношения «{target_id}» на {delta} выходит за границы сценария")
            npc_state = new_state.get("npcs", {}).get(target_id)
            if npc_state is None:
                raise ResolutionError(f"неизвестный NPC «{target_id}»")
            npc_state["attitude"] = int(npc_state.get("attitude", 0)) + delta
            applied_effects.append({"kind": kind, "target_id": target_id, "delta": delta})

        else:
            raise ResolutionError(f"недопустимая операция «{kind}»")

    # 4. Validate and apply group movement through open passages (including passages opened above).
    if move_to_location_id and move_to_location_id != current_loc:
        accessible_after = accessible_location_ids(document, new_state)
        if move_to_location_id not in accessible_after:
            raise ResolutionError(f"нет открытого прохода из «{current_loc}» в «{move_to_location_id}»")
        new_state["location_id"] = move_to_location_id

    # 5. Evaluate story transitions in author order (at most one transition per action).
    ending_id: str | None = None
    transitioned_to: str | None = None
    for transition in adventure["transitions"]:
        if transition["from"] != new_state["situation_id"]:
            continue
        if evaluate_condition(transition["when"], new_state):
            dest = transition["to"]
            if dest in endings_by_id:
                if endings_by_id[dest]["kind"] == "normal":
                    ending_id = dest
                    transitioned_to = dest
                break
            if dest in situations_by_id:
                new_state["situation_id"] = dest
                transitioned_to = dest
                break

    history = new_state.setdefault("history", [])
    history.append(
        {
            "round_number": round_number,
            "proposal": (winning_card or {}).get("text") or "",
            "approach_id": approach_id,
            "success": success,
            "summary": summary,
        }
    )
    if len(history) > 30:
        new_state["history"] = history[-30:]

    return new_state, {
        "applied_effects": applied_effects,
        "moved_to": move_to_location_id if move_to_location_id != current_loc else None,
        "transitioned_to": transitioned_to,
        "ending_id": ending_id,
    }
