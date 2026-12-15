"""Структурный diff JSON-документов по индексам и проверка авторских правок."""

from __future__ import annotations

import copy
import json
from collections import Counter
from dataclasses import dataclass
from typing import Any

MAX_DIFF_DEPTH = 100


class _Absent:
    def __repr__(self) -> str:
        return "ABSENT"

    def __copy__(self) -> _Absent:
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> _Absent:
        return self


ABSENT = _Absent()


@dataclass(frozen=True)
class Change:
    tokens: tuple[str | int, ...]
    path: str
    kind: str
    baseline_value: Any
    author_value: Any


def format_path(tokens: tuple[str | int, ...]) -> str:
    """Собирает читаемый путь из токенов: `adventure.transitions[1].trigger.approach_id`."""
    parts: list[str] = []
    for token in tokens:
        if isinstance(token, int) and not isinstance(token, bool):
            parts.append(f"[{token}]")
        else:
            separator = "." if parts else ""
            parts.append(f"{separator}{token}")
    return "".join(parts) or "(корень)"


def parse_path(path: str) -> tuple[str | int, ...]:
    """Разбирает строку пути вида `a.b[0].c` в последовательность токенов."""
    if not isinstance(path, str):
        raise ValueError("путь должен быть строкой")
    tokens: list[str | int] = []
    buffer = ""
    index = 0
    while index < len(path):
        char = path[index]
        if char == ".":
            if not buffer:
                if tokens and isinstance(tokens[-1], int):
                    index += 1
                    continue
                raise ValueError("пустой сегмент пути")
            tokens.append(buffer)
            buffer = ""
        elif char == "[":
            if buffer:
                tokens.append(buffer)
                buffer = ""
            end = path.find("]", index)
            if end < 0:
                raise ValueError("незакрытая скобка в пути")
            inner = path[index + 1 : end]
            if not inner or any(char not in "0123456789" for char in inner):
                raise ValueError("индекс списка должен быть неотрицательным ASCII-целым")
            tokens.append(int(inner))
            index = end
        elif char in "] ":
            raise ValueError("недопустимый символ в пути")
        else:
            buffer += char
        index += 1
    if buffer:
        tokens.append(buffer)
    if not tokens:
        raise ValueError("пустой путь")
    return tuple(tokens)


def _safe_copy(value: Any) -> Any:
    try:
        return copy.deepcopy(value)
    except Exception:
        return value


def _deep_equal_inner(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, str) and isinstance(right, str):
        return left == right
    if isinstance(left, dict) and isinstance(right, dict):
        left_keys = set(left.keys())
        right_keys = set(right.keys())
        if left_keys != right_keys:
            return False
        return all(_deep_equal_inner(left[key], right[key]) for key in left_keys)
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return False
        return all(_deep_equal_inner(left[index], right[index]) for index in range(len(left)))
    if isinstance(left, (dict, list)) or isinstance(right, (dict, list)):
        return False
    try:
        result = left == right
    except Exception:
        return False
    return result if isinstance(result, bool) else False


def _deep_equal(left: Any, right: Any) -> bool:
    try:
        return _deep_equal_inner(left, right)
    except Exception:
        return False


def _record_change(
    changes: list[Change],
    tokens: tuple[str | int, ...],
    kind: str,
    baseline_value: Any,
    author_value: Any,
) -> None:
    changes.append(
        Change(
            tokens=tokens,
            path=format_path(tokens),
            kind=kind,
            baseline_value=_safe_copy(baseline_value),
            author_value=_safe_copy(author_value),
        )
    )


def _diff(
    baseline: Any,
    author: Any,
    tokens: tuple[str | int, ...],
    changes: list[Change],
    depth: int = 0,
) -> None:
    if depth > MAX_DIFF_DEPTH:
        if not _deep_equal(baseline, author):
            _record_change(changes, tokens, "changed", baseline, author)
        return
    if isinstance(baseline, dict) and isinstance(author, dict):
        keys: list[Any] = list(baseline.keys())
        for key in author.keys():
            if key not in baseline:
                keys.append(key)
        for key in keys:
            child_tokens = tokens + (key,)
            if key in baseline and key not in author:
                _record_change(changes, child_tokens, "removed", baseline[key], ABSENT)
            elif key in author and key not in baseline:
                _record_change(changes, child_tokens, "added", ABSENT, author[key])
            else:
                _diff(baseline[key], author[key], child_tokens, changes, depth + 1)
        return
    if isinstance(baseline, list) and isinstance(author, list):
        for index in range(max(len(baseline), len(author))):
            child_tokens = tokens + (index,)
            if index >= len(author):
                _record_change(changes, child_tokens, "removed", baseline[index], ABSENT)
            elif index >= len(baseline):
                _record_change(changes, child_tokens, "added", ABSENT, author[index])
            else:
                _diff(baseline[index], author[index], child_tokens, changes, depth + 1)
        return
    if not _deep_equal(baseline, author):
        _record_change(changes, tokens, "changed", baseline, author)


def diff_documents(baseline: dict[str, Any], author: dict[str, Any]) -> list[Change]:
    """Рекурсивно сравнивает два JSON-документа: словари по ключам, списки по индексам."""
    changes: list[Change] = []
    _diff(baseline, author, (), changes)
    return changes


def _lookup(document: Any, tokens: tuple[str | int, ...]) -> Any:
    current = document
    for token in tokens:
        if isinstance(token, int) and not isinstance(token, bool):
            if not isinstance(current, list) or token < 0 or token >= len(current):
                return ABSENT
            current = current[token]
        else:
            if not isinstance(current, dict) or token not in current:
                return ABSENT
            current = current[token]
    return current


def _is_exempt(
    tokens: tuple[str | int, ...],
    exempt_paths: tuple[tuple[str | int, ...], ...],
) -> bool:
    """Исключение действует только для точного совпадения пути, не для его поддерева."""
    return any(tokens == exempt for exempt in exempt_paths)


def _has_descendant_exempt(
    tokens: tuple[str | int, ...],
    exempt_paths: tuple[tuple[str | int, ...], ...],
) -> bool:
    prefix_len = len(tokens)
    return any(len(exempt) > prefix_len and exempt[:prefix_len] == tokens for exempt in exempt_paths)


def _brief(value: Any, limit: int = 120) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False)
    except Exception:
        text = repr(value)
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def _reason(change: Change, candidate_value: Any, display_path: str | None = None) -> str:
    path = display_path if display_path is not None else change.path
    if change.kind == "changed":
        proposed = "отсутствует" if candidate_value is ABSENT else _brief(candidate_value)
        return (
            f"путь {path}: модель меняет значение, изменённое автором "
            f"(у автора {_brief(change.author_value)}, предлагает {proposed})"
        )
    if change.kind == "removed":
        proposed = "отсутствует" if candidate_value is ABSENT else _brief(candidate_value)
        return (
            f"путь {path}: модель восстанавливает удалённое автором значение "
            f"(предлагает {proposed})"
        )
    if candidate_value is ABSENT:
        return (
            f"путь {path}: модель удаляет добавленное автором значение "
            f"({_brief(change.author_value)})"
        )
    return (
        f"путь {path}: модель меняет добавленное автором значение "
        f"(у автора {_brief(change.author_value)}, предлагает {_brief(candidate_value)})"
    )


def _element_identity_reason(
    baseline_doc: Any,
    author_doc: Any,
    candidate_doc: Any,
    tokens: tuple[str | int, ...],
    exempt_paths: tuple[tuple[str | int, ...], ...],
    display_prefix: tuple[str | int, ...] = (),
) -> str | None:
    """Ловит перестановку элементов списка, при которой значение по индексу осталось прежним.

    Для каждого списка-предка пути ищет элемент-словарь со строковым ``id``. Если в авторе
    у элемента есть такой ``id``, в кандидате под тем же путём должен остаться тот же ``id``.
    Иначе элемент подменён (например, переходы переставлены местами и правка автора
    «переехала» на другой переход). Единственное исключение — путь ``id`` в exempt_paths
    (режим узла): тогда модель может вернуть сохранённое (baseline) значение ``id``.
    """
    for position, token in enumerate(tokens):
        if not isinstance(token, int) or isinstance(token, bool):
            continue
        element_path = tokens[: position + 1]
        author_element = _lookup(author_doc, element_path)
        if not isinstance(author_element, dict):
            continue
        author_id = author_element.get("id")
        if not isinstance(author_id, str):
            continue
        candidate_element = _lookup(candidate_doc, element_path)
        if candidate_element is ABSENT:
            # Элемент удалён целиком — это ловит обычная проверка значения по пути.
            continue
        candidate_id = (
            candidate_element.get("id")
            if isinstance(candidate_element, dict) and "id" in candidate_element
            else ABSENT
        )
        if isinstance(candidate_id, str) and candidate_id == author_id:
            continue
        id_path = element_path + ("id",)
        if id_path in exempt_paths:
            baseline_element = _lookup(baseline_doc, element_path)
            if isinstance(baseline_element, dict) and "id" in baseline_element:
                baseline_id = baseline_element["id"]
                if candidate_id is not ABSENT and _deep_equal(candidate_id, baseline_id):
                    continue
        return (
            f"подмена элемента списка: под путём "
            f"{format_path(tuple(display_prefix) + id_path)} в кандидате другой id "
            f"(у автора {_brief(author_id)}, в кандидате {_brief(candidate_id)})"
        )
    return None


def _added_entity_violations(
    author_entity: Any,
    candidate_entity: Any,
    exempt_paths: tuple[tuple[str | int, ...], ...],
    display_prefix: tuple[str | int, ...],
) -> list[str]:
    """Защищает целую добавленную автором сущность (например, узел, которого нет в сохранённой ревизии)."""
    reasons: list[str] = []
    for change in diff_documents(author_entity, candidate_entity):
        if exempt_paths and _is_exempt(change.tokens, exempt_paths):
            continue
        path = format_path(tuple(display_prefix) + change.tokens)
        author_value = change.baseline_value
        candidate_value = change.author_value
        if candidate_value is ABSENT:
            reasons.append(
                f"путь {path}: модель удаляет добавленное автором значение ({_brief(author_value)})"
            )
        elif author_value is ABSENT:
            reasons.append(
                f"путь {path}: модель добавляет значение в добавленную автором сущность "
                f"({_brief(candidate_value)})"
            )
        else:
            reasons.append(
                f"путь {path}: модель меняет добавленное автором значение "
                f"(у автора {_brief(author_value)}, предлагает {_brief(candidate_value)})"
            )
    return reasons


def _layered_changes(versions: tuple[Any, ...]) -> list[Change]:
    """Объединяет изменения всех переходов saved→snapshot→author, оставляя последнее значение пути."""
    ordered: dict[tuple[str | int, ...], Change] = {}
    for left, right in zip(versions, versions[1:], strict=False):
        for change in diff_documents(left, right):
            ordered[change.tokens] = change
    return list(ordered.values())


_WORLD_ENTITY_FIELDS = ("locations", "passages", "factions", "npcs", "objects", "items")
_ADVENTURE_ENTITY_FIELDS = ("quests", "tasks", "clues", "branches", "transitions")
_ROOT_ENTITY_FIELDS = (*_WORLD_ENTITY_FIELDS, *_ADVENTURE_ENTITY_FIELDS, "approaches", "nodes", "routes")


def _element_id(element: Any) -> str | None:
    if isinstance(element, dict) and isinstance(element.get("id"), str):
        return element["id"]
    return None


def _collect_entity_list(
    collection: Any,
    tokens: tuple[str | int, ...],
) -> tuple[Counter[str], list[tuple[tuple[str | int, ...], str]]]:
    counts: Counter[str] = Counter()
    occurrences: list[tuple[tuple[str | int, ...], str]] = []
    if not isinstance(collection, list):
        return counts, occurrences
    for index, item in enumerate(collection):
        identifier = _element_id(item)
        if identifier is not None:
            counts[identifier] += 1
            occurrences.append((tokens + (index,), identifier))
    return counts, occurrences


def _extract_scoped_entity_collections(
    doc: Any,
) -> tuple[
    dict[tuple[Any, ...], tuple[tuple[str | int, ...], Counter[str], list[tuple[tuple[str | int, ...], str]]]],
    set[tuple[Any, ...]],
]:
    """Собирает счётчики стабильных сущностей по их фактическим областям видимости."""
    collections: dict[
        tuple[Any, ...],
        tuple[tuple[str | int, ...], Counter[str], list[tuple[tuple[str | int, ...], str]]],
    ] = {}
    ambiguous_scopes: set[tuple[Any, ...]] = set()
    if not isinstance(doc, dict):
        return collections, ambiguous_scopes

    world = doc.get("world")
    adventure = doc.get("adventure")
    if isinstance(world, dict) or isinstance(adventure, dict):
        if isinstance(world, dict):
            for field in _WORLD_ENTITY_FIELDS:
                if isinstance(world.get(field), list):
                    tokens = ("world", field)
                    counts, occs = _collect_entity_list(world[field], tokens)
                    collections[("world", field)] = (tokens, counts, occs)
        if isinstance(adventure, dict):
            for field in _ADVENTURE_ENTITY_FIELDS:
                if isinstance(adventure.get(field), list):
                    tokens = ("adventure", field)
                    counts, occs = _collect_entity_list(adventure[field], tokens)
                    collections[("adventure", field)] = (tokens, counts, occs)

            tasks = adventure.get("tasks")
            if isinstance(tasks, list):
                task_id_counts = Counter(
                    tid for task in tasks if (tid := _element_id(task)) is not None
                )
                for task_index, task in enumerate(tasks):
                    if not isinstance(task, dict) or not isinstance(task.get("routes"), list):
                        continue
                    task_id = _element_id(task)
                    routes_tokens = ("adventure", "tasks", task_index, "routes")
                    counts, occs = _collect_entity_list(task["routes"], routes_tokens)
                    if task_id is not None and task_id_counts[task_id] == 1:
                        collections[("adventure", "task_routes", task_id)] = (routes_tokens, counts, occs)
                    else:
                        if task_id is not None:
                            ambiguous_scopes.add(("adventure", "task_routes", task_id))
                        collections[("path", routes_tokens)] = (routes_tokens, counts, occs)

            turns = adventure.get("turns")
            if isinstance(turns, list):
                node_counts: Counter[str] = Counter()
                node_occs: list[tuple[tuple[str | int, ...], str]] = []
                node_id_totals: Counter[str] = Counter()
                raw_nodes: list[tuple[int, int, dict[str, Any]]] = []
                for turn_index, turn in enumerate(turns):
                    if not isinstance(turn, dict):
                        continue
                    nodes = turn.get("nodes")
                    if not isinstance(nodes, list):
                        continue
                    for node_index, node in enumerate(nodes):
                        if not isinstance(node, dict):
                            continue
                        raw_nodes.append((turn_index, node_index, node))
                        node_id = _element_id(node)
                        if node_id is not None:
                            node_id_totals[node_id] += 1
                            node_counts[node_id] += 1
                            node_occs.append((("adventure", "turns", turn_index, "nodes", node_index), node_id))
                collections[("adventure", "nodes")] = (("adventure", "turns"), node_counts, node_occs)

                for turn_index, node_index, node in raw_nodes:
                    approaches = node.get("approaches")
                    if not isinstance(approaches, list):
                        continue
                    node_id = _element_id(node)
                    ap_tokens = ("adventure", "turns", turn_index, "nodes", node_index, "approaches")
                    counts, occs = _collect_entity_list(approaches, ap_tokens)
                    if node_id is not None and node_id_totals[node_id] == 1:
                        collections[("adventure", "scene_approaches", node_id)] = (ap_tokens, counts, occs)
                    else:
                        if node_id is not None:
                            ambiguous_scopes.add(("adventure", "scene_approaches", node_id))
                        collections[("path", ap_tokens)] = (ap_tokens, counts, occs)
        return collections, ambiguous_scopes

    for field in _ROOT_ENTITY_FIELDS:
        if isinstance(doc.get(field), list):
            tokens = (field,)
            counts, occs = _collect_entity_list(doc[field], tokens)
            collections[("root", field)] = (tokens, counts, occs)
    return collections, ambiguous_scopes


def _restored_removed_entity_reasons(
    versions: tuple[Any, ...],
    author_doc: Any,
    candidate_doc: Any,
    baseline_doc: Any,
    exempt_paths: tuple[tuple[str | int, ...], ...],
    display_prefix: tuple[str | int, ...],
) -> list[str]:
    """Ловит возврат удалённой/заменённой автором сущности в другую позицию коллекции.

    Сравнивает фактические области видимости по всем переходам saved→working→text
    с итоговым авторским состоянием, не смешивая локальные ID разных сцен и не
    запрещая повторно добавленные самим автором сущности.
    """
    version_maps = [_extract_scoped_entity_collections(version) for version in versions]
    cand_map, cand_ambig = _extract_scoped_entity_collections(candidate_doc)
    ambiguous = set(cand_ambig)
    for _, amb in version_maps:
        ambiguous.update(amb)

    prev_max: dict[tuple[tuple[Any, ...], str], int] = {}
    for collections, _ in version_maps[:-1]:
        for scope, (_, counts, _) in collections.items():
            if scope in ambiguous:
                continue
            for entity_id, count in counts.items():
                key = (scope, entity_id)
                if count > prev_max.get(key, 0):
                    prev_max[key] = count

    author_collections = version_maps[-1][0]
    reasons: list[str] = []
    seen: set[tuple[tuple[Any, ...], str]] = set()
    for (scope, entity_id), max_prev_count in prev_max.items():
        author_count = (
            author_collections[scope][1].get(entity_id, 0)
            if scope in author_collections
            else 0
        )
        if author_count >= max_prev_count:
            continue
        cand_entry = cand_map.get(scope)
        if cand_entry is None:
            continue
        cand_display, cand_counts, cand_occurrences = cand_entry
        cand_count = cand_counts.get(entity_id, 0)
        if cand_count <= author_count:
            continue
        exempt_count = 0
        if exempt_paths:
            for elem_tokens, occ_id in cand_occurrences:
                if (
                    occ_id == entity_id
                    and _is_exempt(elem_tokens + ("id",), exempt_paths)
                    and _lookup(baseline_doc, elem_tokens + ("id",)) == entity_id
                ):
                    exempt_count += 1
        if cand_count - exempt_count <= author_count:
            continue
        if (scope, entity_id) in seen:
            continue
        seen.add((scope, entity_id))
        reasons.append(
            f"путь {format_path(tuple(display_prefix) + cand_display)}: модель возвращает удалённую автором "
            f"сущность с id {_brief(entity_id)} в другой позиции коллекции"
        )
    return reasons


def _subtree_violations(
    baseline_doc: Any,
    author_doc: Any,
    candidate_doc: Any,
    author_val: Any,
    candidate_val: Any,
    tokens: tuple[str | int, ...],
    parent_kind: str,
    exempt_paths: tuple[tuple[str | int, ...], ...],
    prefix: tuple[str | int, ...],
    reasons: list[str],
    depth: int = 0,
) -> None:
    """Compare author vs candidate subtree at ``tokens``, exempting only exact targeted sub-paths."""
    if exempt_paths and _is_exempt(tokens, exempt_paths):
        return
    if author_val is ABSENT and candidate_val is ABSENT:
        return

    identity_reason = _element_identity_reason(
        baseline_doc, author_doc, candidate_doc, tokens, exempt_paths, prefix
    )
    if identity_reason is not None:
        reasons.append(identity_reason)
        return

    if depth <= MAX_DIFF_DEPTH and _has_descendant_exempt(tokens, exempt_paths):
        if isinstance(author_val, dict) and isinstance(candidate_val, dict):
            keys: list[Any] = list(author_val.keys())
            for key in candidate_val.keys():
                if key not in author_val:
                    keys.append(key)
            for key in keys:
                _subtree_violations(
                    baseline_doc,
                    author_doc,
                    candidate_doc,
                    author_val[key] if key in author_val else ABSENT,
                    candidate_val[key] if key in candidate_val else ABSENT,
                    tokens + (key,),
                    parent_kind,
                    exempt_paths,
                    prefix,
                    reasons,
                    depth + 1,
                )
            return
        if isinstance(author_val, list) and isinstance(candidate_val, list):
            for index in range(max(len(author_val), len(candidate_val))):
                _subtree_violations(
                    baseline_doc,
                    author_doc,
                    candidate_doc,
                    author_val[index] if index < len(author_val) else ABSENT,
                    candidate_val[index] if index < len(candidate_val) else ABSENT,
                    tokens + (index,),
                    parent_kind,
                    exempt_paths,
                    prefix,
                    reasons,
                    depth + 1,
                )
            return
        if author_val is ABSENT and isinstance(candidate_val, dict) and candidate_val:
            for key, value in candidate_val.items():
                _subtree_violations(
                    baseline_doc,
                    author_doc,
                    candidate_doc,
                    ABSENT,
                    value,
                    tokens + (key,),
                    parent_kind,
                    exempt_paths,
                    prefix,
                    reasons,
                    depth + 1,
                )
            return
        if author_val is ABSENT and isinstance(candidate_val, list) and candidate_val:
            for index, value in enumerate(candidate_val):
                _subtree_violations(
                    baseline_doc,
                    author_doc,
                    candidate_doc,
                    ABSENT,
                    value,
                    tokens + (index,),
                    parent_kind,
                    exempt_paths,
                    prefix,
                    reasons,
                    depth + 1,
                )
            return
        if candidate_val is ABSENT and isinstance(author_val, dict) and author_val:
            for key, value in author_val.items():
                _subtree_violations(
                    baseline_doc,
                    author_doc,
                    candidate_doc,
                    value,
                    ABSENT,
                    tokens + (key,),
                    parent_kind,
                    exempt_paths,
                    prefix,
                    reasons,
                    depth + 1,
                )
            return
        if candidate_val is ABSENT and isinstance(author_val, list) and author_val:
            for index, value in enumerate(author_val):
                _subtree_violations(
                    baseline_doc,
                    author_doc,
                    candidate_doc,
                    value,
                    ABSENT,
                    tokens + (index,),
                    parent_kind,
                    exempt_paths,
                    prefix,
                    reasons,
                    depth + 1,
                )
            return

    author_absent = author_val is ABSENT
    candidate_absent = candidate_val is ABSENT
    if author_absent == candidate_absent and (author_absent or _deep_equal(candidate_val, author_val)):
        return

    display_path = format_path(prefix + tokens)
    leaf_kind = "removed" if author_absent else ("added" if parent_kind == "added" else "changed")
    leaf_change = Change(
        tokens=tokens,
        path=format_path(tokens),
        kind=leaf_kind,
        baseline_value=ABSENT,
        author_value=author_val,
    )
    reasons.append(_reason(leaf_change, candidate_val, display_path))


def author_change_violations(
    baseline_doc: Any,
    author_doc: Any,
    candidate_doc: Any,
    *,
    exempt_paths: tuple[tuple[str | int, ...], ...] = (),
    through_docs: tuple[Any, ...] = (),
    display_prefix: tuple[str | int, ...] = (),
    allow_ancestor_exempt: bool = False,
) -> list[str]:
    """Возвращает причины, по которым кандидат меняет пути, затронутые автором.

    ``through_docs`` задают промежуточные версии между ``baseline_doc`` и ``author_doc``
    (например, снапшот клиента между сохранённой ревизией и текстом редактора). Защищаются
    пути, затронутые на любом переходе, но кандидат сравнивается с ИТОГОВЫМ ``author_doc``:
    промежуточное значение или id не становится целью проверки.
    """
    normalized_exempt = tuple(tuple(path) for path in exempt_paths)
    prefix = tuple(display_prefix)
    if baseline_doc is ABSENT and isinstance(author_doc, dict):
        # Узла ещё нет в сохранённой ревизии: автор добавил сущность целиком.
        return _added_entity_violations(author_doc, candidate_doc, normalized_exempt, prefix)
    versions = (baseline_doc, *tuple(through_docs), author_doc)
    layered = _layered_changes(versions)
    reasons: list[str] = []
    for change in layered:
        if normalized_exempt and _is_exempt(change.tokens, normalized_exempt):
            continue
        identity_reason = _element_identity_reason(
            baseline_doc, author_doc, candidate_doc, change.tokens, normalized_exempt, prefix
        )
        if identity_reason is not None:
            reasons.append(identity_reason)
            continue
        candidate_value = _lookup(candidate_doc, change.tokens)
        final_author_value = _lookup(author_doc, change.tokens)
        if (
            allow_ancestor_exempt
            and normalized_exempt
            and _has_descendant_exempt(change.tokens, normalized_exempt)
        ):
            _subtree_violations(
                baseline_doc,
                author_doc,
                candidate_doc,
                final_author_value,
                candidate_value,
                change.tokens,
                change.kind,
                normalized_exempt,
                prefix,
                reasons,
            )
            continue
        author_absent = final_author_value is ABSENT
        candidate_absent = candidate_value is ABSENT
        display_path = format_path(prefix + change.tokens)
        final_change = Change(
            tokens=change.tokens,
            path=change.path,
            kind=change.kind,
            baseline_value=change.baseline_value,
            author_value=final_author_value,
        )
        if candidate_absent != author_absent:
            reasons.append(_reason(final_change, candidate_value, display_path))
            continue
        if not author_absent and not _deep_equal(candidate_value, final_author_value):
            reasons.append(_reason(final_change, candidate_value, display_path))
    reasons.extend(
        _restored_removed_entity_reasons(
            versions, author_doc, candidate_doc, baseline_doc, normalized_exempt, prefix,
        )
    )
    if allow_ancestor_exempt:
        return list(dict.fromkeys(reasons))
    return reasons


def _changed_fields(baseline: dict[str, Any], author: dict[str, Any]) -> list[str]:
    keys: list[str] = list(baseline.keys())
    for key in author.keys():
        if key not in baseline:
            keys.append(key)
    changed: list[str] = []
    for key in keys:
        if key not in baseline or key not in author:
            changed.append(key)
        elif not _deep_equal(baseline[key], author[key]):
            changed.append(key)
    return sorted(changed)


def _change_entry(
    kind: str,
    node_id: str,
    *,
    approach_id: str | None = None,
    path: str | None = None,
    fields: list[str] | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if kind.startswith("fallback"):
        key = f"scene:{node_id}:fallback"
    elif kind.startswith("unmatched"):
        key = f"scene:{node_id}:unmatched"
    elif kind == "node_field_changed":
        field = details["field"] if details and "field" in details else ""
        key = f"scene:{node_id}:field:{field}" if field else f"scene:{node_id}:field"
    else:
        key = f"scene:{node_id}:approach:{approach_id}"
    return {
        "kind": kind,
        "key": key,
        "path": path,
        "node_id": node_id,
        "approach_id": approach_id,
        "fields": sorted(fields or []),
        "details": details or {},
    }


def _normalized_approaches(node: Any) -> list[tuple[int, dict[str, Any]]]:
    approaches = node.get("approaches") if isinstance(node, dict) else None
    if not isinstance(approaches, list):
        return []
    result: list[tuple[int, dict[str, Any]]] = []
    for index, approach in enumerate(approaches):
        if isinstance(approach, dict) and isinstance(approach.get("id"), str):
            result.append((index, approach))
    return result


def compare_scene_content(
    node_id: str,
    baseline_node: dict[str, Any],
    author_node: dict[str, Any],
    *,
    node_path: str = "",
) -> list[dict[str, Any]]:
    """Сравнивает содержимое выбранной сцены B → A по идентификаторам.

    Способы сравниваются по паре (node_id, approach_id), а не по позиции массива:
    удаление, добавление, изменение, перенос и fallback различаются отдельно.
    ``unmatched`` сравнивается отдельно и не смешивается с fallback.
    Входные словари не мутируются.
    """
    prefix = f"{node_path}." if node_path else ""
    changes: list[dict[str, Any]] = []
    baseline_approaches = _normalized_approaches(baseline_node)
    author_approaches = _normalized_approaches(author_node)
    baseline_map = {ap["id"]: (index, ap) for index, ap in baseline_approaches}
    author_map = {ap["id"]: (index, ap) for index, ap in author_approaches}

    for index, approach in baseline_approaches:
        approach_id = approach["id"]
        if approach_id not in author_map:
            changes.append(
                _change_entry(
                    "approach_removed",
                    node_id,
                    approach_id=approach_id,
                    path=f"{prefix}approaches[{index}]",
                    details={"from_index": index},
                )
            )
    for index, approach in author_approaches:
        approach_id = approach["id"]
        if approach_id not in baseline_map:
            changes.append(
                _change_entry(
                    "approach_added",
                    node_id,
                    approach_id=approach_id,
                    path=f"{prefix}approaches[{index}]",
                    details={"to_index": index},
                )
            )
    for approach_id, (author_index, author_value) in author_map.items():
        if approach_id not in baseline_map:
            continue
        baseline_index, baseline_value = baseline_map[approach_id]
        fields = _changed_fields(baseline_value, author_value)
        if fields:
            changes.append(
                _change_entry(
                    "approach_changed",
                    node_id,
                    approach_id=approach_id,
                    path=f"{prefix}approaches[{author_index}]",
                    fields=fields,
                )
            )
        if baseline_index != author_index:
            changes.append(
                _change_entry(
                    "approach_moved",
                    node_id,
                    approach_id=approach_id,
                    path=f"{prefix}approaches[{author_index}]",
                    details={"from_index": baseline_index, "to_index": author_index},
                )
            )

    baseline_fallback = baseline_node.get("fallback") if isinstance(baseline_node, dict) else None
    author_fallback = author_node.get("fallback") if isinstance(author_node, dict) else None
    has_baseline_fallback = isinstance(baseline_fallback, dict)
    has_author_fallback = isinstance(author_fallback, dict)
    if has_baseline_fallback and not has_author_fallback:
        changes.append(
            _change_entry(
                "fallback_removed",
                node_id,
                path=f"{prefix}fallback",
            )
        )
    elif has_author_fallback and not has_baseline_fallback:
        changes.append(
            _change_entry(
                "fallback_added",
                node_id,
                path=f"{prefix}fallback",
            )
        )
    elif has_baseline_fallback and has_author_fallback:
        fields = _changed_fields(baseline_fallback, author_fallback)
        if fields:
            changes.append(
                _change_entry(
                    "fallback_changed",
                    node_id,
                    path=f"{prefix}fallback",
                    fields=fields,
                )
            )

    baseline_unmatched = baseline_node.get("unmatched") if isinstance(baseline_node, dict) else None
    author_unmatched = author_node.get("unmatched") if isinstance(author_node, dict) else None
    if isinstance(baseline_unmatched, dict) and isinstance(author_unmatched, dict):
        fields = _changed_fields(baseline_unmatched, author_unmatched)
        if fields:
            changes.append(
                _change_entry(
                    "unmatched_changed",
                    node_id,
                    path=f"{prefix}unmatched",
                    fields=fields,
                )
            )
    elif isinstance(baseline_unmatched, dict) != isinstance(author_unmatched, dict):
        changes.append(
            _change_entry(
                "unmatched_changed",
                node_id,
                path=f"{prefix}unmatched",
            )
        )

    ignored = {"id", "kind", "approaches", "fallback", "unmatched"}
    baseline_fields = {
        key: value for key, value in (baseline_node or {}).items() if key not in ignored
    }
    author_fields = {
        key: value for key, value in (author_node or {}).items() if key not in ignored
    }
    for field in _changed_fields(baseline_fields, author_fields):
        changes.append(
            _change_entry(
                "node_field_changed",
                node_id,
                path=f"{prefix}{field}",
                fields=[field],
                details={"field": field},
            )
        )

    changes.sort(key=lambda item: (item["key"], item["kind"], item["path"] or ""))
    return changes
