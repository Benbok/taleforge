"""Build bounded, spoiler-safe scenario context for the AI master."""

from __future__ import annotations

from typing import Any

from app.core.scenario_game.graph_v2 import is_v2, v2_active_node, v2_opening_node
from app.core.scenario_game.quest import main_quest_tasks
from app.core.scenario_game.resolution import (
    accessible_location_ids,
    evaluate_condition,
    item_owner_map,
    party_owned_items,
    v2_retry_is_available,
)
from app.db.models import Character, ScenarioRound, ScenarioSession


def build_scenario_context(
    document: dict[str, Any],
    scenario: ScenarioSession,
    round_row: ScenarioRound,
    characters: list[Character],
) -> dict[str, Any]:
    """Assemble the master's context for ``round_row`` strictly from the pinned revision and current state.

    Excludes other players' drafts, unchosen cards, and hidden data outside the current situation.
    """
    world = document["world"]
    adventure = document["adventure"]
    state = scenario.state or {}

    locations_by_id = {loc["id"]: loc for loc in world["locations"]}
    passages_by_id = {p["id"]: p for p in world["passages"]}
    facts_by_id = {f["id"]: f for f in adventure["facts"]}
    clues_by_id = {c["id"]: c for c in adventure["clues"]}
    npcs_by_id = {n["id"]: n for n in world["npcs"]}
    objects_by_id = {o["id"]: o for o in world["objects"]}
    items_by_id = {it["id"]: it for it in world["items"]}
    v2 = is_v2(document)
    if v2:
        turn_number, active_node = v2_active_node(document, state)
        assert active_node is not None
        situation = {
            "id": active_node["id"],
            "title": active_node["title"],
            "description": active_node["description"],
            "author_notes": active_node.get("author_notes"),
            "location_ids": list(active_node.get("location_ids") or []),
            "npc_ids": list(active_node.get("npc_ids") or []),
            "npc_lines": list(active_node.get("npc_lines") or []),
            "clue_ids": list(active_node.get("clue_ids") or []),
            "object_ids": list(active_node.get("object_ids") or []),
            "objective": active_node.get("objective", ""),
            "approaches": list(active_node.get("approaches") or []),
            "fallback": active_node.get("fallback"),
            "unmatched": active_node.get("unmatched"),
            "kind": active_node["kind"],
        }
    else:
        turn_number = None
        situations_by_id = {s["id"]: s for s in adventure["situations"]}
        cur_sit_id = state.get("situation_id")
        situation = situations_by_id[cur_sit_id]

    cur_loc_id = state.get("location_id")

    accessible_locs = accessible_location_ids(document, state)
    char_by_id = {ch.id: ch for ch in characters}
    inventories = state.get("inventories") or {}
    owners = item_owner_map(state)

    heroes_ctx: list[dict[str, Any]] = []
    for participant in round_row.participants or []:
        ch_id = participant.get("character_id")
        ch = char_by_id.get(ch_id) if ch_id else None
        inv_ids = inventories.get(ch_id, []) if ch_id else []
        heroes_ctx.append(
            {
                "character_id": ch_id,
                "name": (ch.name if ch else None) or participant.get("character_name") or participant.get("user_name"),
                "player_name": participant.get("user_name"),
                "identity": str(((ch.sheet or {}).get("description") or {}).get("identity") or "") if ch else "",
                "user_id": participant["user_id"],
                "abilities": ((ch.sheet or {}).get("abilities") if ch else None)
                or {"str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10},
                "inventory": [
                    {
                        "id": iid,
                        "title": items_by_id[iid]["title"] if iid in items_by_id else iid,
                        "description": items_by_id[iid]["description"] if iid in items_by_id else "",
                        "consumable": items_by_id.get(iid, {}).get("consumable", False),
                    }
                    for iid in inv_ids
                ],
            }
        )

    party_items_with_owners = [
        {
            "item_id": iid,
            "title": items_by_id[iid]["title"] if iid in items_by_id else iid,
            "description": items_by_id[iid]["description"] if iid in items_by_id else "",
            "owner_character_id": ch_id,
            "owner_name": char_by_id[ch_id].name if ch_id in char_by_id else ch_id,
        }
        for iid, ch_id in owners.items()
    ]
    for iid in state.get("party_item_ids") or []:
        party_items_with_owners.append(
            {
                "item_id": iid,
                "title": items_by_id[iid]["title"] if iid in items_by_id else iid,
                "description": items_by_id[iid]["description"] if iid in items_by_id else "",
                "owner_character_id": None,
                "owner_name": "общий рюкзак группы",
            }
        )

    npcs_state = state.get("npcs") or {}
    placements = state.get("item_placements") or {}
    passages_state = state.get("passages") or {}

    locations_ctx: list[dict[str, Any]] = []
    for lid in sorted(accessible_locs):
        loc = locations_by_id.get(lid)
        if loc is None:
            continue
        loc_objects = [
            {"id": o["id"], "title": o["title"], "description": o["description"]}
            for o in objects_by_id.values()
            if o["location_id"] == lid and o["id"] in situation["object_ids"]
        ]
        loc_npcs = []
        for nid, nst in npcs_state.items():
            if nst.get("location_id") != lid:
                continue
            if nid not in situation["npc_ids"] and not nst.get("dynamic"):
                continue
            base = npcs_by_id.get(nid)
            loc_npcs.append(
                {
                    "id": nid,
                    "title": base["title"] if base else nst.get("title", nid),
                    "description": base["description"] if base else nst.get("description", ""),
                    "role": base.get("role", "") if base else "",
                    "motives": base.get("motives", []) if base else [],
                    "attitude": nst.get("attitude", 0),
                    "known_fact_ids": list(nst.get("known_fact_ids") or []),
                    "dynamic": bool(nst.get("dynamic", False)),
                }
            )
        loc_items = [
            {
                "id": iid,
                "title": items_by_id[iid]["title"] if iid in items_by_id else iid,
                "description": items_by_id[iid]["description"] if iid in items_by_id else "",
                "container_id": pl.get("container_id"),
                "hidden": bool(pl.get("hidden", False)),
            }
            for iid, pl in placements.items()
            if pl.get("location_id") == lid and iid in items_by_id
        ]
        locations_ctx.append(
            {
                "id": loc["id"],
                "title": loc["title"],
                "description": loc["description"],
                "features": list(loc.get("features") or []),
                "author_notes": loc.get("author_notes"),
                "is_current": lid == cur_loc_id,
                "objects": loc_objects,
                "npcs": loc_npcs,
                "items": loc_items,
            }
        )

    passages_ctx = []
    for pid, p in passages_by_id.items():
        if p["from"] in accessible_locs or (p["direction"] == "two_way" and p["to"] in accessible_locs):
            pst = passages_state.get(pid, {})
            passages_ctx.append(
                {
                    "id": pid,
                    "title": p["title"],
                    "description": p["description"],
                    "from": p["from"],
                    "to": p["to"],
                    "direction": p["direction"],
                    "open": bool(pst.get("open", p.get("open", False))),
                    "hidden": bool(pst.get("hidden", p.get("hidden", False))),
                }
            )

    revealed_set = set(state.get("revealed_clue_ids") or [])
    existing_set = set(state.get("existing_fact_ids") or [])

    sit_fact_ids: set[str] = set()
    for cid in situation["clue_ids"]:
        if cid in clues_by_id:
            sit_fact_ids.add(clues_by_id[cid]["fact_id"])
    for nid in situation["npc_ids"]:
        if nid in npcs_state:
            sit_fact_ids.update(npcs_state[nid].get("known_fact_ids") or [])

    existing_facts = [
        {
            "id": fid,
            "title": facts_by_id[fid]["title"],
            "description": facts_by_id[fid]["description"],
            "visibility": facts_by_id[fid]["visibility"],
        }
        for fid in sorted(existing_set)
        if fid in facts_by_id and (fid in sit_fact_ids or facts_by_id[fid]["visibility"] == "public")
    ]
    revealed_clues = [
        {
            "id": cid,
            "title": clues_by_id[cid]["title"],
            "description": clues_by_id[cid]["description"],
            "fact_id": clues_by_id[cid]["fact_id"],
        }
        for cid in sorted(revealed_set)
        if cid in clues_by_id
    ]
    permissible_reveals = [
        {
            "id": cid,
            "title": clues_by_id[cid]["title"],
            "description": clues_by_id[cid]["description"],
            "fact_id": clues_by_id[cid]["fact_id"],
        }
        for cid in situation["clue_ids"]
        if cid in clues_by_id and cid not in revealed_set
    ]

    approaches_ctx = []
    for ap in situation["approaches"]:
        if v2 and not v2_retry_is_available(ap, state):
            continue
        requires_met = evaluate_condition(ap["requires"], state)
        in_accessible = bool(set(ap["location_ids"]).intersection(accessible_locs))
        approaches_ctx.append(
            {
                "id": ap["id"],
                "title": ap["title"],
                "description": ap["description"],
                "location_ids": list(ap["location_ids"]),
                "in_current_location": cur_loc_id in ap["location_ids"],
                "in_accessible_location": in_accessible,
                "requires": ap["requires"],
                "requires_met": requires_met,
                "check": ap.get("check"),
                "on_success": list(ap.get("on_success") or []),
                "on_failure": list(ap.get("on_failure") or []),
            }
        )

    winning_card = next(
        (c for c in (round_row.cards or []) if c["card_id"] == round_row.selected_card_id),
        None,
    )

    if v2:
        raw_opening = v2_opening_node(document)
        opening = {
            "hook": raw_opening["hook"],
            "arrival": raw_opening["description"],
            "guide_npc_id": raw_opening.get("guide_npc_id"),
            "team_prompt": raw_opening["team_prompt"],
        }
    else:
        opening = adventure["opening"]
    guide_npc_id = opening.get("guide_npc_id")
    guide_npc = npcs_by_id.get(guide_npc_id) if guide_npc_id else None
    main_quest, task_states = main_quest_tasks(document, state)
    quest_tasks = [{key: task[key] for key in ("id", "title", "description", "stakes")} for task, _ in task_states]
    active_task_id = next((task["id"] for task, complete in task_states if not complete), None)
    return {
        "world": {
            "title": world["title"],
            "description": world["description"],
            "rules": list(world.get("rules") or []),
        },
        "adventure": {
            "schema_version": 2 if v2 else 1,
            "turn_number": turn_number,
            "title": adventure["title"],
            "premise": adventure["premise"],
            "opening": opening,
            "main_quest": (
                {
                    "id": main_quest["id"],
                    "title": main_quest["title"],
                    "description": main_quest["description"],
                    "tasks": quest_tasks,
                    "active_task_id": active_task_id,
                }
                if main_quest
                else None
            ),
            "guide_npc": (
                {
                    "id": guide_npc["id"],
                    "title": guide_npc["title"],
                    "role": guide_npc["role"],
                    "description": guide_npc["description"],
                }
                if guide_npc
                else None
            ),
            "turns_played": scenario.turns_played,
            "turn_limit": scenario.turn_limit,
            "remaining_turns": max(0, scenario.turn_limit - scenario.turns_played)
            if scenario.turn_limit is not None
            else None,
        },
        "winning_proposal": {
            "card_id": round_row.selected_card_id,
            "text": round_row.selected_text or "",
            "user_id": round_row.selected_user_id,
            "character_id": winning_card.get("character_id") if winning_card else None,
            "character_name": winning_card.get("character_name") if winning_card else None,
        },
        "party": {
            "name": state.get("party_name"),
            "current_location_id": cur_loc_id,
            "current_location": locations_by_id.get(cur_loc_id),
            "heroes": heroes_ctx,
            "owned_item_ids": sorted(party_owned_items(state)),
            "items_with_owners": party_items_with_owners,
        },
        "accessible_locations": locations_ctx,
        "passages": passages_ctx,
        "situation": {
            "id": situation["id"],
            "title": situation["title"],
            "description": situation["description"],
            "author_notes": situation.get("author_notes"),
            "location_ids": list(situation["location_ids"]),
            "existing_facts": existing_facts,
            "revealed_clues": revealed_clues,
            "permissible_reveals": permissible_reveals,
            "approaches": approaches_ctx,
            **(
                {
                    "objective": situation.get("objective", ""),
                    "npc_lines": situation.get("npc_lines", []),
                    "fallback": situation.get("fallback"),
                    "unmatched": situation.get("unmatched"),
                }
                if v2
                else {}
            ),
        },
        "history": list(state.get("history") or []),
    }
