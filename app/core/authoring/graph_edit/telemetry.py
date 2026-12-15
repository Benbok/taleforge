"""Safe operational telemetry for graph_edit modes (codes, sizes, timings only)."""

from __future__ import annotations

import json
import logging
from typing import Any

log = logging.getLogger("app.authoring.graph_edit")


def serialized_chars(value: Any) -> int:
    """Return compact JSON character length without logging payload content."""
    try:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    except (TypeError, ValueError, RecursionError):
        return 0


def _codes(items: Any) -> list[str]:
    if not isinstance(items, list):
        return []
    return sorted({str(item.get("code")) for item in items if isinstance(item, dict) and item.get("code")})


def log_graph_edit_event(
    *,
    mode: str,
    source_scope: str,
    graph_data: dict[str, Any],
    duration_ms: int,
    input_chars: int,
    context_chars: int = 0,
    llm_calls: int = 0,
) -> None:
    """Emit structured operational metrics without story text, prompts, or secrets."""
    conflicts = graph_data.get("conflicts") or []
    issues = graph_data.get("issues") or []
    conflict_codes = ",".join(_codes(conflicts)) or "-"
    issue_codes = ",".join(_codes(issues)) or "-"
    output_chars = serialized_chars(graph_data)
    log.info(
        "graph_edit mode=%s scope=%s status=%s duration_ms=%d input_chars=%d "
        "context_chars=%d output_chars=%d llm_calls=%d conflict_count=%d "
        "conflict_codes=%s issue_count=%d issue_codes=%s",
        mode,
        source_scope,
        str(graph_data.get("status") or "unknown"),
        max(0, int(duration_ms)),
        max(0, int(input_chars)),
        max(0, int(context_chars)),
        output_chars,
        max(0, int(llm_calls)),
        len(conflicts),
        conflict_codes,
        len(issues),
        issue_codes,
    )
