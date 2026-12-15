"""Pure server engine for unified Adventure Assistant proposals (no LLM calls, no DB writes)."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections import Counter
from collections.abc import Sequence
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError

from app.core.authoring.adventure_document import (
    ALLOWED_NODE_EDIT_FIELDS,
    build_v2_node_context,
    find_v2_node,
    validate_v2_schema,
)
from app.core.authoring.contracts import Contract
from app.core.authoring.graph_edit.analyze import (
    _node_matches,
    _replace_node,
    _safe_display_text,
    _safe_validate_adventure,
    _validation_identity,
)
from app.core.authoring.graph_edit.changes import author_change_violations
from app.core.authoring.graph_edit.dependencies import GraphIndex
from app.core.authoring.graph_edit.executor import execute_operations
from app.core.authoring.graph_edit.json_text import (
    MAX_JS_SAFE_INTEGER,
    MAX_JSON_DEPTH,
    contains_lone_surrogate,
    parse_node_text,
)
from app.core.authoring.graph_edit.operations import (
    AddEnding,
    AddTransition,
    AppendNpcLine,
    ExpectedTransition,
    GraphOperation,
    NewEndingTarget,
    Outcome,
    RebindTransition,
    RemoveTransition,
    SetApproachField,
    SetNodeField,
    SetNpcLine,
)
from app.core.authoring.graph_edit.preview import preview_delta

MAX_TEXT_SENT_TO_MODEL = 120_000
MAX_EDITOR_TEXT_CHARS = 400_000
MAX_FULL_CONTEXT_TEXT_CHARS = 60_000
MAX_NODE_CONTEXT_CHARS = 32_000
MAX_EXCERPTS_BUDGET_CHARS = 16_000
MAX_EXCERPT_ITEM_CHARS = 8_000
MAX_ISSUES_IN_CONTEXT = 50
MAX_OPERATIONS_PER_PLAN = 64
MAX_REPLY_MESSAGE_CHARS = 2500

_ENTITY_ID_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_SLUG_INVALID_RE = re.compile(r"[^a-z0-9_-]+")


class ModelSetNodeField(Contract):
    kind: Literal["set_node_field"]
    node_id: str = Field(min_length=1, max_length=128)
    field: Literal["title", "description", "objective", "author_notes"]
    value: str = Field(max_length=20_000)


class ModelSetNpcLine(Contract):
    kind: Literal["set_npc_line"]
    node_id: str = Field(min_length=1, max_length=128)
    npc_id: str = Field(min_length=1, max_length=128)
    line_index: int | None = Field(default=None, ge=0, le=50)
    text: str = Field(max_length=20_000)


class ModelAppendNpcLine(Contract):
    kind: Literal["append_npc_line"]
    node_id: str = Field(min_length=1, max_length=128)
    npc_id: str = Field(min_length=1, max_length=128)
    text: str = Field(max_length=20_000)


class ModelSetApproachField(Contract):
    kind: Literal["set_approach_field"]
    node_id: str = Field(min_length=1, max_length=128)
    approach_id: str = Field(min_length=1, max_length=128)
    field: Literal["title", "description"]
    value: str = Field(max_length=20_000)


class ModelRemoveTransition(Contract):
    kind: Literal["remove_transition"]
    transition_id: str = Field(min_length=1, max_length=128)


class ModelRedirectTransition(Contract):
    kind: Literal["redirect_transition"]
    transition_id: str = Field(min_length=1, max_length=128)
    to_node_id: str = Field(min_length=1, max_length=128)


class ModelAddTransition(Contract):
    kind: Literal["add_transition"]
    from_node_id: str = Field(min_length=1, max_length=128)
    approach_id: str = Field(min_length=1, max_length=128)
    outcome: Outcome
    to_node_id: str = Field(min_length=1, max_length=128)
    transition_id: str | None = Field(default=None, max_length=128)


class ModelAddEnding(Contract):
    kind: Literal["add_ending"]
    node_id: str = Field(min_length=1, max_length=128)
    title: str = Field(max_length=20_000)
    description: str = Field(max_length=20_000)
    turn: int | None = None
    branch_id: str | None = Field(default=None, max_length=128)


ModelAdventureOperation = Annotated[
    ModelSetNodeField
    | ModelSetNpcLine
    | ModelAppendNpcLine
    | ModelSetApproachField
    | ModelRemoveTransition
    | ModelRedirectTransition
    | ModelAddTransition
    | ModelAddEnding,
    Field(discriminator="kind"),
]


class ModelAdventurePlan(Contract):
    message: str = Field(min_length=1, max_length=4000)
    question: str | None = Field(default=None, max_length=2000)
    operations: list[ModelAdventureOperation] = Field(default_factory=list, max_length=MAX_OPERATIONS_PER_PLAN)


def _allowed_node_text_fields(kind: str) -> set[str]:
    return set(ALLOWED_NODE_EDIT_FIELDS.get(kind, ())) - {"npc_line"}


def build_proposal_tool_schema(nodes: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Advertise node-specific text fields without restricting edits to the focused node."""
    schema = ModelAdventurePlan.model_json_schema()
    operation_schema = schema["$defs"][ModelSetNodeField.__name__]
    common_fields = set.intersection(*(_allowed_node_text_fields(kind) for kind in ALLOWED_NODE_EDIT_FIELDS))
    variants: list[dict[str, Any]] = [{"properties": {"field": {"enum": sorted(common_fields)}}}]
    counts = Counter(node["id"] for node in nodes)
    ids_by_extra_fields: dict[tuple[str, ...], list[str]] = {}
    for node in nodes:
        extra_fields = tuple(sorted(_allowed_node_text_fields(node["kind"]) - common_fields))
        if extra_fields and counts[node["id"]] == 1:
            ids_by_extra_fields.setdefault(extra_fields, []).append(node["id"])
    for fields, ids in ids_by_extra_fields.items():
        variants.append({"properties": {"field": {"enum": list(fields)}, "node_id": {"enum": ids}}})
    operation_schema["anyOf"] = variants
    return schema


def safe_message(text: str, *, limit: int = MAX_REPLY_MESSAGE_CHARS) -> str:
    cleaned = _safe_display_text(text).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)] + "…"


def safe_validate_v2_schema(document: Any) -> list[dict[str, str]]:
    """Validate a document against the v2 JSON schema without crashing on malformed input."""
    try:
        return validate_v2_schema(document)
    except (KeyError, TypeError, ValueError, IndexError, RecursionError, AttributeError):
        return [{"path": "(корень)", "message": "Не удалось проверить схему v2 документа."}]


def _strip_trailing_commas(text: str) -> str:
    out: list[str] = []
    in_string = False
    escape = False
    prev_significant = ""
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if in_string:
            out.append(char)
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
                prev_significant = '"'
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if char == ",":
            lookahead = index + 1
            while lookahead < length and text[lookahead] in " \t\r\n":
                lookahead += 1
            if lookahead < length and text[lookahead] in "}]" and prev_significant not in "[{":
                index += 1
                continue
        out.append(char)
        if char not in " \t\r\n":
            prev_significant = char
        index += 1
    return "".join(out)


def parse_editor_json_object(text: str) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """Parse author editor JSON strictly, normalizing only trailing commas."""
    if not isinstance(text, str) or not text.strip():
        return None, [{"code": "invalid_json", "path": "(корень)", "message": "Текст редактора пуст."}]
    if len(text) > MAX_EDITOR_TEXT_CHARS:
        return None, [{
            "code": "text_too_large",
            "path": "(корень)",
            "message": f"Текст редактора длиннее {MAX_EDITOR_TEXT_CHARS} символов.",
        }]
    parsed, issues = parse_node_text(text)
    if parsed is None and issues and issues[0].get("code") == "text_syntax":
        stripped = _strip_trailing_commas(text)
        if stripped != text:
            parsed, issues = parse_node_text(stripped)
    if parsed is None or issues:
        formatted = [
            {
                "code": str(issue.get("code") or "invalid_json"),
                "path": str(issue.get("path") or "(корень)"),
                "message": _safe_display_text(issue.get("message") or "Некорректный JSON."),
            }
            for issue in issues
        ]
        return None, formatted or [{"code": "invalid_json", "path": "(корень)", "message": "Некорректный JSON."}]
    return parsed, []


def compute_snapshot_token(
    *,
    source_kind: str,
    source_ref: str,
    base_revision: int,
    node_id: str,
    effective_document: dict[str, Any],
    workspace_scope: str | None = None,
    editor_text: str | None = None,
) -> str:
    """Compute a deterministic sha256 token of the canonical effective context."""
    payload = {
        "source_kind": source_kind,
        "source_ref": source_ref,
        "base_revision": base_revision,
        "node_id": node_id,
        "workspace_scope": workspace_scope,
        "editor_text": editor_text,
        "effective_document": effective_document,
    }
    try:
        encoded = json.dumps(
            payload,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8", errors="surrogatepass")
    except (TypeError, ValueError, RecursionError):
        encoded = repr(payload).encode("utf-8", errors="replace")
    return hashlib.sha256(encoded).hexdigest()


def resolve_effective_document(
    source_document: dict[str, Any],
    *,
    node_id: str,
    workspace_scope: Literal["node", "document"] | None,
    editor_text: str | None,
) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """Build the effective draft from source.document and optional workspace.editor_text."""
    if workspace_scope is None or editor_text is None:
        matches = _node_matches(source_document, node_id)
        if not matches:
            return None, [{"code": "unknown_node", "path": "(корень)", "message": f"Узел «{node_id}» не найден."}]
        if len(matches) > 1:
            return None, [{
                "code": "ambiguous_node",
                "path": "(корень)",
                "message": f"В документе найдено несколько узлов с id «{node_id}».",
            }]
        return copy.deepcopy(source_document), []

    parsed, parse_issues = parse_editor_json_object(editor_text)
    if parsed is None or parse_issues:
        return None, parse_issues

    if workspace_scope == "node":
        matches = _node_matches(source_document, node_id)
        if not matches:
            return None, [{"code": "unknown_node", "path": "(корень)", "message": f"Узел «{node_id}» не найден."}]
        if len(matches) > 1:
            return None, [{
                "code": "ambiguous_node",
                "path": "(корень)",
                "message": f"В документе найдено несколько узлов с id «{node_id}».",
            }]
        match = matches[0]
        expected_kind = match["node"].get("kind")
        id_issues: list[dict[str, str]] = []
        if parsed.get("id") != node_id:
            id_issues.append({
                "code": "immutable_node_id",
                "path": "id",
                "message": f"Идентификатор узла (id) менять нельзя: ожидается «{node_id}».",
            })
        if parsed.get("kind") != expected_kind:
            id_issues.append({
                "code": "immutable_node_kind",
                "path": "kind",
                "message": f"Тип узла (kind) менять нельзя: ожидается «{expected_kind}».",
            })
        if id_issues:
            return None, id_issues
        return _replace_node(source_document, match["turn_index"], match["node_index"], parsed), []

    # workspace_scope == "document"
    struct_issues: list[dict[str, str]] = []
    if parsed.get("schema_version") != 2:
        struct_issues.append({
            "code": "invalid_schema_version",
            "path": "schema_version",
            "message": "Поддерживается только формат JSON v2 (schema_version: 2).",
        })
    world = parsed.get("world")
    adventure = parsed.get("adventure")
    if not isinstance(world, dict) or not isinstance(adventure, dict):
        struct_issues.append({
            "code": "invalid_document_structure",
            "path": "(корень)",
            "message": "Документ должен содержать объекты world и adventure.",
        })
    else:
        if not isinstance(adventure.get("turns"), list):
            struct_issues.append({
                "code": "invalid_document_structure",
                "path": "adventure.turns",
                "message": "Поле adventure.turns должно быть списком.",
            })
        if not isinstance(adventure.get("transitions"), list):
            struct_issues.append({
                "code": "invalid_document_structure",
                "path": "adventure.transitions",
                "message": "Поле adventure.transitions должно быть списком.",
            })
    if struct_issues:
        return None, struct_issues

    matches = _node_matches(parsed, node_id)
    if not matches:
        return None, [{
            "code": "unknown_node",
            "path": "(корень)",
            "message": f"Выбранный узел «{node_id}» отсутствует в тексте редактора.",
        }]
    if len(matches) > 1:
        return None, [{
            "code": "ambiguous_node",
            "path": "(корень)",
            "message": f"В тексте редактора найдено несколько узлов с id «{node_id}».",
        }]
    return parsed, []


def _reference_ids(items: Any) -> list[Any]:
    if not isinstance(items, list):
        return []
    return [item.get("id") for item in items if isinstance(item, dict) and item.get("id") is not None]


def build_reference_index(document: dict[str, Any]) -> dict[str, Any]:
    """Build a compact ID-oriented reference index of the full effective adventure document."""
    world = document.get("world") if isinstance(document.get("world"), dict) else {}
    adventure = document.get("adventure") if isinstance(document.get("adventure"), dict) else {}

    turns_summary: list[dict[str, Any]] = []
    nodes_summary: list[dict[str, Any]] = []
    endings_summary: list[dict[str, Any]] = []

    for turn_index, turn in enumerate(adventure.get("turns") or []):
        if not isinstance(turn, dict):
            continue
        turn_num = turn.get("number")
        turn_node_ids: list[str] = []
        for node_index, node in enumerate(turn.get("nodes") or []):
            if not isinstance(node, dict):
                continue
            nid = node.get("id")
            if isinstance(nid, str):
                turn_node_ids.append(nid)
            approaches_info: list[dict[str, Any]] = []
            for ap in node.get("approaches") or []:
                if not isinstance(ap, dict):
                    continue
                has_check = isinstance(ap.get("check"), dict)
                approaches_info.append({
                    "id": ap.get("id"),
                    "title": ap.get("title"),
                    "has_check": has_check,
                    "allowed_outcomes": ["success", "failure"] if has_check else ["success"],
                })
            node_entry = {
                "id": nid,
                "turn": turn_num,
                "kind": node.get("kind"),
                "title": node.get("title"),
                "branch_id": node.get("branch_id"),
                "path": f"adventure.turns[{turn_index}].nodes[{node_index}]",
                "npc_ids": list(node.get("npc_ids") or []),
                "approaches": approaches_info,
                "has_fallback": isinstance(node.get("fallback"), dict),
                "has_unmatched": isinstance(node.get("unmatched"), dict),
            }
            nodes_summary.append(node_entry)
            if node.get("kind") == "ending":
                endings_summary.append({
                    "id": nid,
                    "turn": turn_num,
                    "title": node.get("title"),
                    "branch_id": node.get("branch_id"),
                })
        turns_summary.append({"number": turn_num, "node_ids": turn_node_ids})

    transitions_summary: list[dict[str, Any]] = []
    for index, tr in enumerate(adventure.get("transitions") or []):
        if not isinstance(tr, dict):
            continue
        trigger = tr.get("trigger")
        transitions_summary.append({
            "id": tr.get("id"),
            "path": f"adventure.transitions[{index}]",
            "from_node_id": tr.get("from_node_id"),
            "to_node_id": tr.get("to_node_id"),
            "trigger": (
                {k: trigger[k] for k in ("kind", "approach_id", "outcome") if k in trigger}
                if isinstance(trigger, dict)
                else None
            ),
        })

    clues_summary: list[dict[str, Any]] = []
    for clue in adventure.get("clues") or []:
        if isinstance(clue, dict):
            clues_summary.append({
                "id": clue.get("id"),
                "title": clue.get("title"),
                "fact_id": clue.get("fact_id"),
                "sources": copy.deepcopy(clue.get("sources") or []),
            })

    tasks_summary: list[dict[str, Any]] = []
    for task in adventure.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        routes = [
            {"id": route.get("id"), "steps": copy.deepcopy(route.get("steps") or [])}
            for route in (task.get("routes") or [])
            if isinstance(route, dict)
        ]
        tasks_summary.append({"id": task.get("id"), "title": task.get("title"), "routes": routes})

    npcs_summary = [
        {"id": npc.get("id"), "title": npc.get("title")}
        for npc in (world.get("npcs") or [])
        if isinstance(npc, dict) and npc.get("id") is not None
    ]
    branches_summary = [
        {"id": branch.get("id"), "title": branch.get("title")}
        for branch in (adventure.get("branches") or [])
        if isinstance(branch, dict) and branch.get("id") is not None
    ]

    return {
        "turns": turns_summary,
        "nodes": nodes_summary,
        "endings": endings_summary,
        "transitions": transitions_summary,
        "branches": branches_summary,
        "clues": clues_summary,
        "tasks": tasks_summary,
        "locations": _reference_ids(world.get("locations")),
        "npcs": npcs_summary,
        "objects": _reference_ids(world.get("objects")),
        "items": _reference_ids(world.get("items")),
        "passages": _reference_ids(world.get("passages")),
        "facts": _reference_ids(adventure.get("facts")),
        "quests": _reference_ids(adventure.get("quests")),
    }


def _split_path(path: str) -> list[str | int]:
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
            if not inner or any(c not in "0123456789" for c in inner):
                raise ValueError("индекс списка должен быть неотрицательным целым")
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
    return tokens


def _bounded_focus_context(effective_document: dict[str, Any], node_id: str) -> dict[str, Any] | None:
    ctx = build_v2_node_context(effective_document, node_id)
    if ctx is None:
        return None
    serialized = json.dumps(ctx, ensure_ascii=False)
    if len(serialized) <= MAX_NODE_CONTEXT_CHARS:
        return ctx
    node = ctx["node"]
    if isinstance(node.get("description"), str) and len(node["description"]) > 4000:
        node["description"] = node["description"][:3999] + "…"
        node["description_truncated_in_context"] = True
    serialized = json.dumps(ctx, ensure_ascii=False)
    if len(serialized) <= MAX_NODE_CONTEXT_CHARS:
        return ctx
    for key in ("interaction_context", "author_notes", "objective"):
        if isinstance(node.get(key), str) and len(node[key]) > 4000:
            node[key] = node[key][:3999] + "…"
    return ctx


def build_document_excerpts(
    effective_document: dict[str, Any],
    node_id: str,
    issues: list[dict[str, str]],
) -> list[dict[str, Any]]:
    """Collect complete bounded excerpts for the focus node, its links, and problem paths."""
    budget = MAX_EXCERPTS_BUDGET_CHARS
    result: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(path: str, value: Any) -> None:
        nonlocal budget
        if path in seen:
            return
        entry = {"path": path, "value": value}
        size = len(json.dumps(entry, ensure_ascii=False))
        if size <= min(budget, MAX_EXCERPT_ITEM_CHARS):
            result.append(entry)
            seen.add(path)
            budget -= size

    def add_node_fields(node: dict[str, Any], prefix: str) -> None:
        fields = ("author_notes", "interaction_context", "approaches", "npc_lines", "objective", "title", "description")
        for key in fields:
            if key in node:
                add(f"{prefix}.{key}", node[key])

    matches = _node_matches(effective_document, node_id)
    if len(matches) == 1:
        match = matches[0]
        node = match["node"]
        node_path = match["path"]
        if len(json.dumps(node, ensure_ascii=False)) <= MAX_EXCERPT_ITEM_CHARS:
            add(node_path, node)
        else:
            add_node_fields(node, node_path)

    for index, tr in enumerate(effective_document.get("adventure", {}).get("transitions") or []):
        if isinstance(tr, dict) and (tr.get("from_node_id") == node_id or tr.get("to_node_id") == node_id):
            add(f"adventure.transitions[{index}]", tr)

    for issue in issues[:30]:
        path = issue.get("path") or ""
        try:
            tokens = _split_path(path)
        except ValueError:
            continue
        current: Any = effective_document
        segments = ""
        containers: list[tuple[str, Any]] = []
        for token in tokens:
            if isinstance(token, str) and isinstance(current, dict) and token in current:
                current = current[token]
                segments = f"{segments}.{token}" if segments else token
            elif isinstance(token, int) and isinstance(current, list) and token < len(current):
                current = current[token]
                segments += f"[{token}]"
                if isinstance(current, dict):
                    containers.append((segments, current))
            else:
                break
        if containers:
            add(*containers[-1])
        if segments == path:
            add(path, current)

    return result


def build_proposal_model_context(
    effective_document: dict[str, Any],
    *,
    node_id: str,
    message: str,
    history: Sequence[dict[str, Any]],
    workspace_scope: Literal["node", "document"] | None = None,
    editor_text: str | None = None,
) -> dict[str, Any]:
    """Assemble the bounded model context payload from the full effective document."""
    effective_text = json.dumps(effective_document, ensure_ascii=False)
    effective_issues = _safe_validate_adventure(effective_document)[:MAX_ISSUES_IN_CONTEXT]
    source_text_len = max(len(effective_text), len(editor_text) if editor_text is not None else 0)
    full_text_omitted = source_text_len > MAX_FULL_CONTEXT_TEXT_CHARS
    truncated = full_text_omitted

    focus_context = _bounded_focus_context(effective_document, node_id)
    reference_index = build_reference_index(effective_document)
    excerpts = build_document_excerpts(effective_document, node_id, effective_issues)

    included_editor_text: str | None = None
    if not full_text_omitted:
        included_editor_text = editor_text if editor_text is not None else effective_text

    return {
        "focus_node_id": node_id,
        "workspace_scope": workspace_scope,
        "editor_json_text": included_editor_text,
        "editor_json_text_truncated": truncated,
        "focus_node_context": focus_context,
        "reference_index": reference_index,
        "document_excerpts": excerpts,
        "validation_issues": effective_issues,
        "history": copy.deepcopy(list(history[-20:])),
        "author_message": message,
    }


def _is_valid_entity_id(value: Any) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 128 and bool(_ENTITY_ID_RE.match(value))


def _generate_transition_id(
    from_node_id: str,
    approach_id: str,
    outcome: str,
    taken_ids: set[str],
) -> str:
    def _slug(raw: str) -> str:
        cleaned = _SLUG_INVALID_RE.sub("_", raw.lower()).strip("_-")
        return cleaned or "x"

    base = f"tr_{_slug(from_node_id)}_{_slug(approach_id)}_{_slug(outcome)}"
    if len(base) > 110:
        base = base[:110].rstrip("_-")
    if not _ENTITY_ID_RE.match(base):
        base = "tr_edge"
    candidate = base
    suffix = 2
    while candidate in taken_ids:
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def _exceeds_max_depth(value: Any, max_depth: int = MAX_JSON_DEPTH) -> bool:
    if not isinstance(value, (dict, list)):
        return False
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        current, depth = stack.pop()
        if depth > max_depth:
            return True
        children = current.values() if isinstance(current, dict) else current
        for child in children:
            if isinstance(child, (dict, list)):
                stack.append((child, depth + 1))
    return False


def _unsafe_number_reason(value: Any) -> str | None:
    import math

    stack: list[Any] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, bool):
            continue
        if isinstance(current, int):
            if abs(current) > MAX_JS_SAFE_INTEGER:
                return f"Документ содержит число вне безопасного диапазона JavaScript: {current}"
        elif isinstance(current, float):
            if not math.isfinite(current):
                return f"Документ содержит неконечное число: {current}"
            if current.is_integer() and abs(current) > MAX_JS_SAFE_INTEGER:
                return f"Документ содержит число вне безопасного диапазона JavaScript: {current}"
        elif isinstance(current, dict):
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return None


def _without_transitions(document: dict[str, Any]) -> dict[str, Any]:
    adventure = document.get("adventure")
    if not isinstance(adventure, dict):
        return document
    return {**document, "adventure": {k: v for k, v in adventure.items() if k != "transitions"}}


def _transition_map(document: dict[str, Any]) -> dict[str, dict[str, Any]] | None:
    if not isinstance(document, dict):
        return None
    adventure = document.get("adventure")
    if not isinstance(adventure, dict):
        return None
    transitions = adventure.get("transitions")
    if not isinstance(transitions, list):
        return None
    mapping: dict[str, dict[str, Any]] = {}
    for tr in transitions:
        if not isinstance(tr, dict):
            return None
        tid = tr.get("id")
        if not isinstance(tid, str) or tid in mapping:
            return None
        mapping[tid] = tr
    return mapping


def _check_author_protection(
    baseline_document: dict[str, Any],
    effective_document: dict[str, Any],
    candidate_document: dict[str, Any],
    operations: Sequence[GraphOperation],
    *,
    through_docs: tuple[dict[str, Any], ...] = (),
) -> list[str]:
    """Ensure unsaved author edits in effective_document are preserved unless explicitly targeted."""
    index_eff = GraphIndex(effective_document)
    eff_adventure = effective_document.get("adventure") if isinstance(effective_document, dict) else None
    turns = (
        eff_adventure.get("turns")
        if isinstance(eff_adventure, dict) and isinstance(eff_adventure.get("turns"), list)
        else []
    )
    turn_index_by_number = {
        turn["number"]: idx
        for idx, turn in enumerate(turns)
        if isinstance(turn, dict) and isinstance(turn.get("number"), int)
    }

    exempt_paths: list[tuple[str | int, ...]] = []
    appended_npc_line_counts: dict[str, int] = {}
    appended_ending_counts: dict[int, int] = {}
    removed_transition_ids: set[str] = set()

    for op in operations:
        if isinstance(op, RemoveTransition):
            removed_transition_ids.add(op.transition_id)
        elif isinstance(op, AddEnding):
            ti = turn_index_by_number.get(op.turn)
            if ti is not None:
                raw_nodes = turns[ti].get("nodes")
                base_len = len(raw_nodes) if isinstance(raw_nodes, list) else 0
                offset = appended_ending_counts.get(op.turn, 0)
                appended_ending_counts[op.turn] = offset + 1
                new_ni = base_len + offset
                prefix = ("adventure", "turns", ti, "nodes", new_ni)
                exempt_paths.append(prefix)
                for key in ("id", "kind", "title", "description", "branch_id"):
                    exempt_paths.append((*prefix, key))
        elif isinstance(op, SetNodeField):
            records = index_eff.nodes_by_id.get(op.node_id) or []
            if len(records) == 1:
                rec = records[0]
                exempt_paths.append(
                    ("adventure", "turns", rec["turn_index"], "nodes", rec["node_index"], op.field)
                )
        elif isinstance(op, (SetNpcLine, AppendNpcLine)):
            records = index_eff.nodes_by_id.get(op.node_id) or []
            if len(records) == 1:
                rec = records[0]
                base_prefix = ("adventure", "turns", rec["turn_index"], "nodes", rec["node_index"])
                if isinstance(op, SetNpcLine) and op.line_index is not None:
                    exempt_paths.append((*base_prefix, "npc_lines", op.line_index, "text"))
                else:
                    raw_lines = rec["node"].get("npc_lines")
                    existing_lines = raw_lines if isinstance(raw_lines, list) else []
                    offset = appended_npc_line_counts.get(op.node_id, 0)
                    appended_npc_line_counts[op.node_id] = offset + 1
                    new_idx = len(existing_lines) + offset
                    exempt_paths.append((*base_prefix, "npc_lines", new_idx))
                    exempt_paths.append((*base_prefix, "npc_lines", new_idx, "npc_id"))
                    exempt_paths.append((*base_prefix, "npc_lines", new_idx, "text"))
        elif isinstance(op, SetApproachField):
            records = index_eff.nodes_by_id.get(op.node_id) or []
            if len(records) == 1:
                rec = records[0]
                raw_approaches = rec["node"].get("approaches")
                approaches = raw_approaches if isinstance(raw_approaches, list) else []
                ap_idx = next(
                    (i for i, ap in enumerate(approaches) if isinstance(ap, dict) and ap.get("id") == op.approach_id),
                    None,
                )
                if ap_idx is not None:
                    exempt_paths.append((
                        "adventure", "turns", rec["turn_index"], "nodes", rec["node_index"],
                        "approaches", ap_idx, op.field,
                    ))

    base_tr = _transition_map(baseline_document)
    eff_tr = _transition_map(effective_document)
    cand_tr = _transition_map(candidate_document)
    through_tr_maps = [_transition_map(doc) for doc in through_docs]

    if (
        base_tr is not None
        and eff_tr is not None
        and cand_tr is not None
        and all(m is not None for m in through_tr_maps)
    ):
        reasons = author_change_violations(
            _without_transitions(baseline_document),
            _without_transitions(effective_document),
            _without_transitions(candidate_document),
            exempt_paths=tuple(exempt_paths),
            through_docs=tuple(_without_transitions(doc) for doc in through_docs),
            allow_ancestor_exempt=True,
        )
        prev_tr_maps = [base_tr, *[m for m in through_tr_maps if m is not None]]
        all_prev_ids = set().union(*(m.keys() for m in prev_tr_maps))
        for tid in sorted(all_prev_ids):
            if tid not in eff_tr and tid in cand_tr:
                reasons.append(
                    f"переход «{tid}»: модель восстанавливает удалённый автором переход"
                )
        for tid, eff_edge in eff_tr.items():
            if tid in removed_transition_ids:
                continue
            author_touched = any(tid not in prev or prev[tid] != eff_edge for prev in prev_tr_maps)
            if not author_touched:
                continue
            cand_edge = cand_tr.get(tid)
            if cand_edge is None:
                reasons.append(f"переход «{tid}»: модель удаляет изменённый или добавленный автором переход")
            elif cand_edge != eff_edge:
                reasons.append(f"переход «{tid}»: модель изменяет переход, отредактированный автором")
        return reasons

    return author_change_violations(
        baseline_document,
        effective_document,
        candidate_document,
        exempt_paths=tuple(exempt_paths),
        through_docs=through_docs,
        allow_ancestor_exempt=True,
    )


def _operation_order_key(op: GraphOperation) -> tuple[int, int]:
    if isinstance(op, AddEnding):
        return (0, 0)
    if isinstance(op, RemoveTransition):
        return (1, 0)
    if isinstance(op, RebindTransition):
        return (1, 1)
    if isinstance(op, AddTransition):
        return (2, 0)
    if isinstance(op, SetNodeField):
        return (3, 0)
    if isinstance(op, SetNpcLine):
        return (4, 0)
    if isinstance(op, AppendNpcLine):
        return (4, 1)
    if isinstance(op, SetApproachField):
        return (5, 0)
    return (9, 0)


def _resolve_node_id_from_path(document: dict[str, Any], path: str | None) -> str | None:
    """Resolve a node_id structurally from a JSON/transition path without reading messages."""
    if not isinstance(path, str) or not path or path == "(корень)":
        return None
    adventure = document.get("adventure") if isinstance(document, dict) else None
    if not isinstance(adventure, dict):
        return None
    if path.startswith("adventure.transitions[id="):
        prefix_len = len("adventure.transitions[id=")
        end = path.find("]", prefix_len)
        if end > prefix_len:
            tid = path[prefix_len:end]
            transitions = adventure.get("transitions") or []
            matches = [
                tr.get("from_node_id")
                for tr in transitions
                if isinstance(tr, dict) and tr.get("id") == tid and isinstance(tr.get("from_node_id"), str)
            ]
            if len(matches) == 1:
                return matches[0]
        return None
    try:
        tokens = _split_path(path)
    except ValueError:
        return None
    if (
        len(tokens) >= 5
        and tokens[0] == "adventure"
        and tokens[1] == "turns"
        and isinstance(tokens[2], int)
        and tokens[3] == "nodes"
        and isinstance(tokens[4], int)
    ):
        turns = adventure.get("turns")
        if isinstance(turns, list) and 0 <= tokens[2] < len(turns):
            turn = turns[tokens[2]]
            nodes = turn.get("nodes") if isinstance(turn, dict) else None
            if isinstance(nodes, list) and 0 <= tokens[4] < len(nodes):
                node = nodes[tokens[4]]
                if isinstance(node, dict) and isinstance(node.get("id"), str):
                    return node["id"]
    if (
        len(tokens) >= 3
        and tokens[0] == "adventure"
        and tokens[1] == "transitions"
        and isinstance(tokens[2], int)
    ):
        transitions = adventure.get("transitions")
        if isinstance(transitions, list) and 0 <= tokens[2] < len(transitions):
            tr = transitions[tokens[2]]
            if isinstance(tr, dict) and isinstance(tr.get("from_node_id"), str):
                return tr["from_node_id"]
    return None


def _is_node_only_preview(preview: list[dict[str, Any]], focus_node_path: str) -> bool:
    if not preview:
        return False
    for delta in preview:
        if delta.get("entity_id") is not None:
            return False
        path = delta.get("path") or ""
        if not (
            path == focus_node_path
            or path.startswith(f"{focus_node_path}.")
            or path.startswith(f"{focus_node_path}[")
        ):
            return False
    return True


def evaluate_adventure_plan(
    baseline_document: dict[str, Any],
    effective_document: dict[str, Any],
    *,
    focus_node_id: str,
    plan: ModelAdventurePlan,
    through_docs: tuple[dict[str, Any], ...] = (),
) -> dict[str, Any]:
    """Validate, ground, execute, guard, and diff a model's ModelAdventurePlan."""
    message = _safe_display_text(plan.message).strip()
    if not message or contains_lone_surrogate(message):
        return {
            "outcome": "retryable_error",
            "errors": [{"code": "empty_message", "message": "Пояснение модели не должно быть пустым."}],
        }

    raw_question = plan.question.strip() if isinstance(plan.question, str) else None
    question = raw_question if raw_question else None
    if question is not None and contains_lone_surrogate(question):
        return {
            "outcome": "retryable_error",
            "errors": [{"code": "invalid_unicode", "message": "Вопрос содержит некорректные символы Unicode."}],
        }

    if question is not None and plan.operations:
        return {
            "outcome": "retryable_error",
            "errors": [{
                "code": "question_with_operations",
                "message": "Уточняющий вопрос (question) и непустой список operations взаимоисключающие.",
            }],
        }

    if question is not None:
        reply_msg = message if question in message else f"{message}\n\n{question}"
        return {
            "outcome": "needs_clarification",
            "message": safe_message(reply_msg),
            "operations": [],
            "preview": [],
            "candidate_document": None,
            "remaining_issues": [],
            "issues": [],
        }

    if not plan.operations:
        return {
            "outcome": "answered",
            "message": safe_message(message),
            "operations": [],
            "preview": [],
            "candidate_document": None,
            "remaining_issues": [],
            "issues": [],
        }

    try:
        index = GraphIndex(effective_document)
        adventure = effective_document.get("adventure") if isinstance(effective_document.get("adventure"), dict) else {}
        world = effective_document.get("world") if isinstance(effective_document.get("world"), dict) else {}
        turns = adventure.get("turns") if isinstance(adventure.get("turns"), list) else []
        turns_by_number = {
            turn["number"]: turn
            for turn in turns
            if isinstance(turn, dict) and isinstance(turn.get("number"), int)
        }
        branch_ids = {
            b["id"]
            for b in (adventure.get("branches") or [])
            if isinstance(b, dict) and isinstance(b.get("id"), str)
        }
        world_npc_ids = {
            npc["id"]
            for npc in (world.get("npcs") or [])
            if isinstance(npc, dict) and isinstance(npc.get("id"), str)
        }
        baseline_adventure = baseline_document.get("adventure") if isinstance(baseline_document, dict) else None
        baseline_transitions = (
            baseline_adventure.get("transitions")
            if isinstance(baseline_adventure, dict) and isinstance(baseline_adventure.get("transitions"), list)
            else []
        )
        author_removed_transition_ids = {
            tr["id"]
            for tr in baseline_transitions
            if isinstance(tr, dict) and isinstance(tr.get("id"), str) and tr["id"] not in index.transitions_by_id
        }
    except (KeyError, TypeError, ValueError, IndexError, RecursionError, AttributeError) as exc:
        return {
            "outcome": "retryable_error",
            "errors": [{
                "code": "invalid_plan_context",
                "message": _safe_display_text(f"Ошибка структуры документа: {exc}"),
            }],
        }

    errors: list[dict[str, str]] = []
    compiled_endings: list[AddEnding] = []
    compiled_removals: list[RemoveTransition] = []
    compiled_redirects: list[RebindTransition] = []
    compiled_additions: list[AddTransition] = []
    compiled_content: list[GraphOperation] = []

    planned_new_endings: dict[str, int] = {}
    removed_transition_ids: set[str] = set()
    redirected_transition_ids: set[str] = set()
    used_new_transition_ids: set[str] = set()

    # Pass 1: add_ending
    for op in plan.operations:
        if not isinstance(op, ModelAddEnding):
            continue
        if not _is_valid_entity_id(op.node_id) or contains_lone_surrogate(op.node_id):
            errors.append({
                "code": "invalid_entity_id",
                "message": f"Недопустимый идентификатор финала «{op.node_id}».",
            })
            continue
        if op.node_id in index.nodes_by_id or op.node_id in planned_new_endings:
            errors.append({
                "code": "duplicate_node_id",
                "message": f"Идентификатор узла «{op.node_id}» уже занят.",
            })
            continue
        title = op.title.strip()
        description = op.description.strip()
        if not title or not description or contains_lone_surrogate(title) or contains_lone_surrogate(description):
            errors.append({
                "code": "empty_value",
                "message": f"Название и описание финала «{op.node_id}» не должны быть пустыми.",
            })
            continue
        if op.turn is None:
            valid_turns = [num for num in turns_by_number if num > 0]
            if not valid_turns:
                errors.append({
                    "code": "invalid_turn",
                    "message": "В документе нет подходящего хода (> 0) для добавления финала.",
                })
                continue
            target_turn = max(valid_turns)
        else:
            if op.turn <= 0 or op.turn not in turns_by_number:
                errors.append({
                    "code": "invalid_turn",
                    "message": f"Ход {op.turn} не существует или не подходит для финала.",
                })
                continue
            target_turn = op.turn
        branch_id = op.branch_id
        if branch_id is not None:
            if not _is_valid_entity_id(branch_id) or branch_id not in branch_ids:
                errors.append({
                    "code": "unknown_branch",
                    "message": f"Ветка «{branch_id}» не найдена в документе.",
                })
                continue
        try:
            ending_op = AddEnding(
                turn=target_turn,
                target=NewEndingTarget(
                    kind="new_ending",
                    node_id=op.node_id,
                    title=title,
                    description=description,
                    branch_id=branch_id,
                ),
            )
        except ValidationError as exc:
            errors.append({"code": "invalid_ending", "message": str(exc).splitlines()[0]})
            continue
        planned_new_endings[op.node_id] = target_turn
        compiled_endings.append(ending_op)

    # Pass 2: remove_transition
    for op in plan.operations:
        if not isinstance(op, ModelRemoveTransition):
            continue
        records = index.transitions_by_id.get(op.transition_id) or []
        if len(records) != 1:
            errors.append({
                "code": "unknown_transition",
                "message": f"Переход «{op.transition_id}» не найден однозначно в документе.",
            })
            continue
        old = records[0]["transition"]
        from_node_id = old.get("from_node_id")
        err_node = {"node_id": from_node_id} if isinstance(from_node_id, str) and from_node_id else {}
        if op.transition_id in removed_transition_ids:
            errors.append({
                "code": "duplicate_operation",
                **err_node,
                "message": f"Переход «{op.transition_id}» удаляется дважды в одном плане.",
            })
            continue
        try:
            expected = ExpectedTransition.model_validate({k: v for k, v in old.items() if k != "id"})
            removal_op = RemoveTransition(transition_id=op.transition_id, expected=expected)
        except ValidationError as exc:
            errors.append({"code": "invalid_transition", **err_node, "message": str(exc).splitlines()[0]})
            continue
        removed_transition_ids.add(op.transition_id)
        compiled_removals.append(removal_op)

    # Pass 2.5: redirect_transition
    for op in plan.operations:
        if not isinstance(op, ModelRedirectTransition):
            continue
        records = index.transitions_by_id.get(op.transition_id) or []
        if len(records) != 1:
            errors.append({
                "code": "unknown_transition",
                "message": f"Переход «{op.transition_id}» не найден однозначно в документе.",
            })
            continue
        old = records[0]["transition"]
        from_node_id = old.get("from_node_id")
        err_node = {"node_id": from_node_id} if isinstance(from_node_id, str) and from_node_id else {}
        if op.transition_id in removed_transition_ids:
            errors.append({
                "code": "duplicate_operation",
                **err_node,
                "message": f"Переход «{op.transition_id}» нельзя одновременно удалить и перенаправить в одном плане.",
            })
            continue
        if op.transition_id in redirected_transition_ids:
            errors.append({
                "code": "duplicate_operation",
                **err_node,
                "message": f"Переход «{op.transition_id}» перенаправляется дважды в одном плане.",
            })
            continue
        redirected_transition_ids.add(op.transition_id)

        trigger = old.get("trigger")
        if not isinstance(trigger, dict) or trigger.get("kind") != "approach":
            kind_label = trigger.get("kind") if isinstance(trigger, dict) else None
            if kind_label == "ready":
                msg = (
                    f"Переход «{op.transition_id}» имеет триггер ready: "
                    "redirect_transition поддерживает только переходы с триггером approach."
                )
            else:
                msg = (
                    f"Переход «{op.transition_id}» не имеет триггера approach: "
                    "redirect_transition поддерживает только переходы с триггером approach."
                )
            errors.append({
                "code": "unsupported_transition_kind",
                **err_node,
                "message": msg,
            })
            continue

        try:
            expected = ExpectedTransition.model_validate({k: v for k, v in old.items() if k != "id"})
        except ValidationError as exc:
            errors.append({
                "code": "invalid_transition",
                **err_node,
                "message": str(exc).splitlines()[0],
            })
            continue

        if not isinstance(from_node_id, str) or index.unique_scene_node(from_node_id) is None:
            errors.append({
                "code": "invalid_scene",
                **err_node,
                "message": (
                    f"Исходный узел «{from_node_id}» перехода «{op.transition_id}» должен быть уникальной сценой."
                ),
            })
            continue

        from_turn = index.find_turn(from_node_id)
        if op.to_node_id in planned_new_endings:
            to_turn: int | None = planned_new_endings[op.to_node_id]
        else:
            target_records = index.nodes_by_id.get(op.to_node_id) or []
            if len(target_records) != 1:
                errors.append({
                    "code": "invalid_target",
                    "node_id": from_node_id,
                    "message": f"Целевой узел «{op.to_node_id}» не существует в документе и не создан в этом плане.",
                })
                continue
            to_turn = target_records[0]["turn_number"]
        if from_turn is None or to_turn != from_turn + 1:
            errors.append({
                "code": "invalid_target",
                "node_id": from_node_id,
                "message": (
                    f"Цель «{op.to_node_id}» (ход {to_turn}) должна находиться строго на следующем ходу "
                    f"после «{from_node_id}» (ход {from_turn})."
                ),
            })
            continue

        if old.get("to_node_id") == op.to_node_id:
            continue

        try:
            compiled_redirects.append(
                RebindTransition(
                    transition_id=op.transition_id,
                    expected=expected,
                    approach_id=trigger["approach_id"],
                    outcome=trigger["outcome"],
                    to_node_id=op.to_node_id,
                )
            )
        except ValidationError as exc:
            errors.append({
                "code": "invalid_transition",
                "node_id": from_node_id,
                "message": str(exc).splitlines()[0],
            })

    # Build active (from, approach/ready, outcome) set after planned removals
    active_triggers: set[tuple[str, str, str | None]] = set()
    existing_transition_ids: set[str] = set()
    for tr in adventure.get("transitions") or []:
        if not isinstance(tr, dict):
            continue
        tid = tr.get("id")
        if isinstance(tid, str):
            existing_transition_ids.add(tid)
            if tid in removed_transition_ids:
                continue
        trig = tr.get("trigger") if isinstance(tr.get("trigger"), dict) else {}
        from_id = tr.get("from_node_id")
        if isinstance(from_id, str):
            if trig.get("kind") == "ready":
                active_triggers.add((from_id, "$ready", None))
            elif trig.get("kind") == "approach":
                ap_id = trig.get("approach_id")
                out = trig.get("outcome")
                if isinstance(ap_id, str) and isinstance(out, str):
                    active_triggers.add((from_id, ap_id, out))

    # Pass 3: add_transition
    for op in plan.operations:
        if not isinstance(op, ModelAddTransition):
            continue
        scene = index.unique_scene_node(op.from_node_id)
        if scene is None:
            errors.append({
                "code": "invalid_scene",
                "node_id": op.from_node_id,
                "message": f"Исходный узел «{op.from_node_id}» должен быть уникальной сценой.",
            })
            continue
        action = index.resolve_action(op.from_node_id, op.approach_id)
        if action is None:
            errors.append({
                "code": "unknown_approach",
                "node_id": op.from_node_id,
                "message": f"Способ «{op.approach_id}» не найден в сцене «{op.from_node_id}».",
            })
            continue
        if op.outcome not in action.allowed_outcomes():
            errors.append({
                "code": "invalid_outcome",
                "node_id": op.from_node_id,
                "message": (
                    f"Исход «{op.outcome}» недоступен для способа «{op.approach_id}» "
                    f"в сцене «{op.from_node_id}» (допустимо: {', '.join(action.allowed_outcomes())})."
                ),
            })
            continue

        from_turn = index.find_turn(op.from_node_id)
        if op.to_node_id in planned_new_endings:
            to_turn = planned_new_endings[op.to_node_id]
        else:
            target_records = index.nodes_by_id.get(op.to_node_id) or []
            if len(target_records) != 1:
                errors.append({
                    "code": "invalid_target",
                    "node_id": op.from_node_id,
                    "message": f"Целевой узел «{op.to_node_id}» не существует в документе и не создан в этом плане.",
                })
                continue
            to_turn = target_records[0]["turn_number"]
        if from_turn is None or to_turn != from_turn + 1:
            errors.append({
                "code": "invalid_target",
                "node_id": op.from_node_id,
                "message": (
                    f"Цель «{op.to_node_id}» (ход {to_turn}) должна находиться строго на следующем ходу "
                    f"после «{op.from_node_id}» (ход {from_turn})."
                ),
            })
            continue

        trigger_key = (op.from_node_id, op.approach_id, op.outcome)
        if trigger_key in active_triggers:
            errors.append({
                "code": "duplicate_transition",
                "node_id": op.from_node_id,
                "message": f"Переход из «{op.from_node_id}» для ({op.approach_id}, {op.outcome}) уже существует.",
            })
            continue
        active_triggers.add(trigger_key)

        raw_tid = op.transition_id.strip() if isinstance(op.transition_id, str) else ""
        if raw_tid:
            if not _is_valid_entity_id(raw_tid) or contains_lone_surrogate(raw_tid):
                errors.append({
                    "code": "invalid_transition_id",
                    "node_id": op.from_node_id,
                    "message": f"Недопустимый идентификатор перехода «{raw_tid}».",
                })
                continue
            if raw_tid in existing_transition_ids or raw_tid in used_new_transition_ids:
                errors.append({
                    "code": "duplicate_transition_id",
                    "node_id": op.from_node_id,
                    "message": f"Идентификатор перехода «{raw_tid}» уже занят.",
                })
                continue
            tid = raw_tid
        else:
            tid = _generate_transition_id(
                op.from_node_id,
                op.approach_id,
                op.outcome,
                existing_transition_ids | used_new_transition_ids | author_removed_transition_ids,
            )
        used_new_transition_ids.add(tid)
        compiled_additions.append(
            AddTransition(
                transition_id=tid,
                from_node_id=op.from_node_id,
                approach_id=op.approach_id,
                outcome=op.outcome,
                to_node_id=op.to_node_id,
            )
        )

    # Pass 4: content operations (set_node_field, set_npc_line, append_npc_line, set_approach_field)
    seen_node_fields: set[tuple[str, str]] = set()
    seen_npc_lines: set[tuple[str, str, int | None]] = set()
    seen_approach_fields: set[tuple[str, str, str]] = set()

    for op in plan.operations:
        if isinstance(op, ModelSetNodeField):
            records = index.nodes_by_id.get(op.node_id) or []
            if len(records) != 1:
                errors.append({
                    "code": "unknown_node",
                    "node_id": op.node_id,
                    "message": f"Узел «{op.node_id}» не найден однозначно в документе.",
                })
                continue
            node = records[0]["node"]
            node_kind = node.get("kind")
            allowed_fields = _allowed_node_text_fields(node_kind)
            if op.field not in allowed_fields:
                errors.append({
                    "code": "forbidden_field",
                    "node_id": op.node_id,
                    "message": (
                        f"Поле «{op.field}» недопустимо для узла «{op.node_id}» типа «{node_kind}». "
                        f"Доступные текстовые поля: {', '.join(sorted(allowed_fields))}."
                    ),
                })
                continue
            if contains_lone_surrogate(op.value):
                errors.append({
                    "code": "invalid_unicode",
                    "node_id": op.node_id,
                    "message": "Значение поля содержит некорректные символы Unicode.",
                })
                continue
            value = op.value.strip()
            if op.field != "author_notes" and not value:
                errors.append({
                    "code": "empty_value",
                    "node_id": op.node_id,
                    "message": f"Поле «{op.field}» узла «{op.node_id}» не должно быть пустым.",
                })
                continue
            target_key = (op.node_id, op.field)
            if target_key in seen_node_fields:
                errors.append({
                    "code": "duplicate_operation",
                    "node_id": op.node_id,
                    "message": f"Поле «{op.field}» узла «{op.node_id}» изменяется дважды в одном плане.",
                })
                continue
            seen_node_fields.add(target_key)
            if op.field == "author_notes" and not value:
                if "author_notes" not in node:
                    continue
            elif node.get(op.field) == value:
                continue
            try:
                compiled_content.append(SetNodeField(node_id=op.node_id, field=op.field, value=value))
            except ValidationError as exc:
                errors.append({
                    "code": "invalid_node_field", "node_id": op.node_id, "message": str(exc).splitlines()[0],
                })

        elif isinstance(op, ModelSetNpcLine):
            records = index.nodes_by_id.get(op.node_id) or []
            if len(records) != 1:
                errors.append({
                    "code": "unknown_node",
                    "node_id": op.node_id,
                    "message": f"Узел «{op.node_id}» не найден однозначно в документе.",
                })
                continue
            node = records[0]["node"]
            if node.get("kind") not in ("opening", "scene"):
                errors.append({
                    "code": "forbidden_field",
                    "node_id": op.node_id,
                    "message": f"Реплики NPC недопустимы для узла типа «{node.get('kind')}».",
                })
                continue
            node_npc_ids = set(node.get("npc_ids") or [])
            if op.npc_id not in node_npc_ids or op.npc_id not in world_npc_ids:
                errors.append({
                    "code": "unknown_npc",
                    "node_id": op.node_id,
                    "message": f"NPC «{op.npc_id}» не входит в состав узла «{op.node_id}» или мира.",
                })
                continue
            text = op.text.strip()
            if not text or contains_lone_surrogate(text):
                errors.append({
                    "code": "empty_value",
                    "node_id": op.node_id,
                    "message": f"Текст реплики NPC «{op.npc_id}» не должен быть пустым.",
                })
                continue
            node_lines = list(node.get("npc_lines") or [])
            resolved_index: int | None
            if op.line_index is not None:
                if op.line_index == len(node_lines) and not any(
                    isinstance(line, dict) and line.get("npc_id") == op.npc_id for line in node_lines
                ):
                    resolved_index = None
                elif 0 <= op.line_index < len(node_lines):
                    if node_lines[op.line_index].get("npc_id") != op.npc_id:
                        errors.append({
                            "code": "npc_line_mismatch",
                            "node_id": op.node_id,
                            "message": (
                                f"Реплика {op.line_index} в узле «{op.node_id}» "
                                f"не принадлежит NPC «{op.npc_id}»."
                            ),
                        })
                        continue
                    resolved_index = op.line_index
                else:
                    errors.append({
                        "code": "invalid_line_index",
                        "node_id": op.node_id,
                        "message": f"Индекс реплики {op.line_index} отсутствует в узле «{op.node_id}».",
                    })
                    continue
            else:
                match_idx = next(
                    (
                        idx
                        for idx, item in enumerate(node_lines)
                        if isinstance(item, dict) and item.get("npc_id") == op.npc_id
                    ),
                    None,
                )
                resolved_index = match_idx

            npc_key = (op.node_id, op.npc_id, resolved_index)
            if npc_key in seen_npc_lines:
                errors.append({
                    "code": "duplicate_operation",
                    "node_id": op.node_id,
                    "message": f"Реплика NPC «{op.npc_id}» в узле «{op.node_id}» изменяется дважды в одном плане.",
                })
                continue
            seen_npc_lines.add(npc_key)
            if resolved_index is not None and node_lines[resolved_index].get("text") == text:
                continue
            try:
                compiled_content.append(
                    SetNpcLine(node_id=op.node_id, npc_id=op.npc_id, line_index=resolved_index, text=text)
                )
            except ValidationError as exc:
                errors.append({"code": "invalid_npc_line", "node_id": op.node_id, "message": str(exc).splitlines()[0]})

        elif isinstance(op, ModelAppendNpcLine):
            records = index.nodes_by_id.get(op.node_id) or []
            if len(records) != 1:
                errors.append({
                    "code": "unknown_node",
                    "node_id": op.node_id,
                    "message": f"Узел «{op.node_id}» не найден однозначно в документе.",
                })
                continue
            node = records[0]["node"]
            if node.get("kind") not in ("opening", "scene"):
                errors.append({
                    "code": "forbidden_field",
                    "node_id": op.node_id,
                    "message": f"Реплики NPC недопустимы для узла типа «{node.get('kind')}».",
                })
                continue
            node_npc_ids = set(node.get("npc_ids") or [])
            if op.npc_id not in node_npc_ids or op.npc_id not in world_npc_ids:
                errors.append({
                    "code": "unknown_npc",
                    "node_id": op.node_id,
                    "message": f"NPC «{op.npc_id}» не входит в состав узла «{op.node_id}» или мира.",
                })
                continue
            if contains_lone_surrogate(op.text):
                errors.append({
                    "code": "invalid_unicode",
                    "node_id": op.node_id,
                    "message": f"Текст реплики NPC «{op.npc_id}» содержит некорректные символы Unicode.",
                })
                continue
            text = op.text.strip()
            if not text:
                errors.append({
                    "code": "empty_value",
                    "node_id": op.node_id,
                    "message": f"Текст реплики NPC «{op.npc_id}» не должен быть пустым.",
                })
                continue
            try:
                compiled_content.append(AppendNpcLine(node_id=op.node_id, npc_id=op.npc_id, text=text))
            except ValidationError as exc:
                errors.append({"code": "invalid_npc_line", "node_id": op.node_id, "message": str(exc).splitlines()[0]})

        elif isinstance(op, ModelSetApproachField):
            scene = index.unique_scene_node(op.node_id)
            if scene is None:
                errors.append({
                    "code": "invalid_scene",
                    "node_id": op.node_id,
                    "message": f"Узел «{op.node_id}» должен быть уникальной сценой.",
                })
                continue
            if op.approach_id in index.duplicate_approach_ids.get(op.node_id, []):
                errors.append({
                    "code": "ambiguous_approach",
                    "node_id": op.node_id,
                    "message": f"Способ «{op.approach_id}» дублируется в сцене «{op.node_id}».",
                })
                continue
            approach = next(
                (
                    ap
                    for ap in (scene.get("approaches") or [])
                    if isinstance(ap, dict) and ap.get("id") == op.approach_id
                ),
                None,
            )
            if approach is None:
                errors.append({
                    "code": "unknown_approach",
                    "node_id": op.node_id,
                    "message": f"Способ «{op.approach_id}» не найден в сцене «{op.node_id}».",
                })
                continue
            value = op.value.strip()
            if not value or contains_lone_surrogate(value):
                errors.append({
                    "code": "empty_value",
                    "node_id": op.node_id,
                    "message": f"Поле «{op.field}» способа «{op.approach_id}» не должно быть пустым.",
                })
                continue
            ap_key = (op.node_id, op.approach_id, op.field)
            if ap_key in seen_approach_fields:
                errors.append({
                    "code": "duplicate_operation",
                    "node_id": op.node_id,
                    "message": f"Поле «{op.field}» способа «{op.approach_id}» изменяется дважды в одном плане.",
                })
                continue
            seen_approach_fields.add(ap_key)
            if approach.get(op.field) == value:
                continue
            try:
                compiled_content.append(
                    SetApproachField(
                        node_id=op.node_id,
                        approach_id=op.approach_id,
                        field=op.field,
                        value=value,
                    )
                )
            except ValidationError as exc:
                errors.append({
                    "code": "invalid_approach_field",
                    "node_id": op.node_id,
                    "message": str(exc).splitlines()[0],
                })

    if errors:
        return {"outcome": "retryable_error", "errors": errors}

    ordered_ops: list[GraphOperation] = sorted(
        [*compiled_endings, *compiled_removals, *compiled_redirects, *compiled_additions, *compiled_content],
        key=_operation_order_key,
    )
    if not ordered_ops:
        return {
            "outcome": "answered",
            "message": safe_message(message),
            "operations": [],
            "preview": [],
            "candidate_document": None,
            "remaining_issues": [],
            "issues": [],
        }

    try:
        candidate_doc = execute_operations(effective_document, ordered_ops)
    except (KeyError, TypeError, ValueError, IndexError, RecursionError, AttributeError) as exc:
        return {
            "outcome": "retryable_error",
            "errors": [{
                "code": "execution_error",
                "message": _safe_display_text(f"Не удалось применить операции к документу: {exc}"),
            }],
        }

    if contains_lone_surrogate(candidate_doc):
        return {
            "outcome": "retryable_error",
            "errors": [{"code": "invalid_unicode", "message": "Кандидат содержит некорректные символы Unicode."}],
        }
    if unsafe := _unsafe_number_reason(candidate_doc):
        return {
            "outcome": "retryable_error",
            "errors": [{"code": "unsafe_number", "message": unsafe}],
        }
    if _exceeds_max_depth(candidate_doc):
        return {
            "outcome": "retryable_error",
            "errors": [{"code": "too_deep", "message": "Кандидат превышает максимальную вложенность JSON."}],
        }

    try:
        protection_reasons = _check_author_protection(
            baseline_document,
            effective_document,
            candidate_doc,
            ordered_ops,
            through_docs=through_docs,
        )
    except (KeyError, TypeError, ValueError, IndexError, RecursionError, AttributeError) as exc:
        return {
            "outcome": "retryable_error",
            "errors": [{
                "code": "author_protection_error",
                "message": _safe_display_text(f"Не удалось проверить сохранность правок автора: {exc}"),
            }],
        }
    if protection_reasons:
        return {
            "outcome": "retryable_error",
            "errors": [
                {"code": "author_change_protected", "message": reason}
                for reason in protection_reasons[:8]
            ],
        }

    try:
        effective_issues = _safe_validate_adventure(effective_document)
        candidate_issues = _safe_validate_adventure(candidate_doc)
        baseline_counter = Counter(_validation_identity(effective_document, item) for item in effective_issues)
        new_issues: list[dict[str, str]] = []
        remaining_issues: list[dict[str, str]] = []
        for item in candidate_issues:
            ident = _validation_identity(candidate_doc, item)
            if baseline_counter[ident] > 0:
                baseline_counter[ident] -= 1
                remaining_issues.append({
                    "code": "validation",
                    "path": item.get("path"),
                    "message": _safe_display_text(item.get("message") or ""),
                })
            else:
                issue_path = item.get("path")
                issue_node_id = _resolve_node_id_from_path(candidate_doc, issue_path)
                new_issues.append({
                    "code": "validation",
                    "path": issue_path,
                    **({"node_id": issue_node_id} if issue_node_id else {}),
                    "message": _safe_display_text(item.get("message") or ""),
                })

        if new_issues:
            return {
                "outcome": "retryable_error",
                "errors": [
                    {
                        "code": "validation",
                        "path": item.get("path"),
                        **({"node_id": item["node_id"]} if item.get("node_id") else {}),
                        "message": f"{item.get('path') or '(корень)'} — {item['message']}",
                    }
                    for item in new_issues[:10]
                ],
            }

        preview = preview_delta(effective_document, candidate_doc)
        if not preview:
            return {
                "outcome": "answered",
                "message": safe_message(message),
                "operations": [],
                "preview": [],
                "candidate_document": None,
                "remaining_issues": remaining_issues,
                "issues": [],
            }

        focus_found = find_v2_node(effective_document, focus_node_id)
        focus_matches = _node_matches(effective_document, focus_node_id)
        focus_path = focus_matches[0]["path"] if focus_found and len(focus_matches) == 1 else ""
        scope: Literal["node", "document"] = (
            "node" if focus_path and _is_node_only_preview(preview, focus_path) else "document"
        )
    except (KeyError, TypeError, ValueError, IndexError, RecursionError, AttributeError) as exc:
        return {
            "outcome": "retryable_error",
            "errors": [{
                "code": "preview_error",
                "message": _safe_display_text(f"Не удалось построить предпросмотр изменений: {exc}"),
            }],
        }

    return {
        "outcome": "ready",
        "message": safe_message(message),
        "scope": scope,
        "operations": ordered_ops,
        "preview": preview,
        "candidate_document": candidate_doc,
        "remaining_issues": remaining_issues,
        "issues": [],
    }


def build_proposal_retry_feedback(
    errors: Sequence[dict[str, Any]],
    effective_document: dict[str, Any],
    focus_node_id: str,
) -> dict[str, Any]:
    """Provide structured validation feedback and per-failed-node context for the single bounded retry."""
    index = GraphIndex(effective_document)
    world = effective_document.get("world") if isinstance(effective_document.get("world"), dict) else {}
    world_npc_ids = {
        npc["id"]
        for npc in (world.get("npcs") or [])
        if isinstance(npc, dict) and isinstance(npc.get("id"), str)
    }

    formatted_errors: list[dict[str, Any]] = []
    failed_node_ids: list[str] = []
    seen_failed_nodes: set[str] = set()

    for err in errors:
        raw_node_id = err.get("node_id")
        resolved_node_id = (
            raw_node_id
            if isinstance(raw_node_id, str) and raw_node_id
            else _resolve_node_id_from_path(effective_document, err.get("path"))
        )
        if resolved_node_id is not None and resolved_node_id not in seen_failed_nodes:
            seen_failed_nodes.add(resolved_node_id)
            failed_node_ids.append(resolved_node_id)
        formatted_errors.append({
            "code": str(err.get("code") or "validation"),
            **({"path": err["path"]} if err.get("path") else {}),
            **({"node_id": resolved_node_id} if resolved_node_id else {}),
            "message": _safe_display_text(err.get("message") or ""),
        })

    target_node_ids = failed_node_ids if failed_node_ids else [focus_node_id]
    node_contexts: dict[str, dict[str, Any]] = {}
    allowed_actions: list[dict[str, Any]] = []
    allowed_targets: list[dict[str, Any]] = []
    seen_target_keys: set[tuple[Any, Any, Any]] = set()

    for nid in target_node_ids:
        actions = index.available_actions(only_node_id=nid)
        targets = index.allowed_targets(nid)
        records = index.nodes_by_id.get(nid) or []
        node = records[0]["node"] if len(records) == 1 else None
        raw_npc_ids = node.get("npc_ids") if isinstance(node, dict) else None
        npc_ids = list(dict.fromkeys(
            npc_id
            for npc_id in (raw_npc_ids if isinstance(raw_npc_ids, list) else [])
            if isinstance(npc_id, str) and npc_id in world_npc_ids
        ))
        node_contexts[nid] = {
            "node_id": nid,
            "allowed_actions": actions,
            "allowed_targets": targets,
            "npc_ids": npc_ids,
        }
        allowed_actions.extend(actions)
        for target in targets:
            tkey = (target.get("node_id"), target.get("turn"), target.get("kind"))
            if tkey not in seen_target_keys:
                seen_target_keys.add(tkey)
                allowed_targets.append(target)

    return {
        "errors": formatted_errors,
        "focus_node_id": focus_node_id,
        "failed_node_ids": target_node_ids,
        "node_contexts": node_contexts,
        "allowed_actions": allowed_actions,
        "allowed_targets": allowed_targets,
    }
