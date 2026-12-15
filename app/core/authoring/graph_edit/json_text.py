"""Строгий и ограниченный разбор узла сцены для анализа связей.

Не чинит синтаксис, не принимает повторяющиеся ключи, небезопасные числа,
одиночные суррогаты и слишком глубокую вложенность. Ядро не импортирует агента.
"""

from __future__ import annotations

import json
import math
from decimal import Decimal, InvalidOperation
from typing import Any

MAX_NODE_TEXT_CHARS = 400_000
MAX_JSON_DEPTH = 100
MAX_JS_SAFE_INTEGER = 2**53 - 1


class _UnsafeNumberError(ValueError):
    pass


def _issue(code: str, message: str, *, path: str = "(корень)", details: dict[str, Any] | None = None) -> dict[str, Any]:
    key = f"text:{code}"
    if details and isinstance(details.get("duplicate_keys"), list):
        key += ":" + ",".join(sorted(str(name) for name in details["duplicate_keys"]))
    return {
        "code": code,
        "key": key,
        "path": path,
        "message": message,
        "action": "fix_node_text",
        "related": True,
        "details": details or {},
    }


def _number_hooks() -> dict[str, Any]:
    def parse_int(raw: str) -> int:
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise _UnsafeNumberError("слишком длинное целое в JSON") from exc
        if abs(value) > MAX_JS_SAFE_INTEGER:
            raise _UnsafeNumberError(f"Число {raw} нельзя безопасно передать в JavaScript-клиент.")
        return value

    def parse_float(raw: str) -> float:
        try:
            decimal_value = Decimal(raw)
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("нечисловой литерал JSON") from exc
        if not decimal_value.is_finite():
            raise _UnsafeNumberError(f"Неконечное число в JSON: {raw}")
        try:
            value = float(decimal_value)
        except (OverflowError, ValueError) as exc:
            raise _UnsafeNumberError(f"Переполненное число в JSON: {raw}") from exc
        if not math.isfinite(value):
            raise _UnsafeNumberError(f"Неконечное число в JSON: {raw}")
        if decimal_value == decimal_value.to_integral_value() and abs(decimal_value) > MAX_JS_SAFE_INTEGER:
            raise _UnsafeNumberError(f"Число {raw} нельзя безопасно передать в JavaScript-клиент.")
        if Decimal(str(value)) != decimal_value:
            raise _UnsafeNumberError(
                f"Число {raw} нельзя точно передать без потери десятичных цифр."
            )
        return value

    def parse_constant(raw: str) -> Any:
        raise _UnsafeNumberError(f"Недопустимое неконечное число JSON: {raw}")

    return {"parse_int": parse_int, "parse_float": parse_float, "parse_constant": parse_constant}


def _exceeds_depth(value: Any) -> bool:
    if not isinstance(value, (dict, list)):
        return False
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        current, depth = stack.pop()
        if depth > MAX_JSON_DEPTH:
            return True
        children = current.values() if isinstance(current, dict) else current
        for child in children:
            if isinstance(child, (dict, list)):
                stack.append((child, depth + 1))
    return False


def contains_lone_surrogate(value: Any) -> bool:
    """True, если в строковых значениях или ключах есть одиночные суррогаты Unicode."""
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


def parse_node_text(text: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Строго разбирает точный текст узла T. Возвращает (объект или None, замечания)."""
    if not isinstance(text, str) or not text:
        return None, [_issue("text_empty", "Текст узла пуст.")]
    if len(text) > MAX_NODE_TEXT_CHARS:
        return None, [
            _issue(
                "text_too_large",
                f"Текст узла длиннее {MAX_NODE_TEXT_CHARS} символов.",
            )
        ]

    duplicates: list[str] = []
    seen_duplicates: set[str] = set()
    discarded_lone_surrogate = False

    def has_lone_surrogate_char(text: str) -> bool:
        return any(0xD800 <= ord(char) <= 0xDFFF for char in text)

    def pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        nonlocal discarded_lone_surrogate
        result: dict[str, Any] = {}
        seen: set[str] = set()
        for key, value in pairs:
            if isinstance(key, str) and has_lone_surrogate_char(key):
                # Ключ может быть вытеснен повторным ключом родителя и не попасть
                # в итоговое дерево, поэтому проверяем его до перезаписи.
                discarded_lone_surrogate = True
            if key in seen:
                if not discarded_lone_surrogate and contains_lone_surrogate(result[key]):
                    discarded_lone_surrogate = True
                if key not in seen_duplicates:
                    seen_duplicates.add(key)
                    duplicates.append(key)
            else:
                seen.add(key)
            result[key] = value
        return result

    try:
        value = json.loads(
            text,
            object_pairs_hook=pairs_hook,
            **_number_hooks(),
        )
    except _UnsafeNumberError as exc:
        return None, [_issue("text_unsafe_number", str(exc))]
    except json.JSONDecodeError as exc:
        return None, [
            _issue(
                "text_syntax",
                f"Некорректный JSON: {exc.msg} (строка {exc.lineno}, столбец {exc.colno}). "
                "Проверьте синтаксис.",
            )
        ]
    except RecursionError:
        return None, [
            _issue("text_syntax", "Некорректный JSON: слишком глубокая вложенность.")
        ]
    except (ValueError, TypeError):
        return None, [
            _issue("text_syntax", "Некорректный JSON: не удалось разобрать значение.")
        ]

    if discarded_lone_surrogate or contains_lone_surrogate(value):
        # Проверяем до диагностики дублей: имена ключей не должны попасть в ответ
        # с одиночным суррогатом (сериализация UTF-8 невозможна). Сюда же попадают
        # ключи вложенных объектов, вытесненных повторным ключом родителя.
        return None, [
            _issue(
                "text_lone_surrogate",
                "В тексте узла есть некорректные символы Unicode (одиночные суррогаты).",
            )
        ]
    if duplicates:
        names = sorted(set(duplicates))
        return value if isinstance(value, dict) else None, [
            _issue(
                "text_duplicate_keys",
                "В тексте узла повторяются ключи: " + ", ".join(names) + ".",
                details={"duplicate_keys": names},
            )
        ]
    if not isinstance(value, dict):
        return None, [_issue("text_not_object", "Нужен JSON-объект узла.")]
    if _exceeds_depth(value):
        return None, [
            _issue(
                "text_too_deep",
                f"Слишком глубокая вложенность JSON (лимит {MAX_JSON_DEPTH}).",
            )
        ]
    return value, []
