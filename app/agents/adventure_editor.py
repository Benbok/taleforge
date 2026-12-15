"""Shared authoring assistant tool caller and graph_edit analysis/manual contracts."""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field, ValidationError, field_validator

from app.agents.hero_creation import _metrics
from app.agents.llm import LLMError, model_for, reply_audit_error
from app.core.authoring.contracts import Contract
from app.core.authoring.graph_edit.operations import GraphOperation, ManualDecision
from app.core.campaigns import default_model_profile
from app.db.models import LlmCall

MAX_JSON_DEPTH = 100
MAX_JS_SAFE_INTEGER = 2**53 - 1
_JSON_PARSE_ERRORS = (json.JSONDecodeError, ValueError, RecursionError, TypeError)


class AssistantHistoryEntry(Contract):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)
    node_id: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("content")
    @classmethod
    def _strip_content(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Сообщение истории не должно быть пустым")
        return cleaned


class PreviewAssistantSource(Contract):
    kind: Literal["preview"]
    document: dict[str, Any]


class DraftAssistantSource(Contract):
    kind: Literal["draft"]
    draft_id: UUID
    base_revision: int = Field(ge=1, lt=2_147_483_647)
    document: dict[str, Any] | None = None


class ProjectAssistantSource(Contract):
    kind: Literal["project"]
    project_id: str = Field(min_length=1, max_length=32)
    base_revision: int = Field(ge=1, lt=2_147_483_647)
    document: dict[str, Any] | None = None


AssistantSource = Annotated[
    PreviewAssistantSource | DraftAssistantSource | ProjectAssistantSource,
    Field(discriminator="kind"),
]


class _GraphEditInput(Contract):
    """Точный текст узла и идентификатор запроса для режима «Узел и связи»."""

    text: str = Field(min_length=1, max_length=400_000)
    request_id: str = Field(min_length=1, max_length=128)

    @field_validator("request_id")
    @classmethod
    def _safe_request_id(cls, value: str) -> str:
        if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
            raise ValueError("Идентификатор запроса содержит некорректные символы Unicode")
        return value


class GraphEditContext(_GraphEditInput):
    mode: Literal["analyze"]


class GraphEditManualContext(_GraphEditInput):
    mode: Literal["manual"]
    expected_snapshot: str = Field(pattern=r"^[a-f0-9]{64}$")
    decisions: list[ManualDecision] = Field(max_length=512)


class GraphEditOptionGroup(Contract):
    actions: list[dict[str, Any]] = Field(default_factory=list)
    targets: list[dict[str, Any]] = Field(default_factory=list)


class GraphEditChange(Contract):
    kind: str
    key: str
    path: str | None = None
    node_id: str | None = None
    approach_id: str | None = None
    fields: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)


class GraphEditDependency(Contract):
    key: str
    kind: str
    status: str
    node_id: str | None = None
    approach_id: str | None = None
    path: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class GraphEditConflict(Contract):
    code: str
    key: str
    path: str | None = None
    message: str
    action: str
    entity: dict[str, Any] = Field(default_factory=dict)
    details: dict[str, Any] = Field(default_factory=dict)
    allowed: dict[str, Any] = Field(default_factory=dict)
    option_group: str | None = None


class GraphEditQuestion(Contract):
    code: str
    key: str
    path: str | None = None
    message: str
    action: str
    conflict_key: str | None = None
    allowed: dict[str, Any] = Field(default_factory=dict)
    option_group: str | None = None


class GraphEditIssue(Contract):
    code: str
    key: str
    path: str | None = None
    message: str
    action: str | None = None
    related: bool = True
    details: dict[str, Any] = Field(default_factory=dict)


class GraphEditDelta(Contract):
    path: str
    kind: Literal["added", "removed", "changed"]
    entity_id: str | None = None
    before: Any = None
    after: Any = None


class GraphEditPreview(Contract):
    author: list[GraphEditDelta]
    links: list[GraphEditDelta]
    total: list[GraphEditDelta]


class GraphEditReply(Contract):
    request_id: str
    snapshot: str
    status: Literal[
        "analyzed",
        "needs_clarification",
        "scope_conflict",
        "validation_failed",
        "no_changes",
        "ready",
        "stale",
    ]
    node_id: str
    turn: int | None = None
    changes: list[GraphEditChange] = Field(default_factory=list)
    dependencies: list[GraphEditDependency] = Field(default_factory=list)
    conflicts: list[GraphEditConflict] = Field(default_factory=list)
    questions: list[GraphEditQuestion] = Field(default_factory=list)
    option_groups: dict[str, GraphEditOptionGroup] = Field(default_factory=dict)
    issues: list[GraphEditIssue] = Field(default_factory=list)
    operations: list[Annotated[GraphOperation, Field(discriminator="kind")]] = Field(default_factory=list)
    candidate_document: dict[str, Any] | None = None
    preview: GraphEditPreview | None = None


class AdventureAssistantRequest(Contract):
    source: AssistantSource
    node_id: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=4000)
    history: list[AssistantHistoryEntry] = Field(default_factory=list, max_length=20)
    graph_edit: Annotated[
        GraphEditContext | GraphEditManualContext,
        Field(discriminator="mode"),
    ]

    @field_validator("message")
    @classmethod
    def _strip_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Сообщение не должно быть пустым")
        return cleaned


class AdventureAssistantReply(Contract):
    message: str
    node_id: str
    base_revision: int
    graph_edit: GraphEditReply


class _ToolOutputError(ValueError):
    """Structured tool-output error preserved for internal callers (like adventure_proposal)."""

    def __init__(self, message: str, *, code: str = "invalid_tool_output") -> None:
        super().__init__(message)
        self.code = code


class _UnsafeNumberError(ValueError):
    """Числовой литерал JSON нельзя безопасно передать в JavaScript-клиент."""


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


def _unsafe_integer_reason(value: Any, subject: str) -> str:
    shown = format(value, "f") if isinstance(value, Decimal) else str(value)
    if len(shown) > 30:
        shown = shown[:29] + "…"
    return (
        f"{subject} содержит целое число вне безопасного диапазона JavaScript "
        f"(|n| > 2^53 - 1): {shown}"
    )


def _number_parse_hooks(subject: str) -> dict[str, Callable[[str], Any]]:
    def parse_int(raw: str) -> int:
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("слишком длинное целое в JSON") from exc
        if abs(value) > MAX_JS_SAFE_INTEGER:
            raise _UnsafeNumberError(_unsafe_integer_reason(value, subject))
        return value

    def parse_float(raw: str) -> float:
        try:
            decimal_value = Decimal(raw)
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("нечисловой литерал JSON") from exc
        if not decimal_value.is_finite():
            raise _UnsafeNumberError(f"{subject} содержит неконечное число: {raw}")
        try:
            value = float(decimal_value)
        except (OverflowError, ValueError) as exc:
            raise _UnsafeNumberError(f"{subject} содержит переполненное число: {raw}") from exc
        if not math.isfinite(value):
            raise _UnsafeNumberError(f"{subject} содержит переполненное неконечное число: {raw}")
        if decimal_value == decimal_value.to_integral_value() and abs(decimal_value) > MAX_JS_SAFE_INTEGER:
            raise _UnsafeNumberError(_unsafe_integer_reason(decimal_value, subject))
        if Decimal(str(value)) != decimal_value:
            raise _UnsafeNumberError(
                f"{subject} содержит число, которое нельзя точно передать без потери десятичных цифр: {raw}"
            )
        return value

    def parse_constant(raw: str) -> Any:
        raise _UnsafeNumberError(f"{subject} содержит недопустимое неконечное число: {raw}")

    return {"parse_int": parse_int, "parse_float": parse_float, "parse_constant": parse_constant}


def _ascii_key_name(key: str, limit: int = 120) -> str:
    sample = key if len(key) <= 100 else key[:99] + "…"
    escaped = json.dumps(sample, ensure_ascii=True)
    if len(escaped) > limit:
        escaped = escaped[: limit - 1] + "…"
    return escaped


def _duplicate_names_text(keys: list[str], limit: int = 10) -> str:
    shown = [_ascii_key_name(key) for key in keys[:limit]]
    text = ", ".join(shown)
    if len(keys) > limit:
        text += f" …и ещё {len(keys) - limit}"
    return text


def _json_loads_tracking_duplicates(
    text: str, *, number_subject: str | None = None
) -> tuple[Any, list[str]]:
    """Разбирает JSON и собирает уникальные имена повторяющихся ключей на всех уровнях."""
    duplicates: list[str] = []
    duplicate_seen: set[str] = set()

    def _pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        seen: set[str] = set()
        for key, value in pairs:
            if key in seen:
                if key not in duplicate_seen:
                    duplicate_seen.add(key)
                    duplicates.append(key)
            else:
                seen.add(key)
            result[key] = value
        return result

    hooks: dict[str, Any] = _number_parse_hooks(number_subject) if number_subject is not None else {}
    return json.loads(text, object_pairs_hook=_pairs_hook, **hooks), duplicates


def _parse_strict_json_object(text: str, *, subject: str, label: str) -> dict[str, Any]:
    """Строго разбирает JSON-объект ответа модели: без ремонта, дублей и потери чисел."""
    try:
        value, duplicates = _json_loads_tracking_duplicates(text, number_subject=subject)
    except _UnsafeNumberError:
        raise
    except _JSON_PARSE_ERRORS as exc:
        raise ValueError(f"{label} is not a json object") from exc
    if duplicates:
        raise ValueError(f"{label} содержит повторяющиеся ключи: " + _duplicate_names_text(duplicates))
    if not isinstance(value, dict) or _exceeds_max_depth(value):
        raise ValueError(f"{label} is not a json object")
    return value


def _contains_lone_surrogates(value: Any) -> bool:
    """Ищет одиночные суррогаты UTF-16 в строках и ключах (их нельзя сериализовать в UTF-8)."""
    stack: list[Any] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            if any(0xD800 <= ord(char) <= 0xDFFF for char in current):
                return True
        elif isinstance(current, dict):
            for key, child in current.items():
                if isinstance(key, str) and any(0xD800 <= ord(char) <= 0xDFFF for char in key):
                    return True
                stack.append(child)
        elif isinstance(current, list):
            stack.extend(current)
    return False


def _unsafe_number_reason(value: Any, subject: str) -> str | None:
    """Ищет небезопасные целые и неконечные числа в уже декодированном значении."""
    stack: list[Any] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, bool):
            continue
        if isinstance(current, int):
            if abs(current) > MAX_JS_SAFE_INTEGER:
                return _unsafe_integer_reason(current, subject)
        elif isinstance(current, float):
            if not math.isfinite(current):
                return f"{subject} содержит неконечное число: {current}"
            if current.is_integer() and abs(current) > MAX_JS_SAFE_INTEGER:
                return _unsafe_integer_reason(current, subject)
        elif isinstance(current, Decimal):
            if not current.is_finite():
                return f"{subject} содержит неконечное число: {current}"
            if current == current.to_integral_value() and abs(current) > MAX_JS_SAFE_INTEGER:
                return _unsafe_integer_reason(current, subject)
        elif isinstance(current, dict):
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return None


async def _invoke_author_tool(
    session,
    llm,
    campaign_id: str | None,
    purpose: str,
    system: str,
    payload: dict[str, Any],
    tool: str,
    model_cls,
    *,
    max_tokens: int = 3000,
    temperature: float = 0.2,
    validate_result: Callable[[Any], Any] | None = None,
    strict_model_json: bool = False,
    reject_surrogates: bool = False,
    timeout_seconds: float | None = None,
    retry_provider: bool = True,
    tool_parameters: dict[str, Any] | None = None,
):
    """Execute one authoring tool call, log LlmCall metrics, and return validated output."""
    profile = await default_model_profile(session)
    model = model_for(profile.provider, profile.model) if profile else model_for()
    api_base = profile.api_base if profile else None
    await session.commit()  # no database locks while a provider is thinking
    reply = None
    error = None
    cancelled = False
    try:
        coro = llm.complete(
            [
                dict(role="system", content=system),
                dict(role="user", content=json.dumps(payload, ensure_ascii=False)),
            ],
            model=model,
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": tool,
                        "description": purpose,
                        "parameters": tool_parameters if tool_parameters is not None else model_cls.model_json_schema(),
                    },
                }
            ],
            tool_choice={"type": "function", "function": {"name": tool}},
            max_tokens=max_tokens,
            temperature=temperature,
            api_base=api_base,
            retry_provider=retry_provider,
        )
        reply = await (asyncio.wait_for(coro, timeout=timeout_seconds) if timeout_seconds is not None else coro)
        if reply_audit_error(reply):
            raise _ToolOutputError("Модель вернула неполный или заблокированный ответ.", code="incomplete_reply")
        call = next((c for c in reply.tool_calls if c.name == tool), None)
        if call is not None:
            raw = call.raw_arguments
            if strict_model_json and isinstance(raw, str) and raw.strip():
                parsed = _parse_strict_json_object(raw, subject="ответ модели", label="ответ модели")
                if reject_surrogates and _contains_lone_surrogates(parsed):
                    raise _ToolOutputError(
                        "Ответ модели содержит некорректные символы Unicode.",
                        code="invalid_tool_output",
                    )
                result = model_cls.model_validate(parsed)
            else:
                if reject_surrogates:
                    if _contains_lone_surrogates(call.arguments):
                        raise _ToolOutputError(
                            "Ответ модели содержит некорректные символы Unicode.",
                            code="invalid_tool_output",
                        )
                    unsafe = _unsafe_number_reason(call.arguments, "ответ модели")
                    if unsafe is not None:
                        raise _ToolOutputError(unsafe, code="invalid_tool_output")
                result = model_cls.model_validate(call.arguments)
        elif strict_model_json:
            parsed = _parse_strict_json_object(reply.text, subject="ответ модели", label="ответ модели")
            if reject_surrogates and _contains_lone_surrogates(parsed):
                raise _ToolOutputError(
                    "Ответ модели содержит некорректные символы Unicode.",
                    code="invalid_tool_output",
                )
            result = model_cls.model_validate(parsed)
        else:
            result = model_cls.model_validate(json.loads(reply.text))
        if validate_result is not None:
            result = validate_result(result)
    except asyncio.CancelledError:
        cancelled = True
        error = "cancelled"
        raise
    except TimeoutError:
        error = "timeout"
        raise
    except ValidationError as exc:
        error = "invalid_reply"
        raise _ToolOutputError(
            "Ответ модели не соответствует строгой схеме инструмента: " + str(exc).splitlines()[0],
            code="invalid_tool_schema",
        ) from exc
    except _ToolOutputError:
        error = "invalid_reply"
        raise
    except (ValueError, RecursionError) as exc:
        error = "invalid_reply" if reply else "provider_error"
        raise _ToolOutputError(str(exc), code="invalid_tool_output") from exc
    except LLMError:
        error = "provider_error"
        raise
    finally:
        if not cancelled:
            session.add(
                LlmCall(
                    campaign_id=campaign_id,
                    purpose=purpose,
                    model=reply.model or model if reply else model,
                    error=error,
                    **_metrics(reply),
                )
            )
            await session.commit()
    return result
