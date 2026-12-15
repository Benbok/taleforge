"""Обратные индексы и структурные зависимости графа v2 для анализа B/A.

Структурная достижимость здесь считается только по рёбрам transitions и не
подменяет реальную проходимость из validate_references_v2/_check_playable_routes.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from app.core.authoring.graph_edit.changes import format_path


@dataclass
class ActionInfo:
    node_id: str
    approach_id: str
    kind: str  # approach | fallback | unmatched
    check: dict[str, Any] | None
    on_success: list[dict[str, Any]]
    on_failure: list[dict[str, Any]]
    from_fallback_in_nodes: bool = False

    def allowed_outcomes(self) -> list[str]:
        if self.kind == "unmatched":
            return ["failure"]
        if self.kind == "fallback":
            return ["success", "failure"] if isinstance(self.check, dict) else ["success"]
        return ["success", "failure"] if isinstance(self.check, dict) else ["success"]

    def effects_for(self, outcome: str) -> list[dict[str, Any]]:
        if outcome == "success":
            return self.on_success
        if outcome == "failure":
            return self.on_failure
        return []


@dataclass
class GraphIndex:
    document: dict[str, Any]
    nodes_by_id: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    nodes: list[dict[str, Any]] = field(default_factory=list)
    transitions: list[dict[str, Any]] = field(default_factory=list)
    transitions_by_id: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    outgoing: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    incoming: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: defaultdict(list))
    clues: list[dict[str, Any]] = field(default_factory=list)
    tasks: list[dict[str, Any]] = field(default_factory=list)
    duplicate_approach_ids: dict[str, list[str]] = field(default_factory=dict)
    _approach_cache: dict[int, dict[str, dict[str, Any]]] = field(default_factory=dict)
    _available_cache: dict[str | None, list[dict[str, Any]]] = field(default_factory=dict)
    _targets_by_turn: dict[int, list[dict[str, Any]]] | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        adventure = self.document.get("adventure") if isinstance(self.document, dict) else None
        if not isinstance(adventure, dict):
            adventure = {}
        turns = adventure.get("turns")
        if isinstance(turns, list):
            for turn_index, turn in enumerate(turns):
                if not isinstance(turn, dict):
                    continue
                number = turn.get("number")
                nodes = turn.get("nodes")
                if not isinstance(nodes, list):
                    continue
                for node_index, node in enumerate(nodes):
                    if not isinstance(node, dict):
                        continue
                    record = {
                        "turn_number": number,
                        "turn_index": turn_index,
                        "node_index": node_index,
                        "node": node,
                        "path": (
                            f"adventure.turns[{turn_index}].nodes[{node_index}]"
                        ),
                    }
                    self.nodes.append(record)
                    node_id = node.get("id")
                    if isinstance(node_id, str):
                        self.nodes_by_id.setdefault(node_id, []).append(record)
                        if node.get("kind") == "scene":
                            approaches = node.get("approaches")
                            if isinstance(approaches, list):
                                counts: dict[str, int] = defaultdict(int)
                                action_map: dict[str, dict[str, Any]] = {}
                                for approach in approaches:
                                    if isinstance(approach, dict) and isinstance(approach.get("id"), str):
                                        counts[approach["id"]] += 1
                                        action_map.setdefault(approach["id"], approach)
                                self._approach_cache[id(node)] = action_map
                                duplicates = sorted(
                                    identifier for identifier, count in counts.items() if count > 1
                                )
                                if duplicates:
                                    self.duplicate_approach_ids[node_id] = duplicates

        raw_transitions = adventure.get("transitions")
        if isinstance(raw_transitions, list):
            for index, transition in enumerate(raw_transitions):
                if not isinstance(transition, dict):
                    continue
                record = {
                    "index": index,
                    "transition": transition,
                    "id": transition.get("id"),
                    "path": f"adventure.transitions[{index}]",
                }
                self.transitions.append(record)
                transition_id = transition.get("id")
                if isinstance(transition_id, str):
                    self.transitions_by_id.setdefault(transition_id, []).append(record)
                from_id = transition.get("from_node_id")
                to_id = transition.get("to_node_id")
                if isinstance(from_id, str):
                    self.outgoing[from_id].append(record)
                if isinstance(to_id, str):
                    self.incoming[to_id].append(record)

        raw_clues = adventure.get("clues")
        if isinstance(raw_clues, list):
            self.clues = [clue for clue in raw_clues if isinstance(clue, dict)]
        raw_tasks = adventure.get("tasks")
        if isinstance(raw_tasks, list):
            self.tasks = [task for task in raw_tasks if isinstance(task, dict)]

    def scene_node_record(self, node_id: str) -> dict[str, Any] | None:
        records = self.nodes_by_id.get(node_id) or []
        for record in records:
            if record["node"].get("kind") == "scene":
                return record
        return None

    def unique_scene_node(self, node_id: str) -> dict[str, Any] | None:
        records = self.nodes_by_id.get(node_id) or []
        if len(records) != 1:
            return None
        node = records[0]["node"]
        return node if node.get("kind") == "scene" else None

    def _actions(self, node: dict[str, Any]) -> dict[str, dict[str, Any]]:
        key = id(node)
        cached = self._approach_cache.get(key)
        if cached is not None:
            return cached
        result: dict[str, dict[str, Any]] = {}
        approaches = node.get("approaches")
        if isinstance(approaches, list):
            for approach in approaches:
                if isinstance(approach, dict) and isinstance(approach.get("id"), str):
                    result.setdefault(approach["id"], approach)
        self._approach_cache[key] = result
        return result

    def resolve_action(self, node_id: str, approach_id: str) -> ActionInfo | None:
        node = self.unique_scene_node(node_id)
        if node is None:
            return None
        if approach_id == "$improvised":
            fallback = node.get("fallback")
            if not isinstance(fallback, dict):
                return None
            check = fallback.get("check")
            on_success = fallback.get("on_success")
            on_failure = fallback.get("on_failure")
            return ActionInfo(
                node_id=node_id,
                approach_id="$improvised",
                kind="fallback",
                check=check if isinstance(check, dict) else None,
                on_success=on_success if isinstance(on_success, list) else [],
                on_failure=on_failure if isinstance(on_failure, list) else [],
            )
        if approach_id == "$unmatched":
            unmatched = node.get("unmatched")
            if not isinstance(unmatched, dict):
                return None
            on_failure = unmatched.get("on_failure")
            return ActionInfo(
                node_id=node_id,
                approach_id="$unmatched",
                kind="unmatched",
                check=None,
                on_success=[],
                on_failure=on_failure if isinstance(on_failure, list) else [],
            )
        if approach_id in self.duplicate_approach_ids.get(node_id, []):
            return None
        approach = self._actions(node).get(approach_id)
        if approach is None:
            return None
        check = approach.get("check")
        on_success = approach.get("on_success")
        on_failure = approach.get("on_failure")
        return ActionInfo(
            node_id=node_id,
            approach_id=approach_id,
            kind="approach",
            check=check if isinstance(check, dict) else None,
            on_success=on_success if isinstance(on_success, list) else [],
            on_failure=on_failure if isinstance(on_failure, list) else [],
        )

    def available_actions(self, *, only_node_id: str | None = None) -> list[dict[str, Any]]:
        """Список реально доступных действий/исходов из этого снимка (без выбора за автора)."""
        if only_node_id in self._available_cache:
            return self._available_cache[only_node_id]
        result: list[dict[str, Any]] = []
        node_ids = sorted(
            node_id
            for node_id, records in self.nodes_by_id.items()
            if any(record["node"].get("kind") == "scene" for record in records)
            and len(records) == 1
        )
        if only_node_id is not None:
            node_ids = [node_id for node_id in node_ids if node_id == only_node_id]
        for node_id in node_ids:
            node = self.unique_scene_node(node_id)
            if node is None:
                continue
            approaches = node.get("approaches")
            if isinstance(approaches, list):
                approach_ids = sorted(
                    {
                        approach["id"]
                        for approach in approaches
                        if isinstance(approach, dict)
                        and isinstance(approach.get("id"), str)
                        and approach["id"] not in self.duplicate_approach_ids.get(node_id, [])
                    }
                )
            else:
                approach_ids = []
            for approach_id in approach_ids:
                info = self.resolve_action(node_id, approach_id)
                if info is None:
                    continue
                outcomes = sorted(info.allowed_outcomes())
                result.append(
                    {
                        "node_id": node_id,
                        "approach_id": approach_id,
                        "outcomes": outcomes,
                        "has_check": isinstance(info.check, dict),
                        "difficulty": (
                            info.check.get("difficulty")
                            if isinstance(info.check, dict)
                            and isinstance(info.check.get("difficulty"), int)
                            else None
                        ),
                    }
                )
            if isinstance(node.get("fallback"), dict):
                info = self.resolve_action(node_id, "$improvised")
                if info is not None:
                    result.append(
                        {
                            "node_id": node_id,
                            "approach_id": "$improvised",
                            "outcomes": sorted(info.allowed_outcomes()),
                            "has_check": isinstance(info.check, dict),
                            "difficulty": (
                                info.check.get("difficulty")
                                if isinstance(info.check, dict)
                                and isinstance(info.check.get("difficulty"), int)
                                else None
                            ),
                        }
                    )
            if isinstance(node.get("unmatched"), dict):
                info = self.resolve_action(node_id, "$unmatched")
                if info is not None:
                    result.append(
                        {
                            "node_id": node_id,
                            "approach_id": "$unmatched",
                            "outcomes": sorted(info.allowed_outcomes()),
                            "has_check": False,
                            "difficulty": None,
                        }
                    )
        result.sort(key=lambda item: (item["node_id"], item["approach_id"]))
        self._available_cache[only_node_id] = result
        return result

    def allowed_targets(self, source_node_id: str) -> list[dict[str, Any]]:
        """Существующие узлы ровно следующего хода — только из снимка."""
        record = self.scene_node_record(source_node_id)
        if record is None:
            return []
        turn_number = record["turn_number"]
        if type(turn_number) is not int:
            return []
        if self._targets_by_turn is None:
            targets_by_turn: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for node_id, records in sorted(self.nodes_by_id.items()):
                if len(records) != 1:
                    continue
                target = records[0]
                turn = target["turn_number"]
                kind = target["node"].get("kind")
                if type(turn) is int and kind in ("scene", "ending"):
                    targets_by_turn[turn].append({"node_id": node_id, "turn": turn, "kind": kind})
            self._targets_by_turn = targets_by_turn
        return self._targets_by_turn.get(turn_number + 1, [])

    def find_turn(self, node_id: str) -> int | None:
        record = self.nodes_by_id.get(node_id)
        if not record or len(record) != 1:
            return None
        value = record[0]["turn_number"]
        return value if isinstance(value, int) else None

    def retry_references(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for record in self.nodes:
            node = record["node"]
            if node.get("kind") != "scene" or not isinstance(node.get("id"), str):
                continue
            node_id = node["id"]
            approaches = node.get("approaches")
            if not isinstance(approaches, list):
                continue
            for approach_index, approach in enumerate(approaches):
                if not isinstance(approach, dict) or not isinstance(approach.get("id"), str):
                    continue
                retry = approach.get("retry_of")
                if not isinstance(retry, dict):
                    continue
                result.append(
                    {
                        "node_id": node_id,
                        "approach_id": approach["id"],
                        "approach_index": approach_index,
                        "node_record": record,
                        "retry_node_id": retry.get("node_id"),
                        "retry_approach_id": retry.get("approach_id"),
                    }
                )
        return result

    def structural_reachable_nodes(self) -> set[str]:
        """Структурная достижимость по переходам с разрешимыми в этом снимке триггерами.

        Учитываются только переходы, чей триггер ссылается на существующий способ
        (или fallback/$unmatched) и допустимый для него исход. Это по-прежнему не
        симуляция игры: проверки requires, предметы, улики и прочие условия не
        вычисляются.
        """
        opening_ids = [
            node_id for node_id, records in self.nodes_by_id.items()
            if len(records) == 1 and records[0]["node"].get("kind") == "opening"
        ]
        if len(opening_ids) != 1:
            return set()
        opening_id = opening_ids[0]
        edges: dict[str, set[str]] = defaultdict(set)
        for record in self.transitions:
            transition = record["transition"]
            from_id = transition.get("from_node_id")
            to_id = transition.get("to_node_id")
            if not isinstance(from_id, str) or not isinstance(to_id, str):
                continue
            from_turn, to_turn = self.find_turn(from_id), self.find_turn(to_id)
            if from_turn is None or to_turn != from_turn + 1:
                continue
            trigger = transition.get("trigger")
            if not isinstance(trigger, dict):
                continue
            kind = trigger.get("kind")
            if kind == "ready":
                if from_id == opening_id:
                    edges[from_id].add(to_id)
                continue
            if kind != "approach":
                continue
            approach_id = trigger.get("approach_id")
            outcome = trigger.get("outcome")
            if not isinstance(approach_id, str) or not isinstance(outcome, str):
                continue
            action = self.resolve_action(from_id, approach_id)
            if action is None:
                continue
            if outcome not in action.allowed_outcomes():
                continue
            edges[from_id].add(to_id)
        reachable: set[str] = set()
        pending = [opening_id]
        while pending:
            current = pending.pop()
            if current in reachable:
                continue
            reachable.add(current)
            pending.extend(edges.get(current, ()))
        return reachable

    def ending_nodes(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for node_id in sorted(self.nodes_by_id):
            records = self.nodes_by_id[node_id]
            if len(records) != 1:
                continue
            record = records[0]
            if record["node"].get("kind") == "ending":
                result.append(record)
        return result


_KNOWN_ACTION_REF_KEYS = {
    "approach_id",
}


def _is_known_action_reference(tokens: list[str | int]) -> bool:
    if (
        len(tokens) == 4
        and tokens[0] == "adventure"
        and tokens[1] == "transitions"
        and isinstance(tokens[2], int)
        and tokens[3] == "trigger"
    ):
        return True
    if (
        len(tokens) == 5
        and tokens[0] == "adventure"
        and tokens[1] == "clues"
        and isinstance(tokens[2], int)
        and tokens[3] == "sources"
        and isinstance(tokens[4], int)
    ):
        return True
    if (
        len(tokens) == 7
        and tokens[0] == "adventure"
        and tokens[1] == "tasks"
        and isinstance(tokens[2], int)
        and tokens[3] == "routes"
        and isinstance(tokens[4], int)
        and tokens[5] == "steps"
        and isinstance(tokens[6], int)
    ):
        return True
    if (
        len(tokens) == 8
        and tokens[0] == "adventure"
        and tokens[1] == "turns"
        and isinstance(tokens[2], int)
        and tokens[3] == "nodes"
        and isinstance(tokens[4], int)
        and tokens[5] == "approaches"
        and isinstance(tokens[6], int)
        and tokens[7] == "retry_of"
    ):
        return True
    return False


def find_unhandled_action_references(
    document: dict[str, Any], affected_approach_ids: set[str]
) -> list[str]:
    """Ищет ссылки на затронутые способы вне известных validate_references_v2 мест.

    Неизвестная затронутая связь должна блокировать автоматизацию отдельным
    конфликтом, а не теряться.
    """
    if not affected_approach_ids:
        return []
    found: list[str] = []
    stack: list[tuple[Any, tuple[str | int, ...]]] = [(document, ())]
    while stack:
        current, tokens = stack.pop()
        if isinstance(current, dict):
            approach_id = current.get("approach_id")
            if isinstance(approach_id, str) and approach_id in affected_approach_ids:
                if not _is_known_action_reference(list(tokens)):
                    found.append(format_path(tokens + ("approach_id",)))
            for key, child in current.items():
                if isinstance(child, (dict, list)):
                    stack.append((child, tokens + (key,)))
        elif isinstance(current, list):
            for index, child in enumerate(current):
                if isinstance(child, (dict, list)):
                    stack.append((child, tokens + (index,)))
    return sorted(set(found))
