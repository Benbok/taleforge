"""Validation of the author-facing document, independent of a running campaign."""

import json
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

SUPPORTED_TRAITS = ("str", "dex", "con", "int", "wis", "cha")
MIN_DIFFICULTY = 1
MAX_DIFFICULTY = 40
RESERVED_APPROACH_IDS = ("$improvised", "$unmatched")
ALLOWED_NODE_EDIT_FIELDS: dict[str, tuple[str, ...]] = {
    "opening": ("title", "description", "npc_line"),
    "scene": ("title", "description", "objective", "author_notes", "npc_line"),
    "ending": ("title", "description"),
}


@lru_cache(maxsize=1)
def validator(schema_version: int = 2) -> Draft202012Validator:
    if schema_version != 2:
        raise ValueError(f"Unsupported adventure schema_version: {schema_version}")
    schema = Path(__file__).with_name("adventure-v2.schema.json").read_text(encoding="utf-8")
    return Draft202012Validator(json.loads(schema))


def _schema_issues(document: dict[str, Any], version: int) -> list[dict[str, str]]:
    issues = []
    seen: set[tuple[str, str]] = set()
    for error in validator(version).iter_errors(document):
        targets = [error]
        # anyOf for node kinds hides field-level minLength/pattern errors at the node path; surface the fields.
        if error.validator == "anyOf" and error.context:
            field_errors = [item for item in error.context if item.validator in ("minLength", "pattern")]
            kind_value = error.instance.get("kind") if isinstance(error.instance, dict) else None
            matching_kind = [
                item for item in error.context
                if kind_value is not None
                and kind_value in (((item.schema or {}).get("properties") or {}).get("kind") or {}).get("enum", [])
            ]
            if matching_kind:
                # Сужаем ошибку до ветки schema с тем же kind: путь и сообщение указывают на нужное поле.
                targets = matching_kind
            elif field_errors:
                targets = field_errors
        for target in targets:
            path = "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in target.absolute_path)
            issue = {"path": path.lstrip(".") or "(корень)", "message": target.message}
            key = (issue["path"], issue["message"])
            if key not in seen:
                seen.add(key)
                issues.append(issue)
            if len(issues) == 50:
                return issues
    return issues


def validate_v2_schema(document: Any) -> list[dict[str, str]]:
    """Validate that a document is a JSON v2 object matching the v2 schema."""
    if not isinstance(document, dict):
        return [{"path": "(корень)", "message": "Документ должен быть JSON-объектом"}]
    if document.get("schema_version") != 2:
        return [{"path": "schema_version", "message": "Поддерживается только формат JSON v2 (schema_version: 2)"}]
    return _schema_issues(document, 2)


def validate_adventure(document: dict[str, Any]) -> list[dict[str, str]]:
    if not isinstance(document, dict):
        return [{"path": "(корень)", "message": "Документ должен быть JSON-объектом"}]
    if document.get("schema_version") != 2:
        return [{"path": "schema_version", "message": "Поддерживается только формат JSON v2 (schema_version: 2)"}]

    if issues := _schema_issues(document, 2):
        return issues
    return validate_references_v2(document["world"], document["adventure"])


def find_v2_node(document: dict[str, Any], node_id: str) -> tuple[int, dict[str, Any]] | None:
    """Return (turn_number, node_dict) for a v2 node ID, or None if missing."""
    for turn in (document.get("adventure") or {}).get("turns") or []:
        for node in turn.get("nodes") or []:
            if node.get("id") == node_id:
                return int(turn.get("number", 0)), node
    return None


def build_v2_node_context(document: dict[str, Any], node_id: str) -> dict[str, Any] | None:
    """Build focused context for the selected v2 node: its data, NPCs, locations, and neighbor transitions."""
    found = find_v2_node(document, node_id)
    if found is None:
        return None
    turn_number, node = found
    world = document["world"]
    adventure = document["adventure"]

    locations_by_id = {loc["id"]: loc for loc in world.get("locations") or []}
    npcs_by_id = {npc["id"]: npc for npc in world.get("npcs") or []}
    branches_by_id = {b["id"]: b for b in adventure.get("branches") or []}
    node_titles: dict[str, str] = {
        n["id"]: n.get("title", n["id"]) for turn in adventure.get("turns") or [] for n in turn.get("nodes") or []
    }

    node_kind = node["kind"]
    node_view: dict[str, Any] = {
        "id": node["id"],
        "kind": node_kind,
        "title": node.get("title", ""),
        "description": node.get("description", ""),
    }
    if node.get("branch_id") and node["branch_id"] in branches_by_id:
        node_view["branch"] = branches_by_id[node["branch_id"]].get("title")
    if node_kind == "opening":
        node_view["hook"] = node.get("hook", "")
        node_view["team_prompt"] = node.get("team_prompt", "")
        node_view["npc_ids"] = list(node.get("npc_ids") or [])
        node_view["npc_lines"] = list(node.get("npc_lines") or [])
    elif node_kind == "scene":
        node_view["objective"] = node.get("objective", "")
        node_view["interaction_context"] = node.get("interaction_context", "")
        node_view["author_notes"] = node.get("author_notes", "")
        node_view["npc_ids"] = list(node.get("npc_ids") or [])
        node_view["npc_lines"] = list(node.get("npc_lines") or [])
        node_view["approaches"] = [
            {
                "id": ap["id"],
                "title": ap.get("title", ""),
                "description": ap.get("description", ""),
                "activation": ap.get("activation", ""),
            }
            for ap in node.get("approaches") or []
        ]

    locations = [
        {
            "id": loc["id"],
            "title": loc.get("title", ""),
            "description": loc.get("description", ""),
            "features": list(loc.get("features") or []),
        }
        for lid in node.get("location_ids") or []
        if (loc := locations_by_id.get(lid)) is not None
    ]
    npcs = [
        {
            "id": npc["id"],
            "title": npc.get("title", ""),
            "role": npc.get("role", ""),
            "description": npc.get("description", ""),
            "motives": list(npc.get("motives") or []),
            "attitude": npc.get("attitude", 0),
        }
        for nid in node.get("npc_ids") or []
        if (npc := npcs_by_id.get(nid)) is not None
    ]

    incoming = []
    outgoing = []
    for tr in adventure.get("transitions") or []:
        if tr.get("to_node_id") == node_id:
            fid = tr.get("from_node_id")
            incoming.append(
                {
                    "from_node_id": fid,
                    "from_title": node_titles.get(fid, fid),
                    "trigger": tr.get("trigger"),
                }
            )
        if tr.get("from_node_id") == node_id:
            tid = tr.get("to_node_id")
            outgoing.append(
                {
                    "to_node_id": tid,
                    "to_title": node_titles.get(tid, tid),
                    "trigger": tr.get("trigger"),
                }
            )

    return {
        "adventure": {
            "title": adventure.get("title", ""),
            "premise": adventure.get("premise", ""),
        },
        "turn": turn_number,
        "node": node_view,
        "locations": locations,
        "npcs": npcs,
        "incoming_transitions": incoming,
        "outgoing_transitions": outgoing,
        "allowed_fields": list(ALLOWED_NODE_EDIT_FIELDS[node_kind]),
    }


class _RefCollector:
    """Bounded collector and lookup helper shared between v1 and v2 reference validators."""

    def __init__(self) -> None:
        self.issues: list[dict[str, str]] = []

    def issue(self, path: str, message: str) -> None:
        if len(self.issues) < 50:
            self.issues.append({"path": path, "message": message})

    def index(self, entries: list[dict[str, Any]], path: str) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for i, entry in enumerate(entries):
            identifier = entry["id"]
            if identifier in result:
                self.issue(f"{path}[{i}].id", f"Повторяющийся ID «{identifier}»")
            result[identifier] = entry
        return result

    def ref(self, table: dict[str, Any], identifier: str | None, path: str) -> Any:
        if identifier is None:
            return None
        entry = table.get(identifier)
        if entry is None:
            self.issue(path, f"Неизвестный ID «{identifier}»")
        return entry

    def refs(self, table: dict[str, Any], identifiers: list[str], path: str) -> None:
        seen = set()
        for i, identifier in enumerate(identifiers):
            field = f"{path}[{i}]"
            self.ref(table, identifier, field)
            if identifier in seen:
                self.issue(field, f"Повторяющийся ID «{identifier}»")
            seen.add(identifier)


def _validate_world(
    rc: _RefCollector, world: dict[str, Any], facts: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    locations, passages, factions, npcs, objects, items = (
        rc.index(world[key], f"world.{key}")
        for key in ("locations", "passages", "factions", "npcs", "objects", "items")
    )
    for i, location in enumerate(world["locations"]):
        parent = location.get("parent_id")
        field = f"world.locations[{i}].parent_id"
        ancestors = {location["id"]}
        while parent:
            if parent in ancestors:
                rc.issue(field, "Вложенность локаций образует цикл")
                break
            ancestors.add(parent)
            entry = rc.ref(locations, parent, field)
            parent = entry.get("parent_id") if entry else None
    for i, passage in enumerate(world["passages"]):
        for key in ("from", "to"):
            rc.ref(locations, passage[key], f"world.passages[{i}].{key}")
    for collection in ("npcs", "objects", "items"):
        for i, entry in enumerate(world[collection]):
            path = f"world.{collection}[{i}]"
            rc.ref(locations, entry["location_id"], f"{path}.location_id")
            if collection == "npcs":
                rc.ref(factions, entry.get("faction_id"), f"{path}.faction_id")
                rc.refs(facts, entry["known_fact_ids"], f"{path}.known_fact_ids")
            elif collection == "items":
                container = rc.ref(objects, entry.get("container_id"), f"{path}.container_id")
                if container and container["location_id"] != entry["location_id"]:
                    rc.issue(f"{path}.container_id", "Контейнер находится в другой локации")
    return locations, passages, factions, npcs, objects, items


def _check_condition(
    rc: _RefCollector,
    predicate_tables: dict[str, dict[str, Any]],
    value: dict[str, Any],
    path: str,
    *,
    required: bool = False,
) -> None:
    predicates = value["predicates"]
    if not predicates and (required or value["mode"] == "any"):
        rc.issue(path, "Нужно хотя бы одно условие")
    for i, predicate in enumerate(predicates):
        kind = predicate["kind"]
        field = f"{path}.predicates[{i}]"
        rc.ref(predicate_tables[kind], predicate["target_id"], f"{field}.target_id")
        if ("at_least" in predicate) != (kind == "npc_attitude_at_least"):
            rc.issue(f"{field}.at_least", "Порог обязателен только для проверки отношения NPC")


def _check_playable_routes(
    rc: _RefCollector, world: dict[str, Any], adventure: dict[str, Any], nodes: dict[str, dict[str, Any]]
) -> None:
    from app.core.scenario_game.resolution import (
        ApproachUnavailable,
        ResolutionError,
        accessible_location_ids,
        apply_intro_transition_v2,
        apply_resolution_v2,
        party_owned_items,
    )
    from app.core.scenario_game.session import build_initial_state

    document = {"world": world, "adventure": adventure}
    initial = build_initial_state(document)
    revealed = set(initial["revealed_clue_ids"])
    outgoing = defaultdict(lambda: defaultdict(list))
    for index, transition in enumerate(adventure["transitions"]):
        trigger = transition["trigger"]
        outgoing[transition["from_node_id"]][trigger.get("approach_id")].append((index, trigger.get("outcome")))

    # Keep separate play states at a junction. Only facts that can change an
    # action's availability or physical route need to distinguish those states.
    condition_targets = defaultdict(set)
    retries = defaultdict(set)
    for node in nodes.values():
        for approach in node.get("approaches", ()):
            for predicate in approach["requires"]["predicates"]:
                condition_targets[predicate["kind"]].add(predicate["target_id"])
            if retry := approach.get("retry_of"):
                retries[node["id"]].add((retry["node_id"], retry["approach_id"]))
    relevant_npcs = sorted(condition_targets["npc_attitude_at_least"])

    arrivals = defaultdict(dict)

    def remember(state: dict[str, Any]) -> None:
        node_id = state["node_id"]
        revealed.update(state["revealed_clue_ids"])
        previous_failure = None
        if state["history"]:
            previous = state["history"][-1]
            action = (previous.get("node_id"), previous.get("approach_id"))
            if previous.get("success") is False and action in retries[node_id]:
                previous_failure = action
        key = (
            state["location_id"],
            frozenset(pid for pid, passage in state["passages"].items() if passage["open"]),
            frozenset(condition_targets["clue_revealed"].intersection(state["revealed_clue_ids"])),
            frozenset(condition_targets["party_has_item"].intersection(party_owned_items(state))),
            tuple(state["npcs"][npc_id]["attitude"] for npc_id in relevant_npcs),
            previous_failure,
        )
        arrivals[node_id].setdefault(key, state)

    remember(initial)
    failed: dict[int, str] = {}
    found_ending = False
    for turn in adventure["turns"]:
        for node in turn["nodes"]:
            states = arrivals.pop(node["id"], {})
            if node["kind"] == "ending" and states:
                found_ending = True
            locations = {approach["id"]: approach["location_ids"] for approach in node.get("approaches", ())}
            for state in states.values():
                accessible = accessible_location_ids(document, state)
                for approach_id, outcomes in outgoing[node["id"]].items():
                    if approach_id is None:
                        try:
                            next_state, _ = apply_intro_transition_v2(document, state, team_name="", round_number=0)
                        except ResolutionError as exc:
                            failed.setdefault(outcomes[0][0], str(exc))
                        else:
                            remember(next_state)
                        continue

                    sites = (
                        accessible
                        if approach_id == "$improvised"
                        else accessible.intersection(locations.get(approach_id, ()))
                    )
                    errors = {}
                    playable = False
                    for site in [None, *sorted(sites - {state["location_id"]})]:
                        results = []
                        for index, outcome in outcomes:
                            try:
                                next_state, _ = apply_resolution_v2(
                                    document,
                                    state,
                                    approach_id=approach_id,
                                    success=outcome == "success",
                                    move_to_location_id=site,
                                )
                            except ApproachUnavailable:
                                break
                            except ResolutionError as exc:
                                errors.setdefault(index, str(exc))
                            else:
                                results.append(next_state)
                        if len(results) == len(outcomes):
                            playable = True
                            for next_state in results:
                                remember(next_state)
                    if not playable:
                        for index, message in errors.items():
                            failed.setdefault(index, message)

    for index, message in sorted(failed.items()):
        rc.issue(f"adventure.transitions[{index}].to_node_id", message)

    if failed:
        return
    if not found_ending:
        rc.issue("adventure.transitions", "Из завязки должен быть достижимый маршрут хотя бы к одному финалу")
    for i, clue in enumerate(adventure["clues"]):
        if clue["id"] not in revealed:
            rc.issue(
                f"adventure.clues[{i}].sources", f"Улика «{clue['id']}» не раскрывается ни одним достижимым маршрутом"
            )


def validate_references_v2(world: dict[str, Any], adventure: dict[str, Any]) -> list[dict[str, str]]:
    rc = _RefCollector()
    facts = rc.index(adventure["facts"], "adventure.facts")
    locations, passages, _factions, npcs, objects, items = _validate_world(rc, world, facts)
    quests, tasks, clues, branches = (
        rc.index(adventure[key], f"adventure.{key}") for key in ("quests", "tasks", "clues", "branches")
    )
    rc.index(adventure["pregenerated_heroes"], "adventure.pregenerated_heroes")
    rc.index(adventure["transitions"], "adventure.transitions")

    predicate_tables = {
        "clue_revealed": clues,
        "passage_open": passages,
        "party_has_item": items,
        "npc_attitude_at_least": npcs,
    }
    effect_tables = {"reveal_clue": clues, "open_passage": passages, "give_item": items, "change_npc_attitude": npcs}

    def check_effects(entries: list[dict[str, Any]], path: str) -> None:
        for i, effect in enumerate(entries):
            kind = effect["kind"]
            field = f"{path}[{i}]"
            rc.ref(effect_tables[kind], effect["target_id"], f"{field}.target_id")
            delta = effect.get("delta")
            if kind == "change_npc_attitude":
                if type(delta) is not int:
                    rc.issue(field, "Изменение отношения NPC требует целого числа delta")
            elif delta is not None:
                rc.issue(field, "Поле delta применяется только к изменению отношения NPC")

    def check_obj(check: dict[str, Any], path: str) -> None:
        if check["trait"] not in SUPPORTED_TRAITS:
            rc.issue(f"{path}.trait", f"Неизвестная характеристика «{check['trait']}»")
        if not MIN_DIFFICULTY <= check["difficulty"] <= MAX_DIFFICULTY:
            rc.issue(f"{path}.difficulty", f"Сложность должна быть от {MIN_DIFFICULTY} до {MAX_DIFFICULTY}")

    def check_optional_text(node: dict[str, Any], field: str, path: str) -> None:
        value = node.get(field)
        if value is not None and not value.strip():
            rc.issue(path, "Поле не должно быть пустым или состоять из пробелов")

    nodes: dict[str, dict[str, Any]] = {}
    node_paths: dict[str, str] = {}
    turn_of: dict[str, int] = {}
    scene_nodes: dict[str, dict[str, Any]] = {}
    ending_nodes: dict[str, dict[str, Any]] = {}
    node_approaches: dict[str, dict[str, dict[str, Any]]] = {}
    seen_turns: set[int] = set()
    opening_node: dict[str, Any] | None = None

    for t_idx, turn in enumerate(adventure["turns"]):
        t_path = f"adventure.turns[{t_idx}]"
        number = turn["number"]
        if number in seen_turns:
            rc.issue(f"{t_path}.number", f"Повторяющийся номер хода {number}")
        seen_turns.add(number)
        if number != t_idx:
            rc.issue(f"{t_path}.number", f"Ожидался последовательный номер хода {t_idx}, получен {number}")

        if number == 0 and len(turn["nodes"]) != 1:
            rc.issue(f"{t_path}.nodes", "На ходу 0 должен быть ровно один узел завязки")

        for n_idx, node in enumerate(turn["nodes"]):
            n_path = f"{t_path}.nodes[{n_idx}]"
            nid = node["id"]
            if nid in nodes:
                rc.issue(f"{n_path}.id", f"Повторяющийся ID узла «{nid}»")
            nodes[nid] = node
            node_paths[nid] = n_path
            turn_of[nid] = number

            kind = node["kind"]
            if number == 0 and kind != "opening":
                rc.issue(f"{n_path}.kind", "На ходу 0 допускается только узел с kind='opening'")
            if number > 0 and kind == "opening":
                rc.issue(f"{n_path}.kind", "Узел с kind='opening' допускается только на ходу 0")

            shared = bool(node.get("shared"))
            branch_id = node.get("branch_id")
            if kind == "scene":
                if shared and branch_id is not None:
                    rc.issue(f"{n_path}.branch_id", f"Общий узел «{nid}» не должен указывать branch_id")
                elif not shared and branch_id is None:
                    rc.issue(f"{n_path}.branch_id", f"Сцена «{nid}» должна указывать branch_id или shared=true")
            if branch_id is not None:
                rc.ref(branches, branch_id, f"{n_path}.branch_id")

            if kind == "opening":
                if opening_node is None:
                    opening_node = node
                rc.refs(locations, node["location_ids"], f"{n_path}.location_ids")
                rc.refs(npcs, node["npc_ids"], f"{n_path}.npc_ids")
                if node.get("guide_npc_id") is not None:
                    rc.ref(npcs, node["guide_npc_id"], f"{n_path}.guide_npc_id")
                node_npc_set = set(node["npc_ids"])
                for l_idx, line in enumerate(node["npc_lines"]):
                    l_path = f"{n_path}.npc_lines[{l_idx}].npc_id"
                    rc.ref(npcs, line["npc_id"], l_path)
                    if line["npc_id"] in npcs and line["npc_id"] not in node_npc_set:
                        rc.issue(l_path, f"NPC «{line['npc_id']}» не входит в npc_ids узла «{nid}»")
            elif kind == "scene":
                scene_nodes[nid] = node
                check_optional_text(node, "interaction_context", f"{n_path}.interaction_context")
                rc.refs(locations, node["location_ids"], f"{n_path}.location_ids")
                rc.refs(npcs, node["npc_ids"], f"{n_path}.npc_ids")
                rc.refs(clues, node["clue_ids"], f"{n_path}.clue_ids")
                rc.refs(objects, node["object_ids"], f"{n_path}.object_ids")
                node_npc_set = set(node["npc_ids"])
                for l_idx, line in enumerate(node["npc_lines"]):
                    l_path = f"{n_path}.npc_lines[{l_idx}].npc_id"
                    rc.ref(npcs, line["npc_id"], l_path)
                    if line["npc_id"] in npcs and line["npc_id"] not in node_npc_set:
                        rc.issue(l_path, f"NPC «{line['npc_id']}» не входит в npc_ids узла «{nid}»")

                permitted = {loc_id: locations[loc_id] for loc_id in node["location_ids"] if loc_id in locations}
                ap_map = rc.index(node["approaches"], f"{n_path}.approaches")
                node_approaches[nid] = ap_map
                for a_idx, action in enumerate(node["approaches"]):
                    a_path = f"{n_path}.approaches[{a_idx}]"
                    check_optional_text(action, "activation", f"{a_path}.activation")
                    if action["id"] in RESERVED_APPROACH_IDS:
                        rc.issue(f"{a_path}.id", f"Идентификатор «{action['id']}» зарезервирован")
                    rc.refs(permitted, action["location_ids"], f"{a_path}.location_ids")
                    _check_condition(rc, predicate_tables, action["requires"], f"{a_path}.requires")
                    check_effects(action["on_success"], f"{a_path}.on_success")
                    check_effects(action["on_failure"], f"{a_path}.on_failure")
                    check = action.get("check")
                    if check:
                        check_obj(check, f"{a_path}.check")
                    elif action["on_failure"]:
                        rc.issue(f"{a_path}.on_failure", "Последствия провала требуют проверки")
                fallback = node.get("fallback")
                if fallback is not None:
                    check_obj(fallback["check"], f"{n_path}.fallback.check")
                    check_effects(fallback["on_success"], f"{n_path}.fallback.on_success")
                    check_effects(fallback["on_failure"], f"{n_path}.fallback.on_failure")
                check_effects(node["unmatched"]["on_failure"], f"{n_path}.unmatched.on_failure")
            elif kind == "ending":
                ending_nodes[nid] = node

    if not ending_nodes:
        rc.issue("adventure.turns", "В графе должен быть хотя бы один финал (kind='ending')")

    start = adventure["initial_state"]
    if start.get("node_id") is not None:
        if opening_node and start["node_id"] != opening_node["id"]:
            rc.issue("adventure.initial_state.node_id", "Стартовый node_id должен совпадать с завязкой хода 0")
        elif opening_node is None:
            rc.ref(nodes, start["node_id"], "adventure.initial_state.node_id")
    rc.ref(locations, start["location_id"], "adventure.initial_state.location_id")
    if opening_node and start["location_id"] not in opening_node["location_ids"]:
        rc.issue("adventure.initial_state.location_id", "Стартовая локация должна входить в узел завязки")
    for key, table in (("existing_fact_ids", facts), ("revealed_clue_ids", clues), ("party_item_ids", items)):
        rc.refs(table, start[key], f"adventure.initial_state.{key}")

    def resolve_node_action(node_id: str, approach_id: str, path: str) -> dict[str, Any] | None:
        node = rc.ref(scene_nodes, node_id, f"{path}.node_id")
        if node is None:
            return None
        if approach_id == "$improvised":
            fb = node.get("fallback")
            if fb is None:
                rc.issue(f"{path}.approach_id", f"В узле «{node_id}» не задан fallback ($improvised)")
            return fb
        if approach_id == "$unmatched":
            return {"on_success": [], "on_failure": node["unmatched"]["on_failure"]}
        options = node_approaches.get(node_id, {})
        return rc.ref(options, approach_id, f"{path}.approach_id")

    rc.ref(quests, adventure["main_quest_id"], "adventure.main_quest_id")
    for i, quest in enumerate(adventure["quests"]):
        rc.refs(tasks, quest["task_ids"], f"adventure.quests[{i}].task_ids")
    for i, task in enumerate(adventure["tasks"]):
        path = f"adventure.tasks[{i}]"
        _check_condition(rc, predicate_tables, task["completion"], f"{path}.completion", required=True)
        rc.index(task["routes"], f"{path}.routes")
        for j, route in enumerate(task["routes"]):
            for k, step in enumerate(route["steps"]):
                resolve_node_action(step["node_id"], step["approach_id"], f"{path}.routes[{j}].steps[{k}]")
    for i, clue in enumerate(adventure["clues"]):
        path = f"adventure.clues[{i}]"
        rc.ref(facts, clue["fact_id"], f"{path}.fact_id")
        for j, source in enumerate(clue["sources"]):
            field = f"{path}.sources[{j}]"
            action = resolve_node_action(source["node_id"], source["approach_id"], field)
            if action is not None:
                effects_list = list(action.get("on_success") or []) + list(action.get("on_failure") or [])
                if not any(eff["kind"] == "reveal_clue" and eff["target_id"] == clue["id"] for eff in effects_list):
                    rc.issue(field, f"Способ не раскрывает улику «{clue['id']}»")

    # Validate transitions: exact +1 turn, valid triggers, uniqueness, and completeness.
    seen_triggers: dict[tuple[str, str, str | None], int] = {}
    edges: dict[str, list[str]] = {}
    failure_sources: set[tuple[str, str, str]] = set()
    for i, tr in enumerate(adventure["transitions"]):
        path = f"adventure.transitions[{i}]"
        src_id = tr["from_node_id"]
        dst_id = tr["to_node_id"]
        src_node = rc.ref(nodes, src_id, f"{path}.from_node_id")
        dst_node = rc.ref(nodes, dst_id, f"{path}.to_node_id")
        trig = tr["trigger"]

        if src_node and dst_node:
            if src_node["kind"] == "ending":
                rc.issue(f"{path}.from_node_id", f"Финал «{src_id}» не может иметь исходящих переходов")
            if turn_of[dst_id] != turn_of[src_id] + 1:
                rc.issue(
                    f"{path}.to_node_id",
                    f"Переход из «{src_id}» (ход {turn_of[src_id]}) в «{dst_id}» (ход {turn_of[dst_id]}) "
                    f"должен вести ровно на один ход вперёд",
                )

            if src_node["kind"] == "opening":
                if trig["kind"] != "ready":
                    rc.issue(f"{path}.trigger", f"Из завязки «{src_id}» допускается только триггер ready")
                key = (src_id, "ready", None)
                if key in seen_triggers:
                    rc.issue(path, f"Дублирующийся переход ready из узла «{src_id}»")
                else:
                    seen_triggers[key] = i
            elif src_node["kind"] == "scene":
                if trig["kind"] != "approach":
                    rc.issue(f"{path}.trigger", f"Из сцены «{src_id}» требуется триггер approach")
                else:
                    ap_id = trig["approach_id"]
                    outcome = trig["outcome"]
                    if ap_id == "$improvised":
                        if src_node.get("fallback") is None:
                            rc.issue(
                                f"{path}.trigger.approach_id",
                                f"В узле «{src_id}» нет fallback для $improvised",
                            )
                    elif ap_id == "$unmatched":
                        if outcome != "failure":
                            rc.issue(
                                f"{path}.trigger.outcome",
                                f"Триггер $unmatched в узле «{src_id}» допускает только исход failure",
                            )
                    else:
                        ap = node_approaches.get(src_id, {}).get(ap_id)
                        if ap is None:
                            rc.issue(
                                f"{path}.trigger.approach_id",
                                f"Способ «{ap_id}» отсутствует в узле «{src_id}»",
                            )
                        elif not ap.get("check") and outcome == "failure":
                            rc.issue(
                                f"{path}.trigger.outcome",
                                f"Автоматический способ «{ap_id}» в узле «{src_id}» не может иметь исход failure",
                            )

                    key = (src_id, ap_id, outcome)
                    if key in seen_triggers:
                        rc.issue(
                            path,
                            f"Дублирующаяся стрелка из узла «{src_id}» для ({ap_id}, {outcome})",
                        )
                    else:
                        seen_triggers[key] = i
                    if outcome == "failure":
                        failure_sources.add((src_id, ap_id, dst_id))

        edges.setdefault(src_id, []).append(dst_id)

    # Check completeness of required outgoing transitions for every opening and scene node.
    for t_idx, turn in enumerate(adventure["turns"]):
        for n_idx, node in enumerate(turn["nodes"]):
            nid = node["id"]
            n_path = f"adventure.turns[{t_idx}].nodes[{n_idx}]"
            if node["kind"] == "opening":
                if (nid, "ready", None) not in seen_triggers:
                    rc.issue("adventure.transitions", f"Отсутствует переход ready из завязки «{nid}»")
            elif node["kind"] == "scene":
                for a_idx, action in enumerate(node["approaches"]):
                    ap_id = action["id"]
                    if (nid, ap_id, "success") not in seen_triggers:
                        rc.issue(
                            f"{n_path}.approaches[{a_idx}]",
                            f"В узле «{nid}» отсутствует переход для ({ap_id}, success)",
                        )
                    if action.get("check") and (nid, ap_id, "failure") not in seen_triggers:
                        rc.issue(
                            f"{n_path}.approaches[{a_idx}]",
                            f"В узле «{nid}» отсутствует переход для ({ap_id}, failure)",
                        )
                if node.get("fallback") is not None:
                    for outcome in ("success", "failure"):
                        if (nid, "$improvised", outcome) not in seen_triggers:
                            rc.issue(
                                f"{n_path}.fallback",
                                f"В узле «{nid}» отсутствует переход для ($improvised, {outcome})",
                            )
                if (nid, "$unmatched", "failure") not in seen_triggers:
                    rc.issue(
                        f"{n_path}.unmatched",
                        f"В узле «{nid}» отсутствует переход для ($unmatched, failure)",
                    )

                # Validate retry_of links: must come from a failure transition and strictly increase difficulty.
                for a_idx, action in enumerate(node["approaches"]):
                    retry_of = action.get("retry_of")
                    if not retry_of:
                        continue
                    r_path = f"{n_path}.approaches[{a_idx}].retry_of"
                    prev_nid = retry_of["node_id"]
                    prev_ap_id = retry_of["approach_id"]
                    prev_node = rc.ref(scene_nodes, prev_nid, f"{r_path}.node_id")
                    prev_action = None
                    if prev_node is not None:
                        if prev_ap_id == "$improvised":
                            prev_action = prev_node.get("fallback")
                            if prev_action is None:
                                rc.issue(f"{r_path}.approach_id", f"В узле «{prev_nid}» нет fallback для $improvised")
                        else:
                            prev_action = rc.ref(node_approaches.get(prev_nid, {}), prev_ap_id, f"{r_path}.approach_id")
                    if (prev_nid, prev_ap_id, nid) not in failure_sources:
                        rc.issue(
                            r_path,
                            f"Повтор в узле «{nid}» должен вестись по стрелке failure из ({prev_nid}, {prev_ap_id})",
                        )
                    cur_check = action.get("check")
                    prev_check = prev_action.get("check") if prev_action else None
                    if not cur_check or not prev_check:
                        rc.issue(
                            f"{n_path}.approaches[{a_idx}].check",
                            f"Повторная попытка в узле «{nid}» и исходный способ должны иметь проверку",
                        )
                    elif cur_check["difficulty"] <= prev_check["difficulty"]:
                        rc.issue(
                            f"{n_path}.approaches[{a_idx}].check.difficulty",
                            f"В узле «{nid}» сложность повтора ({cur_check['difficulty']}) должна быть выше исходной "
                            f"({prev_check['difficulty']})",
                        )

    # Node & ending reachability from turn 0 opening node.
    reachable: set[str] = set()
    if opening_node is not None:
        pending = [opening_node["id"]]
        while pending:
            cur = pending.pop()
            if cur not in reachable:
                reachable.add(cur)
                pending.extend(edges.get(cur, ()))
        for nid in nodes:
            if nid not in reachable:
                rc.issue(f"{node_paths[nid]}.id", f"Узел «{nid}» недостижим из стартовой завязки")
        if not any(nid in reachable for nid in ending_nodes):
            rc.issue("adventure.transitions", "Из завязки должен быть маршрут хотя бы к одному финалу")

    if not rc.issues:
        _check_playable_routes(rc, world, adventure, nodes)

    return rc.issues
