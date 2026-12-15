"""Stage manual or AI-proposed graph edits without persistence."""

from collections import Counter
from collections.abc import Sequence
from typing import Any

from pydantic import ValidationError

from app.core.authoring.graph_edit.analyze import (
    _replace_node,
    _safe_display_text,
    _safe_validate_adventure,
    _stable_path_tokens,
    _validation_identity,
    _validation_issue_key,
    analyze_graph_edit,
)
from app.core.authoring.graph_edit.changes import author_change_violations
from app.core.authoring.graph_edit.constraints import (
    TransactionConflict,
    compile_transition_operations,
    guard_retained_transition_bindings,
)
from app.core.authoring.graph_edit.dependencies import GraphIndex
from app.core.authoring.graph_edit.executor import execute_operations
from app.core.authoring.graph_edit.json_text import parse_node_text
from app.core.authoring.graph_edit.operations import GraphOperation, ManualDecision, RebindClueSource
from app.core.authoring.graph_edit.preview import build_preview


def _candidate_validation(
    before: dict[str, Any], author_document: dict[str, Any], candidate: dict[str, Any],
    analysis: dict[str, Any], scene_path: str,
) -> list[dict[str, Any]]:
    baseline = Counter(_validation_identity(before, issue) for issue in _safe_validate_adventure(before))
    related = [scene_path]
    for dep in analysis["dependencies"]:
        path = dep.get("path")
        if not path:
            continue
        match dep["kind"]:
            case "incoming_transition" | "outgoing_transition":
                related.append(path)
            case "clue_source":
                related.append(path.rsplit(".approach_id", 1)[0])
            case "route_step":
                related.append(path)
            case "retry_reference":
                related.append(path.split(".retry_of", 1)[0])
    prefixes = [_stable_path_tokens(author_document, path) for path in related]
    issues = []
    for item in _safe_validate_adventure(candidate):
        identity = _validation_identity(candidate, item)
        retained = baseline[identity] > 0
        if retained:
            baseline[identity] -= 1
        path = item.get("path") or "(корень)"
        tokens = _stable_path_tokens(candidate, path)
        blocks = not retained or path == "(корень)" or any(tokens[:len(prefix)] == prefix for prefix in prefixes)
        issues.append({
            "code": "validation", "key": _validation_issue_key(candidate, item, baseline=retained),
            "path": path, "message": _safe_display_text(item["message"]), "action": "fix_validation",
            "related": blocks, "details": {"baseline": retained},
        })
    return issues


def _author_protection_violations(
    before_document: dict[str, Any],
    author_document: dict[str, Any],
    candidate: dict[str, Any],
    operations: Sequence[GraphOperation],
    node_id: str,
) -> list[str]:
    record_b = GraphIndex(before_document).scene_node_record(node_id)
    record_a = GraphIndex(author_document).scene_node_record(node_id)
    record_c = GraphIndex(candidate).scene_node_record(node_id)
    if record_b is None or record_a is None or record_c is None:
        return ["Выбранная сцена не найдена после применения операций."]
    node_a = record_a["node"]
    node_c = record_c["node"]
    approaches_a = node_a.get("approaches") if isinstance(node_a.get("approaches"), list) else []
    approach_indices = {
        ap.get("id"): idx for idx, ap in enumerate(approaches_a)
        if isinstance(ap, dict) and isinstance(ap.get("id"), str)
    }
    exempt_paths: list[tuple[str | int, ...]] = []
    for op in operations:
        if isinstance(op, RebindClueSource) and op.add_effect and op.expected.node_id == node_id:
            idx = approach_indices.get(op.approach_id)
            if idx is not None:
                exempt_paths.append(("approaches", idx, op.effect_field))
                effects = approaches_a[idx].get(op.effect_field)
                start = len(effects) if isinstance(effects, list) else 0
                exempt_paths.append(("approaches", idx, op.effect_field, start))
    return author_change_violations(
        record_b["node"],
        node_a,
        node_c,
        exempt_paths=tuple(exempt_paths),
        display_prefix=(),
    )


def build_author_document(
    document: dict[str, Any], node_id: str, text: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Substitute parsed T into B once, returning (scene_record, author_document)."""
    parsed, issues = parse_node_text(text)
    record = GraphIndex(document).scene_node_record(node_id)
    if parsed is None or issues or record is None:
        return None, None
    return record, _replace_node(document, record["turn_index"], record["node_index"], parsed)


def stage_graph_edit_decisions(
    document: dict[str, Any],
    author_document: dict[str, Any],
    analysis: dict[str, Any],
    scene_path: str,
    decisions: Sequence[ManualDecision],
) -> dict[str, Any]:
    """Compile, execute, guard, and validate typed decisions on a private copy of A."""
    operations = compile_transition_operations(author_document, analysis, decisions)
    candidate = execute_operations(author_document, operations)
    guard_retained_transition_bindings(document, candidate)
    violations = _author_protection_violations(
        document, author_document, candidate, operations, analysis["node_id"],
    )
    if violations:
        raise TransactionConflict(violations[0], code="author_change_protected")
    validation = _candidate_validation(document, author_document, candidate, analysis, scene_path)
    if any(issue["related"] for issue in validation):
        return {
            **analysis,
            "status": "validation_failed",
            "issues": validation,
            "operations": [],
            "candidate_document": None,
            "preview": None,
        }
    return {
        **analysis,
        "status": "ready",
        "conflicts": [],
        "questions": [],
        "issues": validation,
        "option_groups": {},
        "operations": [op.model_dump(mode="json") for op in operations],
        "candidate_document": candidate,
        "preview": build_preview(document, author_document, candidate),
    }


def plan_manual_graph_edit(
    document: dict[str, Any],
    *,
    node_id: str,
    text: str,
    request_id: str,
    expected_snapshot: str,
    decisions: Sequence[ManualDecision],
    base_revision: int = 0,
    source_scope: str = "preview",
    source_ref: str = "preview",
) -> dict[str, Any]:
    analysis = analyze_graph_edit(
        document, node_id=node_id, text=text, request_id=request_id,
        base_revision=base_revision, source_scope=source_scope, source_ref=source_ref,
    )
    if expected_snapshot != analysis["snapshot"]:
        return {**analysis, "status": "stale"}
    if analysis["status"] not in ("analyzed", "needs_clarification"):
        return analysis
    record, author_document = build_author_document(document, node_id, text)
    if record is None or author_document is None:
        return analysis
    try:
        return stage_graph_edit_decisions(
            document, author_document, analysis, record["path"], decisions,
        )
    except TransactionConflict as exc:
        return {**analysis, "status": "needs_clarification", "issues": [*analysis["issues"], {
            "code": "manual_decision", "key": "manual:decision", "message": str(exc), "related": True,
        }]}
    except ValidationError:
        return {**analysis, "status": "needs_clarification", "issues": [*analysis["issues"], {
            "code": "manual_decision", "key": "manual:decision",
            "message": "Существующая сущность содержит идентификатор или поля, неподдерживаемые этим режимом. "
                       "Исправьте её в режиме «Документ целиком».",
            "related": True,
        }]}
