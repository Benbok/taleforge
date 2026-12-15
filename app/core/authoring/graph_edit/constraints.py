"""Resolve authorized decisions against the immutable analysis, not client options."""

import json
from collections import Counter
from collections.abc import Sequence
from typing import Any

from app.core.authoring.graph_edit.dependencies import GraphIndex
from app.core.authoring.graph_edit.operations import (
    AddEnding,
    AddTransition,
    AddTransitionDecision,
    ExistingTarget,
    GraphOperation,
    ManualDecision,
    NewEndingTarget,
    RebindClueSource,
    RebindClueSourceDecision,
    RebindRouteStep,
    RebindRouteStepDecision,
    RebindTransition,
    RebindTransitionDecision,
    RemoveTransition,
    RemoveTransitionDecision,
)


class TransactionConflict(ValueError):
    """An author decision cannot be staged against this working snapshot."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "transaction_conflict",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


def _resolves_transition(index: GraphIndex, transition: dict[str, Any]) -> bool:
    if not isinstance(transition, dict):
        return False
    source = transition.get("from_node_id")
    destination = transition.get("to_node_id")
    if not isinstance(source, str) or not isinstance(destination, str):
        return False
    from_turn = index.find_turn(source)
    if from_turn is None or index.find_turn(destination) != from_turn + 1:
        return False
    trigger = transition.get("trigger")
    if not isinstance(trigger, dict):
        return False
    kind = trigger.get("kind")
    if kind == "ready":
        records = index.nodes_by_id.get(source, [])
        return len(records) == 1 and records[0]["node"].get("kind") == "opening"
    if kind != "approach":
        return False
    approach_id = trigger.get("approach_id")
    outcome = trigger.get("outcome")
    if not isinstance(approach_id, str) or not isinstance(outcome, str):
        return False
    action = index.resolve_action(source, approach_id)
    return action is not None and outcome in action.allowed_outcomes()


def _retained_reference_keys(index: GraphIndex) -> list[tuple[str, tuple[str, ...], str, str]]:
    """Existing action references: a readable description, stable key and resolved pair."""
    result: list[tuple[str, tuple[str, ...], str, str]] = []
    for clue in index.clues:
        clue_id = clue.get("id")
        sources = clue.get("sources")
        if not isinstance(clue_id, str) or not isinstance(sources, list):
            continue
        for source in sources:
            if not isinstance(source, dict):
                continue
            node_id, approach_id = source.get("node_id"), source.get("approach_id")
            if isinstance(node_id, str) and isinstance(approach_id, str):
                result.append((
                    f"источник улики «{clue_id}» в сцене «{node_id}» на способ «{approach_id}»",
                    ("clue", clue_id, node_id, approach_id),
                    node_id,
                    approach_id,
                ))
    for step in _iter_route_steps(index):
        result.append((
            f"шаг маршрута «{step['route_id']}» задачи «{step['task_id']}» на способ «{step['approach_id']}»",
            ("route", step["task_id"], step["route_id"], step["node_id"], step["approach_id"]),
            step["node_id"],
            step["approach_id"],
        ))
    for ref in index.retry_references():
        if isinstance(ref["retry_node_id"], str) and isinstance(ref["retry_approach_id"], str):
            result.append((
                f"повтор «{ref['node_id']}»/«{ref['approach_id']}» на способ "
                f"«{ref['retry_node_id']}»/«{ref['retry_approach_id']}»",
                ("retry", ref["node_id"], ref["approach_id"], ref["retry_node_id"], ref["retry_approach_id"]),
                ref["retry_node_id"],
                ref["retry_approach_id"],
            ))
    return result


def _iter_route_steps(index: GraphIndex) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for task in index.tasks:
        task_id = task.get("id") if isinstance(task, dict) else None
        routes = task.get("routes") if isinstance(task, dict) else None
        if not isinstance(task_id, str) or not isinstance(routes, list):
            continue
        for route in routes:
            route_id = route.get("id") if isinstance(route, dict) else None
            raw_steps = route.get("steps") if isinstance(route, dict) else None
            if not isinstance(route_id, str) or not isinstance(raw_steps, list):
                continue
            for step in raw_steps:
                if not isinstance(step, dict):
                    continue
                node_id, approach_id = step.get("node_id"), step.get("approach_id")
                if isinstance(node_id, str) and isinstance(approach_id, str):
                    steps.append({
                        "task_id": task_id, "route_id": route_id, "node_id": node_id, "approach_id": approach_id,
                    })
    return steps


def _transition_signature(transition: dict[str, Any]) -> str:
    try:
        return json.dumps(transition, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return repr(transition)


def _retained_transitions(before: GraphIndex, after: GraphIndex) -> list[dict[str, Any]]:
    """Неизменённые записи переходов, присутствующие и до, и после правки.

    Сравнение по содержимому на уровне вхождений: переход с повторяющимся ID или
    без строкового ID тоже проверяется, если его целевая запись стала разрешимой.
    """
    retained: list[dict[str, Any]] = []
    remaining = Counter(_transition_signature(record["transition"]) for record in after.transitions)
    for record in before.transitions:
        signature = _transition_signature(record["transition"])
        if remaining.get(signature, 0) <= 0:
            continue
        remaining[signature] -= 1
        retained.append(record["transition"])
    return retained


def guard_retained_transition_bindings(before: dict[str, Any], candidate: dict[str, Any]) -> None:
    """Unchanged references must not silently become valid because an entity was added."""
    baseline, after = GraphIndex(before), GraphIndex(candidate)
    for transition in _retained_transitions(baseline, after):
        if _resolves_transition(after, transition) and not _resolves_transition(baseline, transition):
            transition_id = transition.get("id")
            raise TransactionConflict(
                f"Правка активирует существующий переход «{transition_id}» без отдельного решения. "
                "Измените назначение или согласуйте связь в режиме «Документ целиком».",
                code="retained_binding_activated",
                details={"transition_id": transition_id},
            )
    before_keys = Counter(key for _, key, _, _ in _retained_reference_keys(baseline))
    for label, key, node_id, approach_id in _retained_reference_keys(after):
        if before_keys.get(key, 0) <= 0:
            continue
        before_keys[key] -= 1
        if baseline.resolve_action(node_id, approach_id) is None and after.resolve_action(node_id, approach_id):
            raise TransactionConflict(
                f"Правка активирует существующую связь ({label}) без отдельного решения. "
                "Измените связь или согласуйте её в режиме «Документ целиком».",
                code="retained_binding_activated",
                details={"node_id": node_id, "approach_id": approach_id},
            )


def _operation_sort_key(operation: GraphOperation) -> tuple[Any, ...]:
    if isinstance(operation, AddEnding):
        return (0, operation.turn, operation.target.node_id)
    if isinstance(operation, RemoveTransition):
        return (1, operation.transition_id)
    if isinstance(operation, RebindTransition):
        return (2, operation.transition_id, operation.approach_id, operation.outcome, operation.to_node_id)
    if isinstance(operation, AddTransition):
        return (
            3,
            operation.transition_id,
            operation.from_node_id,
            operation.approach_id,
            operation.outcome,
            operation.to_node_id,
        )
    if isinstance(operation, RebindRouteStep):
        return (
            4,
            operation.task_id,
            operation.route_id,
            operation.expected.node_id,
            operation.expected.approach_id,
            operation.approach_id,
        )
    if isinstance(operation, RebindClueSource):
        return (
            5,
            operation.clue_id,
            operation.expected.node_id,
            operation.expected.approach_id,
            operation.approach_id,
            operation.outcome,
        )
    return (99,)


def _unique_by_id(records: list[dict[str, Any]], identifier: str) -> dict[str, Any]:
    matches = [r for r in records if r.get("id") == identifier]
    if len(matches) != 1:
        raise TransactionConflict("Связанный объект нельзя однозначно найти по ID.", code="ambiguous_entity")
    return matches[0]


def _compile_reference_edit(
    index: GraphIndex,
    node_id: str,
    conflict: dict[str, Any],
    decision: RebindClueSourceDecision | RebindRouteStepDecision,
    claimed: set[tuple[str, ...]],
) -> RebindClueSource | RebindRouteStep:
    entity = conflict["entity"]
    if decision.expected.model_dump() != {"node_id": node_id, "approach_id": entity.get("approach_id")}:
        raise TransactionConflict("Старая ссылка не совпадает со снимком.", code="stale_expected_reference")
    action = index.resolve_action(node_id, decision.approach_id)
    if action is None:
        raise TransactionConflict("Выбранный способ недоступен в редактируемой сцене.", code="invalid_action")
    if isinstance(decision, RebindRouteStepDecision):
        if conflict["code"] != "route_step_missing_action":
            raise TransactionConflict(
                "Решение не соответствует конфликту шага маршрута.",
                code="operation_conflict_mismatch",
            )
        task_id, route_id = entity["task_id"], entity["route_id"]
        task = _unique_by_id(index.tasks, task_id)
        entries = _unique_by_id(task["routes"], route_id)["steps"]
        scope = ("route", task_id, route_id)
        operation = RebindRouteStep(
            task_id=task_id, route_id=route_id, expected=decision.expected, approach_id=decision.approach_id,
        )
    else:
        if conflict["code"] not in {
            "clue_source_missing_action", "clue_source_not_revealed", "clue_effect_outcome_changed",
        }:
            raise TransactionConflict(
                "Решение не соответствует конфликту источника улики.",
                code="operation_conflict_mismatch",
            )
        if decision.outcome not in action.allowed_outcomes():
            raise TransactionConflict("Этот исход недоступен для источника улики.", code="invalid_outcome")
        clue_id = entity["clue_id"]
        entries = _unique_by_id(index.clues, clue_id)["sources"]
        scope = ("clue", clue_id)
        add_effect = not any(
            e.get("kind") == "reveal_clue" and e.get("target_id") == clue_id
            for e in action.effects_for(decision.outcome)
        )
        if add_effect and (not decision.allow_add_effect or action.kind != "approach"):
            raise TransactionConflict(
                "Явно согласуйте добавление эффекта улики на выбранный исход.",
                code="clue_effect_consent_required",
            )
        operation = RebindClueSource(
            clue_id=clue_id, expected=decision.expected, approach_id=decision.approach_id, outcome=decision.outcome,
            add_effect=add_effect, effect_field="on_success" if decision.outcome == "success" else "on_failure",
        )
    references = [r.get("approach_id") for r in entries if r.get("node_id") == node_id]
    if references.count(decision.expected.approach_id) != 1:
        raise TransactionConflict("Старая ссылка отсутствует или неоднозначна.", code="stale_expected_reference")
    key = (*scope, decision.approach_id)
    if key in claimed or (decision.approach_id != decision.expected.approach_id and decision.approach_id in references):
        raise TransactionConflict("Новая ссылка дублирует другую связь.", code="duplicate_reference")
    claimed.add(key)
    return operation


def _missing_transition_keys(
    analysis: dict[str, Any],
) -> dict[tuple[str, str], str]:
    return {
        (conflict["entity"]["approach_id"], conflict["entity"]["outcome"]): conflict["key"]
        for conflict in analysis["conflicts"]
        if conflict["code"] == "missing_transition"
        and conflict["entity"].get("node_id") == analysis["node_id"]
    }


def resolved_author_conflict_keys(
    analysis: dict[str, Any], decisions: Sequence[ManualDecision],
) -> set[str]:
    """Keys consumed by already validated decisions, including a rebind's missing exit."""
    resolved = {decision.conflict_key for decision in decisions}
    if any(isinstance(decision, RebindTransitionDecision) for decision in decisions):
        missing = _missing_transition_keys(analysis)
        for decision in decisions:
            if isinstance(decision, RebindTransitionDecision):
                key = missing.get((decision.approach_id, decision.outcome))
                if key is not None:
                    resolved.add(key)
    return resolved


def compile_transition_operations(
    author_document: dict[str, Any],
    analysis: dict[str, Any],
    decisions: Sequence[ManualDecision],
    *,
    require_all_resolved: bool = True,
) -> list[GraphOperation]:
    node_id = analysis["node_id"]
    index = GraphIndex(author_document)
    turn = index.find_turn(node_id)
    if turn is None or index.unique_scene_node(node_id) is None:
        raise TransactionConflict("Сцену нельзя однозначно найти в рабочем графе.", code="invalid_scene")
    next_turn = turn + 1
    turns = author_document["adventure"]["turns"]
    has_next_turn = sum(t["number"] == next_turn for t in turns) == 1
    conflicts = {c["key"]: c for c in analysis["conflicts"]}
    existing_targets = {target["node_id"] for target in index.allowed_targets(node_id)}
    existing_transitions = set(index.transitions_by_id)
    endings: dict[str, AddEnding] = {}
    transitions: list[GraphOperation] = []
    changed_transitions: set[str] = set()
    claimed_references: set[tuple[str, ...]] = set()
    missing_keys = _missing_transition_keys(analysis)

    def resolve_target(target: ExistingTarget | NewEndingTarget) -> str:
        if isinstance(target, NewEndingTarget):
            if not has_next_turn or target.node_id in index.nodes_by_id:
                raise TransactionConflict(
                    "Новый финал требует свободного ID и существующего следующего хода.",
                    code="invalid_target",
                )
            ending = AddEnding(turn=next_turn, target=target)
            if endings.setdefault(target.node_id, ending) != ending:
                raise TransactionConflict(
                    "Для одного нового финала заданы разные значения.",
                    code="duplicate_new_ending",
                )
        elif target.node_id not in existing_targets:
            raise TransactionConflict(
                "Цель должна быть существующим узлом следующего хода.",
                code="invalid_target",
            )
        return target.node_id

    def claim_missing(approach_id: str, outcome: str) -> None:
        key = missing_keys.get((approach_id, outcome))
        if key is None or key not in conflicts:
            raise TransactionConflict(
                "Для выбранного исхода нет свободной несогласованной связи.",
                code="outcome_not_missing",
            )
        action = index.resolve_action(node_id, approach_id)
        if action is None or outcome not in action.allowed_outcomes():
            raise TransactionConflict(
                "Этот исход недоступен для способа в выбранной сцене.",
                code="invalid_outcome",
            )
        del conflicts[key]

    for decision in decisions:
        try:
            conflict = conflicts.get(decision.conflict_key)
            if conflict is None or conflict["entity"].get("node_id") != node_id:
                raise TransactionConflict(
                    "Решение не соответствует нерешённой связи этого снимка.",
                    code="unknown_conflict_key",
                )
            entity = conflict["entity"]
            if isinstance(decision, RebindClueSourceDecision | RebindRouteStepDecision):
                transitions.append(_compile_reference_edit(index, node_id, conflict, decision, claimed_references))
                del conflicts[decision.conflict_key]
                continue
            if isinstance(decision, AddTransitionDecision):
                if conflict["code"] != "missing_transition":
                    raise TransactionConflict(
                        "Добавление разрешено только для отсутствующего перехода.",
                        code="operation_conflict_mismatch",
                    )
                if decision.transition_id in existing_transitions:
                    raise TransactionConflict(
                        "Идентификатор перехода уже занят.",
                        code="duplicate_transition_id",
                    )
                existing_transitions.add(decision.transition_id)
                claim_missing(entity["approach_id"], entity["outcome"])
                transitions.append(AddTransition(
                    transition_id=decision.transition_id,
                    from_node_id=node_id,
                    approach_id=entity["approach_id"],
                    outcome=entity["outcome"],
                    to_node_id=resolve_target(decision.target),
                ))
                continue
            if conflict["code"] not in {
                "transition_missing_action", "transition_outcome_invalid", "transition_trigger_invalid",
            }:
                raise TransactionConflict(
                    "Изменять можно только переход с выявленной проблемой.",
                    code="operation_conflict_mismatch",
                )
            transition_id = entity["transition_id"]
            records = index.transitions_by_id.get(transition_id, [])
            if len(records) != 1 or transition_id in changed_transitions:
                raise TransactionConflict(
                    "Переход неоднозначен или уже изменяется этой операцией.",
                    code="ambiguous_transition",
                )
            old = records[0]["transition"]
            expected = decision.expected.model_dump(mode="json")
            if old["from_node_id"] != node_id or any(old.get(k) != v for k, v in expected.items()):
                raise TransactionConflict(
                    "Старый триггер или назначение перехода не совпадают со снимком.",
                    code="stale_expected_reference",
                )
            changed_transitions.add(transition_id)
            del conflicts[decision.conflict_key]
            if isinstance(decision, RemoveTransitionDecision):
                transitions.append(RemoveTransition(transition_id=transition_id, expected=decision.expected))
            elif isinstance(decision, RebindTransitionDecision):
                claim_missing(decision.approach_id, decision.outcome)
                transitions.append(RebindTransition(
                    transition_id=transition_id, expected=decision.expected,
                    approach_id=decision.approach_id, outcome=decision.outcome,
                    to_node_id=resolve_target(decision.target),
                ))
        except TransactionConflict as exc:
            exc.details.setdefault("conflict_key", decision.conflict_key)
            raise
    if require_all_resolved and conflicts:
        raise TransactionConflict("Не все связанные изменения согласованы.", code="unresolved_conflict")
    return sorted([*endings.values(), *transitions], key=_operation_sort_key)
