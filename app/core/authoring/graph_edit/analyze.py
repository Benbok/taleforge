"""Детерминированный анализ правки узла сцены без ИИ и без записи.

B — рабочий документ, T — точный текст узла, A — копия B с подстановкой T.
Анализ строит изменения B → A, зависимости обеих версий и типизированные
конфликты с допустимыми решениями только из снимка. Кандидат C не собирается.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter, defaultdict
from functools import cache
from typing import Any

from app.core.authoring.adventure_document import validate_adventure, validate_v2_schema
from app.core.authoring.graph_edit.changes import (
    compare_scene_content,
    parse_path,
)
from app.core.authoring.graph_edit.dependencies import (
    GraphIndex,
    find_unhandled_action_references,
)
from app.core.authoring.graph_edit.json_text import contains_lone_surrogate, parse_node_text


def _safe_schema_issues(document: Any) -> list[dict[str, str]]:
    try:
        return validate_v2_schema(document)
    except (TypeError, ValueError, KeyError, RecursionError):
        return [{"path": "(корень)", "message": "Не удалось проверить схему v2."}]


def _safe_validate_adventure(document: Any) -> list[dict[str, str]]:
    try:
        return validate_adventure(document)
    except (TypeError, ValueError, KeyError, RecursionError):
        return [{"path": "(корень)", "message": "Не удалось проверить документ."}]


def _canonical(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def graph_edit_snapshot(
    document: dict[str, Any],
    *,
    text: str,
    node_id: str,
    base_revision: int,
    source_scope: str,
    source_ref: str,
) -> str:
    """Детерминированный отпечаток B, T, узла, ревизии и области источника."""
    payload = {
        "b": document,
        "t": text,
        "node_id": node_id,
        "revision": base_revision,
        "source_scope": source_scope,
        "source_ref": source_ref,
    }
    try:
        encoded = _canonical(payload).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        encoded = repr(payload).encode("utf-8", errors="replace")
    return hashlib.sha256(encoded).hexdigest()


def _empty_allowed() -> dict[str, Any]:
    return {"actions": [], "outcomes": [], "targets": []}


def _conflict(
    code: str,
    key: str,
    message: str,
    *,
    action: str,
    path: str | None = None,
    entity: dict[str, Any] | None = None,
    details: dict[str, Any] | None = None,
    allowed: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "key": key,
        "path": path,
        "message": message,
        "action": action,
        "entity": entity or {},
        "details": details or {},
        "allowed": allowed if allowed is not None else _empty_allowed(),
    }


def _issue(
    code: str,
    key: str,
    message: str,
    *,
    path: str | None = None,
    action: str | None = None,
    related: bool = True,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "key": key,
        "path": path,
        "message": message,
        "action": action,
        "related": related,
        "details": details or {},
    }


def _stable_path(document: Any, path: str | None) -> str:
    if not path or path == "(корень)":
        return path or "(корень)"
    try:
        tokens = parse_path(path)
    except ValueError:
        return path
    out: list[str] = []
    current: Any = document
    for index, token in enumerate(tokens):
        if isinstance(token, int) and isinstance(current, list) and 0 <= token < len(current):
            element = current[token]
            previous = tokens[index - 1] if index > 0 else None
            if isinstance(element, dict) and isinstance(element.get("id"), str):
                out.append(f"id:{element['id']}")
            elif (
                isinstance(element, dict)
                and isinstance(element.get("node_id"), str)
                and isinstance(element.get("approach_id"), str)
            ):
                out.append(
                    f"ref:{element['node_id']}:{element['approach_id']}"
                )
            elif (
                isinstance(element, dict)
                and isinstance(element.get("number"), int)
                and previous == "turns"
            ):
                out.append(f"turn:{element['number']}")
            else:
                out.append(str(token))
            current = element
        else:
            out.append(str(token))
            if isinstance(current, dict) and token in current:
                current = current[token]
            elif isinstance(current, list) and isinstance(token, int) and 0 <= token < len(current):
                current = current[token]
            else:
                current = None
    return ".".join(out)


def _stable_path_tokens(document: Any, path: str | None) -> list[list[str]]:
    """Токены пути с identity-заменами; пригодны для точного ключа без коллизий."""
    if not path or path == "(корень)":
        return [["root"]]
    try:
        tokens = parse_path(path)
    except ValueError:
        return [["raw", str(path)]]
    out: list[list[str]] = []
    current: Any = document
    for index, token in enumerate(tokens):
        if isinstance(token, int) and isinstance(current, list) and 0 <= token < len(current):
            element = current[token]
            previous = tokens[index - 1] if index > 0 else None
            if (
                previous in ("on_success", "on_failure")
                and isinstance(element, dict)
                and isinstance(element.get("kind"), str)
                and isinstance(element.get("target_id"), str)
            ):
                # Effects have no ID; their reference is independent of order and delta.
                out.append(["effect", element["kind"], element["target_id"]])
            elif isinstance(element, dict) and isinstance(element.get("id"), str):
                out.append(["id", element["id"]])
            elif (
                isinstance(element, dict)
                and isinstance(element.get("node_id"), str)
                and isinstance(element.get("approach_id"), str)
            ):
                out.append(["ref", element["node_id"], element["approach_id"]])
            elif (
                isinstance(element, dict)
                and isinstance(element.get("number"), int)
                and previous == "turns"
            ):
                out.append(["turn", str(element["number"])])
            else:
                out.append(["index", str(token)])
            current = element
        else:
            out.append(["key", str(token)])
            if isinstance(current, dict) and token in current:
                current = current[token]
            elif isinstance(current, list) and isinstance(token, int) and 0 <= token < len(current):
                current = current[token]
            else:
                current = None
    return out


def _canonical_ascii(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _validation_identity(document: Any, item: dict[str, Any]) -> tuple[str, str]:
    """Стабильная identity проблемы валидатора: путь сущности + правило (message)."""
    path = item.get("path") or "(корень)"
    message = item.get("message") or ""
    return (
        _canonical_ascii(_stable_path_tokens(document, path)),
        message,
    )


def _validation_issue_key(document: Any, item: dict[str, Any], *, baseline: bool) -> str:
    path_key, rule = _validation_identity(document, item)
    payload = _canonical_ascii({"path": path_key, "rule": rule})
    digest = hashlib.sha256(payload.encode("utf-8", errors="surrogatepass")).hexdigest()
    scope = "baseline" if baseline else "after"
    return f"validation:{scope}:{digest}"


def _safe_display_text(value: Any) -> str:
    text = value if isinstance(value, str) else str(value)
    if not any(0xD800 <= ord(char) <= 0xDFFF for char in text):
        return text
    return "".join(
        "\ufffd" if 0xD800 <= ord(char) <= 0xDFFF else char for char in text
    )


def _node_matches(document: dict[str, Any], node_id: str) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    adventure = document.get("adventure")
    if not isinstance(adventure, dict):
        return matches
    turns = adventure.get("turns")
    if not isinstance(turns, list):
        return matches
    for turn_index, turn in enumerate(turns):
        if not isinstance(turn, dict):
            continue
        nodes = turn.get("nodes")
        if not isinstance(nodes, list):
            continue
        for node_index, node in enumerate(nodes):
            if isinstance(node, dict) and node.get("id") == node_id:
                matches.append(
                    {
                        "turn_number": turn.get("number"),
                        "turn_index": turn_index,
                        "node_index": node_index,
                        "node": node,
                        "path": f"adventure.turns[{turn_index}].nodes[{node_index}]",
                    }
                )
    return matches


def _duplicate_approach_ids(node: dict[str, Any]) -> list[str]:
    approaches = node.get("approaches")
    if not isinstance(approaches, list):
        return []
    counts: dict[str, int] = Counter(
        approach["id"]
        for approach in approaches
        if isinstance(approach, dict) and isinstance(approach.get("id"), str)
    )
    return sorted(identifier for identifier, count in counts.items() if count > 1)


def _replace_node(
    document: dict[str, Any],
    turn_index: int,
    node_index: int,
    parsed: dict[str, Any],
) -> dict[str, Any]:
    result = copy.deepcopy(document)
    result["adventure"]["turns"][turn_index]["nodes"][node_index] = copy.deepcopy(parsed)
    return result


def _dedupe_conflicts(conflicts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(
        conflicts,
        key=lambda item: (
            item["key"],
            item["code"],
            item.get("path") or "",
            item.get("message") or "",
        ),
    )
    unique: dict[str, dict[str, Any]] = {}
    for conflict in ordered:
        base_key = conflict["key"]
        key = base_key
        suffix = 2
        while key in unique:
            existing = unique[key]
            if (
                existing["code"],
                existing.get("path"),
                existing.get("message"),
            ) == (conflict["code"], conflict.get("path"), conflict.get("message")):
                key = ""
                break
            key = f"{base_key}:{suffix}"
            suffix += 1
        if not key:
            continue
        if key != base_key:
            conflict = {**conflict, "key": key}
        unique[key] = conflict
    return [unique[key] for key in sorted(unique)]


def _dedupe_dependencies(dependencies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for dependency in dependencies:
        unique.setdefault(dependency["key"], dependency)
    return [unique[key] for key in sorted(unique)]


def _sorted_issues(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(
        issues,
        key=lambda item: (
            item.get("key") or "",
            item.get("code") or "",
            item.get("path") or "",
            item.get("message") or "",
        ),
    )
    used: Counter[str] = Counter()
    unique: list[dict[str, Any]] = []
    for issue in ordered:
        base_key = issue.get("key") or ""
        used[base_key] += 1
        if used[base_key] > 1:
            issue = {**issue, "key": f"{base_key}:{used[base_key]}"}
        unique.append(issue)
    return unique


def _action_outcome_union(index: GraphIndex, only_node_id: str | None = None) -> list[str]:
    outcomes: set[str] = set()
    for action in index.available_actions(only_node_id=only_node_id):
        outcomes.update(action["outcomes"])
    return sorted(outcomes)


def _selected_available(index: GraphIndex, node_id: str) -> list[dict[str, Any]]:
    return index.available_actions(only_node_id=node_id)


def _all_available(index: GraphIndex) -> list[dict[str, Any]]:
    return index.available_actions()


def _reveal_outcomes_for(action, clue_id: str) -> list[str]:
    if action is None:
        return []
    outcomes: list[str] = []
    for outcome in action.allowed_outcomes():
        for effect in action.effects_for(outcome):
            if (
                isinstance(effect, dict)
                and effect.get("kind") == "reveal_clue"
                and effect.get("target_id") == clue_id
            ):
                outcomes.append(outcome)
                break
    return sorted(outcomes)


def _reveal_effect_map(index: GraphIndex, node_id: str) -> dict[str, dict[str, Any]]:
    """Ключ -> сведения об эффекте reveal_clue на исходах действий выбранной сцены."""
    result: dict[str, dict[str, Any]] = {}
    node = index.unique_scene_node(node_id)
    if node is None:
        return result
    action_ids: list[str] = []
    approaches = node.get("approaches")
    if isinstance(approaches, list):
        action_ids.extend(
            sorted(
                {
                    approach["id"]
                    for approach in approaches
                    if isinstance(approach, dict) and isinstance(approach.get("id"), str)
                }
            )
        )
    if isinstance(node.get("fallback"), dict):
        action_ids.append("$improvised")
    if isinstance(node.get("unmatched"), dict):
        action_ids.append("$unmatched")
    for approach_id in action_ids:
        info = index.resolve_action(node_id, approach_id)
        if info is None:
            continue
        for outcome in info.allowed_outcomes():
            clue_ids: list[str] = []
            for effect in info.effects_for(outcome):
                if (
                    isinstance(effect, dict)
                    and effect.get("kind") == "reveal_clue"
                    and isinstance(effect.get("target_id"), str)
                ):
                    clue_ids.append(effect["target_id"])
            totals = Counter(clue_ids)
            seen: Counter[str] = Counter()
            for clue_id in clue_ids:
                seen[clue_id] += 1
                occurrence = seen[clue_id]
                base = f"clue:{clue_id}:effect:{node_id}:{approach_id}:{outcome}"
                key = base if occurrence == 1 else f"{base}:{occurrence}"
                result.setdefault(
                    key,
                    {
                        "clue_id": clue_id,
                        "node_id": node_id,
                        "approach_id": approach_id,
                        "outcome": outcome,
                        "occurrence": occurrence,
                        "occurrences": totals[clue_id],
                    },
                )
    return result


def _route_steps(index: GraphIndex) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for task_index, task in enumerate(index.tasks):
        if not isinstance(task, dict):
            continue
        task_id = task.get("id")
        if not isinstance(task_id, str):
            continue
        routes = task.get("routes")
        if not isinstance(routes, list):
            continue
        for route_index, route in enumerate(routes):
            if not isinstance(route, dict):
                continue
            route_id = route.get("id")
            if not isinstance(route_id, str):
                continue
            steps = route.get("steps")
            if not isinstance(steps, list):
                continue
            for step_index, step in enumerate(steps):
                if not isinstance(step, dict):
                    continue
                result.append(
                    {
                        "task_id": task_id,
                        "task_index": task_index,
                        "route_id": route_id,
                        "route_index": route_index,
                        "step_index": step_index,
                        "node_id": step.get("node_id"),
                        "approach_id": step.get("approach_id"),
                        "path": (
                            f"adventure.tasks[{task_index}].routes[{route_index}]"
                            f".steps[{step_index}].approach_id"
                        ),
                    }
                )
    return result


def analyze_graph_edit(
    document: dict[str, Any],
    *,
    node_id: str,
    text: str,
    request_id: str,
    base_revision: int,
    source_scope: str = "preview",
    source_ref: str = "preview",
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "request_id": _safe_display_text(request_id),
        "snapshot": "",
        "status": "analyzed",
        "node_id": node_id,
        "turn": None,
        "changes": [],
        "dependencies": [],
        "conflicts": [],
        "questions": [],
        "option_groups": {},
        "issues": [],
        "operations": [],
        "candidate_document": None,
    }

    def finish(
        status: str,
        *,
        changes: list[dict[str, Any]] | None = None,
        dependencies: list[dict[str, Any]] | None = None,
        conflicts: list[dict[str, Any]] | None = None,
        issues: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        result["status"] = status
        result["changes"] = changes or []
        result["dependencies"] = dependencies or []
        deduped_conflicts = _dedupe_conflicts(conflicts or [])
        option_groups: dict[str, dict[str, Any]] = {}
        group_ids: dict[tuple[int | None, int | None], str] = {}

        def _option_group(actions: list[Any], targets: list[Any]) -> str | None:
            if not actions and not targets:
                return None
            # deduped_conflicts holds the original non-empty lists until this loop ends.
            key = (id(actions) if actions else None, id(targets) if targets else None)
            if key in group_ids:
                return group_ids[key]
            group = {"actions": actions, "targets": targets}
            canonical = _canonical_ascii(group).encode("ascii")
            group_id = "og:" + hashlib.sha256(canonical).hexdigest()[:12]
            group_ids[key] = group_id
            option_groups.setdefault(group_id, group)
            return group_id

        compact_conflicts: list[dict[str, Any]] = []
        for conflict in deduped_conflicts:
            full_allowed = conflict.get("allowed") or {}
            actions = full_allowed.get("actions") or []
            targets = full_allowed.get("targets") or []
            outcomes = full_allowed.get("outcomes") or []
            group_id = _option_group(actions, targets)
            compact_allowed = {"outcomes": outcomes} if outcomes else {}
            compact_conflicts.append(
                {
                    **conflict,
                    "allowed": compact_allowed,
                    "option_group": group_id,
                }
            )
        result["conflicts"] = compact_conflicts
        result["option_groups"] = option_groups
        result["issues"] = _sorted_issues(issues or [])
        result["questions"] = [
            {
                "code": conflict["code"],
                "key": conflict["key"],
                "path": conflict["path"],
                "message": conflict["message"],
                "action": conflict["action"],
                "conflict_key": conflict["key"],
                "allowed": copy.deepcopy(conflict["allowed"]),
                "option_group": conflict.get("option_group"),
            }
            for conflict in compact_conflicts
        ]
        result["operations"] = []
        result["candidate_document"] = None
        return result

    if contains_lone_surrogate(document):
        result["snapshot"] = graph_edit_snapshot(
            {},
            text=text,
            node_id=node_id,
            base_revision=base_revision,
            source_scope=source_scope,
            source_ref=source_ref,
        )
        return finish(
            "scope_conflict",
            conflicts=[
                _conflict(
                    "source_unreliable",
                    "source:unreliable",
                    "Исходный документ содержит некорректные символы Unicode; "
                    "надёжный анализ связей невозможен.",
                    action="edit_in_document",
                )
            ],
        )

    result["snapshot"] = graph_edit_snapshot(
        document,
        text=text,
        node_id=node_id,
        base_revision=base_revision,
        source_scope=source_scope,
        source_ref=source_ref,
    )

    # 1. Надёжность исходного снимка B.
    if not isinstance(document, dict):
        return finish(
            "scope_conflict",
            conflicts=[
                _conflict(
                    "source_unreliable",
                    "source:unreliable",
                    "Исходный документ не является JSON-объектом; надёжный анализ невозможен.",
                    action="edit_in_document",
                )
            ],
        )
    schema_issues = _safe_schema_issues(document)
    if schema_issues:
        issues = [
            _issue(
                "schema_invalid",
                f"schema:{_stable_path(document, item.get('path'))}",
                item.get("message", ""),
                path=item.get("path"),
                action="edit_in_document",
                related=False,
            )
            for item in schema_issues
        ]
        return finish(
            "scope_conflict",
            conflicts=[
                _conflict(
                    "source_unreliable",
                    "source:unreliable",
                    "Исходный документ не проходит проверку схемы v2; надёжный анализ связей невозможен.",
                    action="edit_in_document",
                    details={"schema_issue_count": len(schema_issues)},
                )
            ],
            issues=issues,
        )

    # 2. Выбранный узел должен быть однозначной сценой.
    matches = _node_matches(document, node_id)
    if not matches:
        return finish(
            "scope_conflict",
            conflicts=[
                _conflict(
                    "node_not_found",
                    f"node:{node_id}",
                    f"Выбранный узел «{node_id}» не найден в документе.",
                    action="edit_in_document",
                    entity={"node_id": node_id},
                )
            ],
        )
    if len(matches) > 1:
        return finish(
            "scope_conflict",
            conflicts=[
                _conflict(
                    "ambiguous_duplicate",
                    f"node:{node_id}:duplicate",
                    f"В документе несколько узлов с id «{node_id}»; выберите сцену однозначно.",
                    action="manual_review",
                    entity={"node_id": node_id},
                    details={"category": "node", "duplicate_ids": [node_id]},
                )
            ],
        )
    selected_record = matches[0]
    selected_b = selected_record["node"]
    turn = selected_record["turn_number"]
    result["turn"] = turn if isinstance(turn, int) else None
    if selected_b.get("kind") != "scene":
        kind = selected_b.get("kind")
        return finish(
            "scope_conflict",
            conflicts=[
                _conflict(
                    "unsupported_node_kind",
                    f"node:{node_id}:kind",
                    f"Режим связей доступен только для сцены (kind='scene'), "
                    f"а выбран узел kind={kind!r}.",
                    action="edit_in_document",
                    path=f"{selected_record['path']}.kind",
                    entity={"node_id": node_id, "kind": kind},
                )
            ],
        )

    # 3. Дубли способов в B не дают однозначно сопоставить сущности.
    duplicates_b = _duplicate_approach_ids(selected_b)
    if duplicates_b:
        return finish(
            "scope_conflict",
            conflicts=[
                _conflict(
                    "ambiguous_duplicate",
                    f"scene:{node_id}:approaches:duplicate:{','.join(duplicates_b)}",
                    "В выбранной сцене повторяются ID способов: "
                    + ", ".join(duplicates_b)
                    + ". Анализ связей неоднозначен.",
                    action="manual_review",
                    path=f"{selected_record['path']}.approaches",
                    entity={"node_id": node_id},
                    details={"category": "approach", "duplicate_ids": duplicates_b},
                )
            ],
        )

    # 4. Строгий разбор T до любого обхода зависимостей.
    parsed, parse_problems = parse_node_text(text)
    if parse_problems:
        normalized_issues = [
            _issue(
                item.get("code", "text_syntax"),
                item.get("key", "text:syntax"),
                item.get("message", ""),
                path=item.get("path"),
                action=item.get("action") or "fix_node_text",
                related=True,
                details=item.get("details") or {},
            )
            for item in parse_problems
        ]
        return finish("validation_failed", issues=normalized_issues)

    if parsed is None or not isinstance(parsed, dict):
        return finish(
            "validation_failed",
            issues=[
                _issue(
                    "text_not_object",
                    "text:text_not_object",
                    "Нужен JSON-объект узла.",
                    action="fix_node_text",
                    details={},
                )
            ],
        )

    proposed_id = parsed.get("id")
    if proposed_id != node_id:
        proposed_display = (
            proposed_id
            if isinstance(proposed_id, str)
            else json.dumps(proposed_id, ensure_ascii=False)
        )
        return finish(
            "validation_failed",
            conflicts=[
                _conflict(
                    "node_id_mismatch",
                    f"node:{node_id}:id",
                    f"Выбранный узел имеет id «{node_id}», а в тексте указан id «{proposed_display}». "
                    "Используйте ID выбранного узла только по явному действию автора.",
                    action="use_selected_node_id",
                    path="id",
                    entity={
                        "selected_node_id": node_id,
                        "proposed_node_id": proposed_id,
                    },
                    details={"selected_node_id": node_id, "proposed_node_id": proposed_id},
                )
            ],
        )

    expected_kind = selected_b.get("kind")
    actual_kind = parsed.get("kind")
    if actual_kind != expected_kind:
        return finish(
            "scope_conflict",
            conflicts=[
                _conflict(
                    "node_kind_mismatch",
                    f"node:{node_id}:kind",
                    f"Тип выбранного узла «{expected_kind}», а в тексте «{actual_kind}». "
                    "Другой kind в режиме связей неприменим.",
                    action="edit_in_document",
                    path="kind",
                    entity={
                        "node_id": node_id,
                        "expected_kind": expected_kind,
                        "actual_kind": actual_kind,
                    },
                )
            ],
        )

    duplicates_a = _duplicate_approach_ids(parsed)
    if duplicates_a:
        return finish(
            "validation_failed",
            conflicts=[
                _conflict(
                    "duplicate_approach_ids",
                    f"scene:{node_id}:approaches:duplicate:{','.join(duplicates_a)}",
                    "В тексте узла повторяются ID способов: "
                    + ", ".join(duplicates_a)
                    + ". Исправьте дубли вручную.",
                    action="fix_duplicates",
                    path="approaches",
                    entity={"node_id": node_id},
                    details={"duplicate_ids": duplicates_a},
                )
            ],
        )

    # 5. A = копия B с единственной подстановкой T; схема A должна быть валидна.
    author_document = _replace_node(
        document,
        selected_record["turn_index"],
        selected_record["node_index"],
        parsed,
    )
    author_schema_issues = _safe_schema_issues(author_document)
    if author_schema_issues:
        issues = [
            _issue(
                "schema_invalid",
                f"schema:{_stable_path(author_document, item.get('path'))}",
                item.get("message", ""),
                path=item.get("path"),
                action="fix_node_text",
                related=True,
            )
            for item in author_schema_issues
        ]
        return finish("validation_failed", issues=issues)

    # 6. Изменения B → A по identity.
    changes = compare_scene_content(
        node_id,
        selected_b,
        parsed,
        node_path=selected_record["path"],
    )
    if not changes:
        return finish("no_changes")

    affected_action_ids: set[str] = {
        change["approach_id"]
        for change in changes
        if change.get("approach_id") is not None
        and change["kind"]
        in ("approach_removed", "approach_added", "approach_changed", "approach_moved")
    }
    changed_approach_ids = {
        change["approach_id"]
        for change in changes
        if change["kind"] in ("approach_added", "approach_changed")
    }
    removed_approach_ids = {
        change["approach_id"]
        for change in changes
        if change["kind"] == "approach_removed"
    }
    fallback_removed = any(change["kind"] == "fallback_removed" for change in changes)
    fallback_changed = any(
        change["kind"] in ("fallback_removed", "fallback_added", "fallback_changed")
        for change in changes
    )
    unmatched_changed = any(
        change["kind"] == "unmatched_changed" for change in changes
    )

    index_b = GraphIndex(document)
    index_a = GraphIndex(author_document)
    dependencies: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []

    def add_dependency(
        key: str,
        kind: str,
        *,
        status: str,
        node_id_value: str | None = None,
        approach_id: str | None = None,
        path: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        dependencies.append(
            {
                "key": key,
                "kind": kind,
                "status": status,
                "node_id": node_id_value,
                "approach_id": approach_id,
                "path": path,
                "details": details or {},
            }
        )

    # 7. Переходы и исходы: все записи B/A по индексам, затем группировка по ID.
    combined_transitions: dict[int, dict[str, Any]] = {}
    for record in index_b.transitions:
        combined_transitions[record["index"]] = record
    for record in index_a.transitions:
        combined_transitions[record["index"]] = record
    transitions_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for transition_index in sorted(combined_transitions):
        record = combined_transitions[transition_index]
        tid = record.get("id")
        if isinstance(tid, str):
            transitions_by_id[tid].append(record)
    duplicate_transition_ids: set[str] = {
        tid for tid, records in transitions_by_id.items() if len(records) > 1
    }

    def _transition_sort_key(record: dict[str, Any]) -> str:
        transition = record["transition"]
        payload = {
            "from": transition.get("from_node_id"),
            "to": transition.get("to_node_id"),
            "trigger": transition.get("trigger"),
        }
        try:
            return _canonical(payload)
        except (TypeError, ValueError, RecursionError):
            return repr(payload)

    transition_record_suffix: dict[int, str] = {}
    for tid, records in sorted(transitions_by_id.items()):
        if tid not in duplicate_transition_ids:
            continue
        digests = [
            hashlib.sha256(
                _transition_sort_key(record).encode("utf-8", errors="surrogatepass")
            ).hexdigest()[:12]
            for record in records
        ]
        totals = Counter(digests)
        seen: Counter[str] = Counter()
        for record, digest in zip(records, digests, strict=True):
            seen[digest] += 1
            suffix = f":record:{digest}"
            if totals[digest] > 1:
                suffix += f":{seen[digest]}"
            transition_record_suffix[record["index"]] = suffix

    for tid in sorted(duplicate_transition_ids):
        records = transitions_by_id[tid]
        details_records: list[dict[str, Any]] = []
        affected_records: list[dict[str, Any]] = []
        for record in sorted(
            records,
            key=lambda item: (_transition_sort_key(item), item["path"]),
        ):
            transition = record["transition"]
            from_id = transition.get("from_node_id")
            to_id = transition.get("to_node_id")
            affects_selected = from_id == node_id or to_id == node_id
            if not affects_selected:
                direction = None
            elif from_id == node_id and to_id == node_id:
                direction = "self"
            elif to_id == node_id:
                direction = "incoming"
            else:
                direction = "outgoing"
            detail = {
                "path": record["path"],
                "from_node_id": from_id,
                "to_node_id": to_id,
                "trigger": copy.deepcopy(transition.get("trigger")),
                "affects_selected": affects_selected,
                "direction": direction,
            }
            details_records.append(detail)
            if affects_selected:
                affected_records.append(copy.deepcopy(detail))
        # The document validator already reports duplicate IDs outside the edit scope.
        if not affected_records:
            continue
        conflicts.append(
            _conflict(
                "ambiguous_duplicate",
                f"transition:{tid}:duplicate",
                f"ID перехода «{tid}» повторяется ({len(records)} записей); связь неоднозначна.",
                action="manual_review",
                path=affected_records[0]["path"],
                entity={"transition_id": tid},
                details={
                    "category": "transition",
                    "duplicate_ids": [tid],
                    "records": details_records,
                    "affected_records": affected_records,
                },
            )
        )

    selected_outgoing_a = index_a.outgoing.get(node_id, [])
    trigger_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for record in selected_outgoing_a:
        transition = record["transition"]
        trigger = transition.get("trigger")
        if not isinstance(trigger, dict):
            continue
        ap_id = trigger.get("approach_id")
        outcome = trigger.get("outcome")
        if isinstance(ap_id, str) and isinstance(outcome, str):
            trigger_groups[(ap_id, outcome)].append(record)

    ordered_transition_records = sorted(
        combined_transitions.values(),
        key=lambda item: (_transition_sort_key(item), item["path"]),
    )
    for record in ordered_transition_records:
        transition = record["transition"]
        tid = transition.get("id")
        if not isinstance(tid, str):
            continue
        from_id = transition.get("from_node_id")
        to_id = transition.get("to_node_id")
        if from_id != node_id and to_id != node_id:
            continue
        record_suffix = transition_record_suffix.get(record["index"], "")
        transition_token = f"{tid}{record_suffix}"
        if to_id == node_id and from_id != node_id:
            from_turn = index_a.find_turn(from_id) if isinstance(from_id, str) else None
            add_dependency(
                f"transition:{transition_token}",
                "incoming_transition",
                status="unchanged",
                node_id_value=node_id,
                path=record["path"],
                details={
                    "transition_id": tid,
                    **({"record_suffix": record_suffix} if record_suffix else {}),
                    "from_node_id": from_id,
                    "to_node_id": to_id,
                    "from_turn": from_turn,
                    "to_turn": turn,
                    "trigger": copy.deepcopy(transition.get("trigger")),
                },
            )
            continue
        if from_id != node_id:
            continue

        trigger = transition.get("trigger")
        if not isinstance(trigger, dict) or trigger.get("kind") != "approach":
            add_dependency(
                f"transition:{transition_token}",
                "outgoing_transition",
                status="missing",
                node_id_value=node_id,
                path=record["path"],
                details={
                    "transition_id": tid,
                    **({"record_suffix": record_suffix} if record_suffix else {}),
                    "trigger": copy.deepcopy(trigger),
                },
            )
            conflicts.append(
                _conflict(
                    "transition_trigger_invalid",
                    f"scene:{node_id}:transition:{transition_token}:trigger",
                    f"Переход «{tid}» из сцены «{node_id}» должен иметь триггер approach.",
                    action="rebind_transition",
                    path=f"{record['path']}.trigger",
                    entity={"node_id": node_id, "transition_id": tid},
                    details={"trigger": copy.deepcopy(trigger)},
                    allowed={
                        "actions": _selected_available(index_a, node_id),
                        "outcomes": _action_outcome_union(index_a, node_id),
                        "targets": index_a.allowed_targets(node_id),
                    },
                )
            )
            continue
        ap_id = trigger.get("approach_id")
        outcome = trigger.get("outcome")
        if not isinstance(ap_id, str) or not isinstance(outcome, str):
            continue
        action_a = index_a.resolve_action(node_id, ap_id)
        action_b = index_b.resolve_action(node_id, ap_id)
        if action_a is None:
            removed_fallback = action_b is not None and action_b.kind == "fallback"
            conflicts.append(
                _conflict(
                    "transition_missing_action",
                    f"scene:{node_id}:transition:{transition_token}:{ap_id}",
                    f"Переход «{tid}» из сцены «{node_id}» ссылается на отсутствующий "
                    f"способ «{ap_id}» (исход {outcome}).",
                    action="rebind_transition",
                    path=f"{record['path']}.trigger.approach_id",
                    entity={
                        "node_id": node_id,
                        "transition_id": tid,
                        "approach_id": ap_id,
                        "outcome": outcome,
                        "to_node_id": to_id,
                    },
                    details={
                        "transition_id": tid,
                        **({"record_suffix": record_suffix} if record_suffix else {}),
                        "approach_id": ap_id,
                        "outcome": outcome,
                        "removed_fallback": removed_fallback,
                        "trigger_kind": trigger.get("kind"),
                        "to_node_id": to_id,
                    },
                    allowed={
                        "actions": _selected_available(index_a, node_id),
                        "outcomes": _action_outcome_union(index_a, node_id),
                        "targets": index_a.allowed_targets(node_id),
                    },
                )
            )
            add_dependency(
                f"transition:{transition_token}",
                "outgoing_transition",
                status="missing",
                node_id_value=node_id,
                approach_id=ap_id,
                path=record["path"],
                details={
                    "transition_id": tid,
                    **({"record_suffix": record_suffix} if record_suffix else {}),
                    "from_node_id": from_id,
                    "to_node_id": to_id,
                    "approach_id": ap_id,
                    "trigger": copy.deepcopy(trigger),
                    "outcome": outcome,
                },
            )
            continue

        allowed_outcomes = sorted(action_a.allowed_outcomes())
        if outcome not in allowed_outcomes:
            conflicts.append(
                _conflict(
                    "transition_outcome_invalid",
                    f"scene:{node_id}:transition:{transition_token}:{ap_id}:{outcome}",
                    f"Способ «{ap_id}» в сцене «{node_id}» не допускает исход «{outcome}» "
                    f"(допустимые: {', '.join(allowed_outcomes)}).",
                    action="rebind_transition",
                    path=f"{record['path']}.trigger.outcome",
                    entity={
                        "node_id": node_id,
                        "transition_id": tid,
                        "approach_id": ap_id,
                        "outcome": outcome,
                        "to_node_id": to_id,
                    },
                    details={
                        **({"record_suffix": record_suffix} if record_suffix else {}),
                        "approach_id": ap_id,
                        "outcome": outcome,
                        "allowed_outcomes": allowed_outcomes,
                        "to_node_id": to_id,
                    },
                    allowed={
                        "actions": _selected_available(index_a, node_id),
                        "outcomes": allowed_outcomes,
                        "targets": index_a.allowed_targets(node_id),
                    },
                )
            )
            add_dependency(
                f"transition:{transition_token}",
                "outgoing_transition",
                status="missing",
                node_id_value=node_id,
                approach_id=ap_id,
                path=record["path"],
                details={
                    "transition_id": tid,
                    **({"record_suffix": record_suffix} if record_suffix else {}),
                    "from_node_id": from_id,
                    "to_node_id": to_id,
                    "approach_id": ap_id,
                    "trigger": copy.deepcopy(trigger),
                    "outcome": outcome,
                    "allowed_outcomes": allowed_outcomes,
                },
            )
            continue

        status = "changed" if ap_id in affected_action_ids else "unchanged"
        if ap_id == "$improvised" and fallback_changed:
            status = "changed"
        if ap_id == "$unmatched" and unmatched_changed:
            status = "changed"
        add_dependency(
            f"transition:{transition_token}",
            "outgoing_transition",
            status=status,
            node_id_value=node_id,
            approach_id=ap_id,
            path=record["path"],
            details={
                "transition_id": tid,
                **({"record_suffix": record_suffix} if record_suffix else {}),
                "from_node_id": from_id,
                "to_node_id": to_id,
                "approach_id": ap_id,
                "trigger": copy.deepcopy(trigger),
                "outcome": outcome,
            },
        )

    # Конфликтующие исходы: несколько переходов на один и тот же триггер.
    for (ap_id, outcome), records in sorted(trigger_groups.items()):
        if len(records) <= 1:
            continue
        transition_ids = sorted(
            str(record["transition"].get("id")) for record in records
        )
        target_ids = sorted(
            {
                str(record["transition"].get("to_node_id"))
                for record in records
                if record["transition"].get("to_node_id") is not None
            }
        )
        conflicts.append(
            _conflict(
                "conflicting_outcome",
                f"scene:{node_id}:trigger:{ap_id}:{outcome}",
                f"Для ({ap_id}, {outcome}) в сцене «{node_id}» задано несколько переходов: "
                + ", ".join(transition_ids)
                + ". Исход неоднозначен.",
                action="manual_review",
                entity={
                    "node_id": node_id,
                    "approach_id": ap_id,
                    "outcome": outcome,
                },
                details={
                    "transition_ids": transition_ids,
                    "target_node_ids": target_ids,
                },
                allowed={
                    "actions": _selected_available(index_a, node_id),
                    "outcomes": [outcome],
                    "targets": index_a.allowed_targets(node_id),
                },
            )
        )

    # Обязательные переходы для новых/изменённых способов и fallback.
    outgoing_triggers_a: set[tuple[str, str]] = set()
    for record in selected_outgoing_a:
        trigger = record["transition"].get("trigger")
        if (
            isinstance(trigger, dict)
            and trigger.get("kind") == "approach"
            and isinstance(trigger.get("approach_id"), str)
            and isinstance(trigger.get("outcome"), str)
        ):
            outgoing_triggers_a.add((trigger["approach_id"], trigger["outcome"]))
    outgoing_triggers_b: set[tuple[str, str]] = set()
    for record in index_b.outgoing.get(node_id, []):
        trigger = record["transition"].get("trigger")
        if (
            isinstance(trigger, dict)
            and trigger.get("kind") == "approach"
            and isinstance(trigger.get("approach_id"), str)
            and isinstance(trigger.get("outcome"), str)
        ):
            outgoing_triggers_b.add((trigger["approach_id"], trigger["outcome"]))

    def required_outcomes_for_approach(approach_id: str) -> list[str]:
        action = index_a.resolve_action(node_id, approach_id)
        if action is None:
            return []
        return sorted(action.allowed_outcomes())

    required_checks: list[tuple[str, list[str], bool]] = []
    approaches_a = parsed.get("approaches")
    if isinstance(approaches_a, list):
        for approach in approaches_a:
            if not isinstance(approach, dict) or not isinstance(approach.get("id"), str):
                continue
            ap_id = approach["id"]
            if ap_id not in changed_approach_ids:
                continue
            required_checks.append(
                (ap_id, required_outcomes_for_approach(ap_id), True)
            )
    if fallback_changed:
        if isinstance(parsed.get("fallback"), dict):
            required_checks.append(
                ("$improvised", required_outcomes_for_approach("$improvised"), True)
            )
        elif fallback_removed:
            pass
    if unmatched_changed and isinstance(parsed.get("unmatched"), dict):
        required_checks.append(("$unmatched", ["failure"], True))

    for ap_id, outcomes, _require_missing in required_checks:
        for outcome in outcomes:
            if (ap_id, outcome) in outgoing_triggers_a:
                continue
            if (
                (ap_id, outcome) in outgoing_triggers_b
                and ap_id not in changed_approach_ids
                and ap_id == "$improvised"
                and not fallback_changed
            ):
                continue
            conflicts.append(
                _conflict(
                    "missing_transition",
                    f"scene:{node_id}:approach:{ap_id}:{outcome}",
                    f"Для способа «{ap_id}» в сцене «{node_id}» нужен переход для исхода «{outcome}».",
                    action="add_transition",
                    path=selected_record["path"],
                    entity={
                        "node_id": node_id,
                        "approach_id": ap_id,
                        "outcome": outcome,
                    },
                    details={
                        "approach_id": ap_id,
                        "outcome": outcome,
                        "required": True,
                    },
                    allowed={
                        "actions": _selected_available(index_a, node_id),
                        "outcomes": [outcome],
                        "targets": index_a.allowed_targets(node_id),
                    },
                )
            )

    # 8. Улики: sources и reveal_clue на исходах.
    clues_a = index_a.clues
    clue_id_counts = Counter(
        clue.get("id") for clue in clues_a if isinstance(clue.get("id"), str)
    )
    duplicate_clue_ids = {
        cid for cid, count in clue_id_counts.items() if count > 1
    }
    relevant_clue_ids: set[str] = set()
    for index in (index_b, index_a):
        for clue in index.clues:
            cid = clue.get("id")
            if not isinstance(cid, str):
                continue
            sources = clue.get("sources")
            if isinstance(sources, list) and any(
                isinstance(source, dict) and source.get("node_id") == node_id
                for source in sources
            ):
                relevant_clue_ids.add(cid)
    for cid in sorted(duplicate_clue_ids & relevant_clue_ids):
        conflicts.append(
            _conflict(
                "ambiguous_duplicate",
                f"clue:{cid}:duplicate",
                f"ID улики «{cid}» повторяется; источники неоднозначны.",
                action="manual_review",
                entity={"clue_id": cid},
                details={"category": "clue", "duplicate_ids": [cid]},
            )
        )

    # Ищем источники в B и A (объединение, чтобы не потерять старые ссылки).
    def _clue_source_groups(index: GraphIndex) -> dict[tuple[str, str], dict[str, Any]]:
        groups: dict[tuple[str, str], dict[str, Any]] = {}
        for clue_index, clue in enumerate(index.clues):
            cid = clue.get("id")
            if not isinstance(cid, str) or cid in duplicate_clue_ids:
                continue
            sources = clue.get("sources")
            if not isinstance(sources, list):
                continue
            for source_index, source in enumerate(sources):
                if not isinstance(source, dict):
                    continue
                if source.get("node_id") != node_id:
                    continue
                ap_id = source.get("approach_id")
                if not isinstance(ap_id, str):
                    continue
                key = (cid, ap_id)
                entry = groups.setdefault(
                    key,
                    {
                        "clue_id": cid,
                        "node_id": node_id,
                        "approach_id": ap_id,
                        "occurrences": 0,
                        "paths": [],
                    },
                )
                entry["occurrences"] += 1
                entry["paths"].append(
                    f"adventure.clues[{clue_index}].sources[{source_index}].approach_id"
                )
        return groups

    groups_a = _clue_source_groups(index_a)
    groups_b = _clue_source_groups(index_b)
    all_actions_a = _all_available(index_a)
    all_outcomes_a = _action_outcome_union(index_a)
    for key_tuple in sorted(set(groups_a) | set(groups_b)):
        cid, ap_id = key_tuple
        info_a = groups_a.get(key_tuple)
        info_b = groups_b.get(key_tuple)
        occurrences_before = info_b["occurrences"] if info_b else 0
        occurrences_after = info_a["occurrences"] if info_a else 0
        chosen = info_a or info_b
        assert chosen is not None
        source_paths = sorted(chosen["paths"])
        path = source_paths[0]
        effective_count = occurrences_after if info_a is not None else occurrences_before
        grouped_scope = effective_count > 1 or occurrences_before > 1
        conflict_key = f"clue:{cid}:source:{node_id}:{ap_id}"
        action_a = index_a.resolve_action(node_id, ap_id)
        action_b = index_b.resolve_action(node_id, ap_id)
        prev_reveal = _reveal_outcomes_for(action_b, cid)
        current_reveal = _reveal_outcomes_for(action_a, cid)
        allowed_for_clue = {
            "actions": all_actions_a,
            "outcomes": all_outcomes_a,
            "targets": [],
        }
        entity = {"clue_id": cid, "node_id": node_id, "approach_id": ap_id}
        grouped_details = {
            "occurrences": effective_count,
            "occurrences_before": occurrences_before,
            "occurrences_after": occurrences_after,
            "grouped_scope": grouped_scope,
            "source_paths": source_paths,
        }
        if action_a is None:
            conflicts.append(
                _conflict(
                    "clue_source_missing_action",
                    conflict_key,
                    f"Улика «{cid}» ссылается на отсутствующий способ «{ap_id}» в сцене "
                    f"«{node_id}». Выберите действие и исход, раскрывающие улику.",
                    action="rebind_clue_source",
                    path=path,
                    entity=entity,
                    details={
                        "clue_id": cid,
                        "node_id": node_id,
                        "approach_id": ap_id,
                        "previous_outcomes_with_reveal": prev_reveal,
                        "current_outcomes_with_reveal": [],
                        **grouped_details,
                    },
                    allowed=allowed_for_clue,
                )
            )
            dep_status = "missing"
        elif not current_reveal:
            conflicts.append(
                _conflict(
                    "clue_source_not_revealed",
                    conflict_key,
                    f"Способ «{ap_id}» в сцене «{node_id}» больше не раскрывает улику «{cid}» "
                    "ни на одном исходе. Выберите действие и исход, раскрывающие улику.",
                    action="rebind_clue_source",
                    path=path,
                    entity=entity,
                    details={
                        "clue_id": cid,
                        "node_id": node_id,
                        "approach_id": ap_id,
                        "previous_outcomes_with_reveal": prev_reveal,
                        "current_outcomes_with_reveal": [],
                        **grouped_details,
                    },
                    allowed=allowed_for_clue,
                )
            )
            dep_status = "missing"
        elif prev_reveal != current_reveal and ap_id in affected_action_ids:
            conflicts.append(
                _conflict(
                    "clue_effect_outcome_changed",
                    conflict_key,
                    f"У способа «{ap_id}» изменены исходы раскрытия улики «{cid}»: "
                    f"{', '.join(prev_reveal) or 'нет'} → {', '.join(current_reveal) or 'нет'}.",
                    action="rebind_clue_source",
                    path=path,
                    entity=entity,
                    details={
                        "clue_id": cid,
                        "node_id": node_id,
                        "approach_id": ap_id,
                        "previous_outcomes_with_reveal": prev_reveal,
                        "current_outcomes_with_reveal": current_reveal,
                        **grouped_details,
                    },
                    allowed=allowed_for_clue,
                )
            )
            dep_status = "changed"
        else:
            dep_status = (
                "changed"
                if ap_id in affected_action_ids
                or occurrences_before != occurrences_after
                else "unchanged"
            )
        add_dependency(
            conflict_key,
            "clue_source",
            status=dep_status,
            node_id_value=node_id,
            approach_id=ap_id,
            path=path,
            details={
                "clue_id": cid,
                "node_id": node_id,
                "approach_id": ap_id,
                "outcomes_with_reveal_before": prev_reveal,
                "outcomes_with_reveal_after": current_reveal,
                "occurrences_before": occurrences_before,
                "occurrences_after": occurrences_after,
                "source_paths": source_paths,
            },
        )

    # Эффекты reveal_clue на исходах выбранной сцены в B и A.
    effects_b = _reveal_effect_map(index_b, node_id)
    effects_a = _reveal_effect_map(index_a, node_id)
    def _effect_base(item: dict[str, Any]) -> str:
        return (
            f"clue:{item['clue_id']}:effect:{node_id}:"
            f"{item['approach_id']}:{item['outcome']}"
        )

    effect_counts_b = Counter(_effect_base(item) for item in effects_b.values())
    effect_counts_a = Counter(_effect_base(item) for item in effects_a.values())
    for effect_key in sorted(set(effects_b) | set(effects_a)):
        info = effects_a.get(effect_key) or effects_b[effect_key]
        base_key = _effect_base(info)
        occurrences_before = effect_counts_b[base_key]
        occurrences_after = effect_counts_a[base_key]
        if effect_key in effects_b and effect_key in effects_a:
            status = (
                "changed"
                if info["approach_id"] in affected_action_ids
                or occurrences_before != occurrences_after
                else "unchanged"
            )
        elif effect_key in effects_b:
            status = "missing"
        else:
            status = "added"
        add_dependency(
            effect_key,
            "clue_effect",
            status=status,
            node_id_value=node_id,
            approach_id=info["approach_id"],
            details={
                **info,
                "effect_kind": "reveal_clue",
                "present_before": effect_key in effects_b,
                "present_after": effect_key in effects_a,
                "occurrences_before": occurrences_before,
                "occurrences_after": occurrences_after,
            },
        )

    # 9. Шаги маршрутов задач (B ∪ A).
    steps_a = _route_steps(index_a)
    steps_b = _route_steps(index_b)
    # Дубли задач/маршрутов среди затронутых шагов.
    task_counts = Counter(
        task.get("id") for task in index_a.tasks if isinstance(task.get("id"), str)
    )
    for task in index_a.tasks:
        if not isinstance(task, dict) or not isinstance(task.get("id"), str):
            continue
        task_id = task["id"]
        routes = task.get("routes")
        if not isinstance(routes, list):
            continue
        route_counts = Counter(
            route.get("id")
            for route in routes
            if isinstance(route, dict) and isinstance(route.get("id"), str)
        )
        affected_routes = {
            step["route_id"]
            for step in steps_a
            if step["task_id"] == task_id and step["node_id"] == node_id
        }
        if task_counts[task_id] > 1 and affected_routes:
            conflicts.append(
                _conflict(
                    "ambiguous_duplicate",
                    f"task:{task_id}:duplicate",
                    f"ID задачи «{task_id}» повторяется; маршрут неоднозначен.",
                    action="manual_review",
                    entity={"task_id": task_id},
                    details={"category": "task", "duplicate_ids": [task_id]},
                )
            )
        for route_id in sorted(affected_routes):
            if route_counts[route_id] > 1:
                conflicts.append(
                    _conflict(
                        "ambiguous_duplicate",
                        f"task:{task_id}:routes:duplicate:{route_id}",
                        f"ID маршрута «{route_id}» в задаче «{task_id}» повторяется.",
                        action="manual_review",
                        entity={"task_id": task_id, "route_id": route_id},
                        details={"category": "route", "duplicate_ids": [route_id]},
                    )
                )

    def _route_step_groups(
        steps: list[dict[str, Any]],
    ) -> dict[tuple[str, str, str, str], dict[str, Any]]:
        groups: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for step in steps:
            if step["node_id"] != node_id or not isinstance(step["approach_id"], str):
                continue
            identity = (
                step["task_id"],
                step["route_id"],
                step["node_id"],
                step["approach_id"],
            )
            entry = groups.setdefault(
                identity,
                {
                    "identity": identity,
                    "occurrences": 0,
                    "paths": [],
                },
            )
            entry["occurrences"] += 1
            entry["paths"].append(step["path"])
        return groups

    route_groups_a = _route_step_groups(steps_a)
    route_groups_b = _route_step_groups(steps_b)
    for identity in sorted(set(route_groups_a) | set(route_groups_b)):
        task_id, route_id, _, ap_id = identity
        info_a = route_groups_a.get(identity)
        info_b = route_groups_b.get(identity)
        occurrences_before = info_b["occurrences"] if info_b else 0
        occurrences_after = info_a["occurrences"] if info_a else 0
        chosen = info_a or info_b
        assert chosen is not None
        step_paths = sorted(chosen["paths"])
        path = step_paths[0]
        effective_count = occurrences_after if info_a is not None else occurrences_before
        grouped_scope = effective_count > 1 or occurrences_before > 1
        dep_key = f"task:{task_id}:route:{route_id}:step:{node_id}:{ap_id}"
        action_a = index_a.resolve_action(node_id, ap_id)
        details_base = {
            "task_id": task_id,
            "route_id": route_id,
            "node_id": node_id,
            "approach_id": ap_id,
            "occurrences": effective_count,
            "occurrences_before": occurrences_before,
            "occurrences_after": occurrences_after,
            "grouped_scope": grouped_scope,
            "step_paths": step_paths,
        }
        if action_a is None:
            conflicts.append(
                _conflict(
                    "route_step_missing_action",
                    dep_key,
                    f"Шаг маршрута «{route_id}» задачи «{task_id}» ссылается на отсутствующий "
                    f"способ «{ap_id}» в сцене «{node_id}».",
                    action="rebind_route_step",
                    path=path,
                    entity={
                        "task_id": task_id,
                        "route_id": route_id,
                        "node_id": node_id,
                        "approach_id": ap_id,
                    },
                    details=details_base,
                    allowed={
                        "actions": all_actions_a,
                        "outcomes": all_outcomes_a,
                        "targets": [],
                    },
                )
            )
            dep_status = "missing"
        else:
            dep_status = (
                "changed"
                if ap_id in affected_action_ids
                or occurrences_before != occurrences_after
                else "unchanged"
            )
        add_dependency(
            dep_key,
            "route_step",
            status=dep_status,
            node_id_value=node_id,
            approach_id=ap_id,
            path=path,
            details=details_base,
        )

    # 10. retry_of: ссылки B∪A, проверка/порог и failure-стрелка.
    retry_b = {(item["node_id"], item["approach_id"]): item for item in index_b.retry_references()}
    retry_a = {(item["node_id"], item["approach_id"]): item for item in index_a.retry_references()}

    def _retry_target(ref: dict[str, Any]) -> tuple[Any, Any]:
        return (ref["retry_node_id"], ref["retry_approach_id"])

    def _retry_key(ref: dict[str, Any]) -> str:
        return (
            f"retry:{ref['node_id']}:{ref['approach_id']}->"
            f"{ref['retry_node_id']}:{ref['retry_approach_id']}"
        )

    def _retry_path(ref: dict[str, Any]) -> str:
        return (
            f"{ref['node_record']['path']}.approaches[{ref['approach_index']}].retry_of"
        )

    def _retry_entity(ref: dict[str, Any]) -> dict[str, Any]:
        return {
            "retry_node_id": ref["node_id"],
            "retry_approach_id": ref["approach_id"],
            "source_node_id": ref["retry_node_id"],
            "source_approach_id": ref["retry_approach_id"],
        }

    def _retry_in_scope(ref: dict[str, Any]) -> bool:
        return ref["retry_node_id"] == node_id or ref["node_id"] == node_id

    def _approach_survives(index: GraphIndex, target_node: str, target_ap: str) -> bool:
        node = index.unique_scene_node(target_node)
        if node is None:
            return False
        approaches = node.get("approaches")
        return isinstance(approaches, list) and any(
            isinstance(approach, dict) and approach.get("id") == target_ap
            for approach in approaches
        )

    @cache
    def retry_options(source_node: str | None, retry_node: str, difficulty: int | None) -> dict[str, Any]:
        # A retry has a fixed destination. A different failure destination is not a repair.
        targets = [t for t in index_a.allowed_targets(source_node) if t["node_id"] == retry_node] if source_node else []
        actions = [
            action
            for action in index_a.available_actions(only_node_id=source_node)
            if action["has_check"] and "failure" in action["outcomes"]
            and type(action["difficulty"]) is int and (difficulty is None or action["difficulty"] < difficulty)
        ] if targets else []
        return {"actions": actions, "targets": targets, "outcomes": ["failure"]}

    for retry_identity in sorted(set(retry_b) | set(retry_a)):
        ref_b = retry_b.get(retry_identity)
        ref_a = retry_a.get(retry_identity)
        mode = "both"
        ref: dict[str, Any]
        if ref_b is not None and ref_a is not None:
            if _retry_target(ref_b) != _retry_target(ref_a):
                if _retry_in_scope(ref_b):
                    old_entity = _retry_entity(ref_b)
                    new_entity = _retry_entity(ref_a)
                    old_key = _retry_key(ref_b)
                    conflicts.append(
                        _conflict(
                            "retry_reference_changed",
                            f"retry:{ref_b['node_id']}:{ref_b['approach_id']}:changed",
                            f"У способа «{ref_b['approach_id']}» в сцене «{ref_b['node_id']}» "
                            f"изменена ссылка retry_of: "
                            f"«{ref_b['retry_node_id']}»/{ref_b['retry_approach_id']} → "
                            f"«{ref_a['retry_node_id']}»/{ref_a['retry_approach_id']}.",
                            action="manual_review",
                            path=_retry_path(ref_a),
                            entity=new_entity,
                            details={
                                **new_entity,
                                "previous": old_entity,
                                "next": new_entity,
                            },
                        )
                    )
                    add_dependency(
                        old_key,
                        "retry_reference",
                        status="missing",
                        node_id_value=ref_b["retry_node_id"]
                        if isinstance(ref_b["retry_node_id"], str)
                        else None,
                        approach_id=ref_b["retry_approach_id"]
                        if isinstance(ref_b["retry_approach_id"], str)
                        else None,
                        path=_retry_path(ref_a),
                        details={**old_entity, "removed_in_author": True, "changed": True},
                    )
                mode = "changed_new"
                ref = ref_a
            else:
                ref = ref_a
        elif ref_b is not None:
            if _retry_in_scope(ref_b):
                old_key = _retry_key(ref_b)
                old_entity = _retry_entity(ref_b)
                retry_path = _retry_path(ref_b)
                survives = _approach_survives(
                    index_a, ref_b["node_id"], ref_b["approach_id"]
                )
                conflicts.append(
                    _conflict(
                        "retry_reference_removed",
                        old_key,
                        f"У способа «{ref_b['approach_id']}» в сцене «{ref_b['node_id']}» "
                        f"удалена ссылка retry_of на "
                        f"«{ref_b['retry_node_id']}»/{ref_b['retry_approach_id']}».",
                        action="manual_review",
                        path=retry_path,
                        entity=old_entity,
                        details={
                            **old_entity,
                            "removed_in_author": True,
                            "surviving_approach": survives,
                        },
                    )
                )
                add_dependency(
                    old_key,
                    "retry_reference",
                    status="missing",
                    node_id_value=ref_b["retry_node_id"]
                    if isinstance(ref_b["retry_node_id"], str)
                    else None,
                    approach_id=ref_b["retry_approach_id"]
                    if isinstance(ref_b["retry_approach_id"], str)
                    else None,
                    path=retry_path,
                    details={
                        **old_entity,
                        "removed_in_author": True,
                        "surviving_approach": survives,
                    },
                )
            continue
        else:
            assert ref_a is not None
            mode = "added"
            ref = ref_a

        if not _retry_in_scope(ref):
            continue
        retry_node = ref["node_id"]
        retry_ap = ref["approach_id"]
        source_node = ref["retry_node_id"]
        source_ap = ref["retry_approach_id"]
        key = _retry_key(ref)
        retry_path = _retry_path(ref)
        entity = _retry_entity(ref)
        details: dict[str, Any] = dict(entity)
        if mode != "both":
            details["added_in_author"] = True
        retry_action = index_a.resolve_action(retry_node, retry_ap)
        if retry_action is None:
            continue
        retry_check = retry_action.check
        retry_difficulty = retry_check.get("difficulty") if isinstance(retry_check, dict) else None
        options = retry_options(
            source_node if isinstance(source_node, str) else None,
            retry_node,
            retry_difficulty if type(retry_difficulty) is int else None,
        )
        prev_action = (
            index_a.resolve_action(source_node, source_ap)
            if isinstance(source_node, str) and isinstance(source_ap, str)
            else None
        )
        if prev_action is None:
            conflicts.append(
                _conflict(
                    "retry_reference_missing",
                    key,
                    f"Повтор в «{retry_node}»/{retry_ap} ссылается на отсутствующий способ "
                    f"«{source_ap}» в сцене «{source_node}».",
                    action="manual_review",
                    path=retry_path,
                    entity=entity,
                    details=details,
                    allowed=options,
                )
            )
            add_dependency(
                key,
                "retry_reference",
                status="missing",
                node_id_value=source_node if isinstance(source_node, str) else None,
                approach_id=source_ap if isinstance(source_ap, str) else None,
                path=retry_path,
                details=details,
            )
            continue
        source_check = prev_action.check
        if not isinstance(retry_check, dict) or not isinstance(source_check, dict):
            conflicts.append(
                _conflict(
                    "retry_check_missing",
                    key,
                    f"Для повтора «{retry_ap}» и исходного способа «{source_ap}» нужны проверки.",
                    action="manual_review",
                    path=retry_path,
                    entity=entity,
                    details={
                        **details,
                        "retry_has_check": isinstance(retry_check, dict),
                        "source_has_check": isinstance(source_check, dict),
                    },
                    allowed=options,
                )
            )
            dep_status = "missing"
        else:
            source_difficulty = source_check.get("difficulty")
            failure_link = False
            for record in index_a.transitions:
                transition = record["transition"]
                if (
                    transition.get("from_node_id") == source_node
                    and transition.get("to_node_id") == retry_node
                ):
                    trigger = transition.get("trigger")
                    if (
                        isinstance(trigger, dict)
                        and trigger.get("kind") == "approach"
                        and trigger.get("approach_id") == source_ap
                        and trigger.get("outcome") == "failure"
                    ):
                        failure_link = True
                        break
            if (
                isinstance(retry_difficulty, int)
                and isinstance(source_difficulty, int)
                and retry_difficulty <= source_difficulty
            ):
                conflicts.append(
                    _conflict(
                        "retry_threshold",
                        key,
                        f"Сложность повтора ({retry_difficulty}) должна быть строго выше "
                        f"исходной ({source_difficulty}) для «{source_ap}».",
                        action="manual_review",
                        path=retry_path,
                        entity=entity,
                        details={
                            **details,
                            "retry_difficulty": retry_difficulty,
                            "source_difficulty": source_difficulty,
                            "minimum_difficulty": source_difficulty + 1,
                        },
                        allowed=options,
                    )
                )
                dep_status = "changed"
            elif not failure_link:
                conflicts.append(
                    _conflict(
                        "retry_failure_link",
                        key,
                        f"Повтор в «{retry_node}»/{retry_ap} должен опираться на failure-переход "
                        f"из ({source_node}, {source_ap}).",
                        action="manual_review",
                        path=retry_path,
                        entity=entity,
                        details={**details, "failure_link": False},
                        allowed=options,
                    )
                )
                dep_status = "missing"
            else:
                if mode in ("added", "changed_new"):
                    dep_status = "added"
                else:
                    dep_status = (
                        "changed"
                        if (
                            source_node == node_id
                            and source_ap in affected_action_ids
                        )
                        or (
                            retry_node == node_id
                            and retry_ap in affected_action_ids
                        )
                        else "unchanged"
                    )
            details.update(
                {
                    "retry_difficulty": retry_difficulty,
                    "source_difficulty": source_difficulty,
                    "failure_link": failure_link,
                }
            )
        add_dependency(
            key,
            "retry_reference",
            status=dep_status,
            node_id_value=source_node if isinstance(source_node, str) else None,
            approach_id=source_ap if isinstance(source_ap, str) else None,
            path=retry_path,
            details=details,
        )

    # 11. Неизвестные затронутые связи и дубли узлов не прячем.
    for path in sorted(
        set(find_unhandled_action_references(document, removed_approach_ids))
        | set(find_unhandled_action_references(author_document, removed_approach_ids))
    ):
        conflicts.append(
            _conflict(
                "unknown_action_reference",
                f"unknown:{path}",
                f"Найдена неизвестная ссылка на удалённый способ: {path}. "
                "Автоматическое согласование заблокировано.",
                action="manual_review",
                path=path,
                details={"path": path},
            )
        )
    for index in (index_a, index_b):
        for dup_node_id, records in sorted(index.nodes_by_id.items()):
            if len(records) > 1 and dup_node_id != node_id:
                conflicts.append(
                    _conflict(
                        "ambiguous_duplicate",
                        f"node:{dup_node_id}:duplicate",
                        f"В документе несколько узлов с id «{dup_node_id}»; связи неоднозначны.",
                        action="manual_review",
                        entity={"node_id": dup_node_id},
                        details={"category": "node", "duplicate_ids": [dup_node_id]},
                    )
                )

    # 12. Структурная достижимость/финалы (не реальная проходимость validator).
    reachable_b = index_b.structural_reachable_nodes()
    reachable_a = index_a.structural_reachable_nodes()
    ending_records = index_a.ending_nodes()
    for record in ending_records:
        ending_id = record["node"].get("id")
        if not isinstance(ending_id, str):
            continue
        before = ending_id in reachable_b
        after = ending_id in reachable_a
        status = "unchanged" if before == after else "changed"
        add_dependency(
            f"reachability:ending:{ending_id}",
            "reachability",
            status=status,
            node_id_value=ending_id,
            path=record["path"],
            details={
                "ending_id": ending_id,
                "turn": record["turn_number"],
                "structural": True,
                "reachable_before": before,
                "reachable_after": after,
            },
        )
        if before and not after:
            conflicts.append(
                _conflict(
                    "structural_reachability_lost",
                    f"reachability:ending:{ending_id}",
                    f"Финал «{ending_id}» структурно достижим в B, но недостижим в A. "
                    "Это структурная проверка по переходам, а не оценка проходимости.",
                    action="manual_review",
                    path=record["path"],
                    entity={"ending_id": ending_id},
                    details={
                        "ending_id": ending_id,
                        "structural": True,
                        "reachable_before": before,
                        "reachable_after": after,
                    },
                )
            )
    all_node_ids = sorted(set(index_a.nodes_by_id) | set(index_b.nodes_by_id))
    for other_id in all_node_ids:
        before = other_id in reachable_b
        after = other_id in reachable_a
        if before == after:
            continue
        record = (
            index_a.nodes_by_id.get(other_id)
            or index_b.nodes_by_id.get(other_id)
            or [None]
        )[0]
        if not isinstance(record, dict):
            continue
        add_dependency(
            f"reachability:node:{other_id}",
            "reachability",
            status="changed",
            node_id_value=other_id,
            path=record["path"],
            details={
                "node_id": other_id,
                "turn": record["turn_number"],
                "structural": True,
                "reachable_before": before,
                "reachable_after": after,
            },
        )
        if before and not after:
            conflicts.append(
                _conflict(
                    "structural_reachability_lost",
                    f"reachability:node:{other_id}",
                    f"Узел «{other_id}» структурно достижим в B, но недостижим в A. "
                    "Это структурная проверка по переходам, а не оценка проходимости.",
                    action="manual_review",
                    path=record["path"],
                    entity={"node_id": other_id},
                    details={
                        "node_id": other_id,
                        "structural": True,
                        "reachable_before": before,
                        "reachable_after": after,
                    },
                )
            )

    # 13. Валидатор: связанные новые проблемы отдельно от старых посторонних.
    baseline_issues = _safe_validate_adventure(document)
    after_issues = _safe_validate_adventure(author_document)
    baseline_counts = Counter(
        _validation_identity(document, item) for item in baseline_issues
    )
    issue_list: list[dict[str, Any]] = []
    for item in baseline_issues:
        path = item.get("path") or "(корень)"
        issue_list.append(
            _issue(
                "validation",
                _validation_issue_key(document, item, baseline=True),
                _safe_display_text(item.get("message", "")),
                path=path,
                action="fix_validation",
                related=False,
                details={"baseline": True},
            )
        )
    # Собираем префиксы путей, которые считаются связанными с правкой.
    related_prefixes: set[str] = {selected_record["path"]}
    for record in index_a.outgoing.get(node_id, []) + index_a.incoming.get(node_id, []):
        related_prefixes.add(record["path"])
    for clue_index, clue in enumerate(index_a.clues):
        cid = clue.get("id")
        if isinstance(cid, str) and cid in relevant_clue_ids:
            related_prefixes.add(f"adventure.clues[{clue_index}]")
    for step in steps_a:
        if step["node_id"] == node_id:
            related_prefixes.add(
                f"adventure.tasks[{step['task_index']}].routes[{step['route_index']}]"
            )
    for ref in index_a.retry_references():
        if ref["retry_node_id"] == node_id or ref["node_id"] == node_id:
            related_prefixes.add(
                f"{ref['node_record']['path']}.approaches[{ref['approach_index']}]"
            )

    def is_related_path(path: str | None) -> bool:
        if not path:
            return False
        return any(
            path == prefix or path.startswith(prefix + ".") or path.startswith(prefix + "[")
            for prefix in related_prefixes
        )

    for item in after_issues:
        identity = _validation_identity(author_document, item)
        if baseline_counts[identity] > 0:
            baseline_counts[identity] -= 1
            continue
        path = item.get("path") or "(корень)"
        issue_list.append(
            _issue(
                "validation",
                _validation_issue_key(author_document, item, baseline=False),
                _safe_display_text(item.get("message", "")),
                path=path,
                action="fix_validation",
                related=is_related_path(path),
                details={"baseline": False},
            )
        )

    dependencies = _dedupe_dependencies(dependencies)
    conflicts = _dedupe_conflicts(conflicts)
    if conflicts:
        status = "needs_clarification"
    elif any(
        issue["related"] and issue["code"] == "validation"
        for issue in issue_list
    ):
        status = "validation_failed"
    else:
        status = "analyzed"
    return finish(
        status,
        changes=changes,
        dependencies=dependencies,
        conflicts=conflicts,
        issues=issue_list,
    )
