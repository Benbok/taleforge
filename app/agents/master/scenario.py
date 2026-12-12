"""AI master driver for group scenario rounds: decide and resolve."""

from __future__ import annotations

import asyncio
import copy
import logging
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

import jinja2
from jsonschema import Draft202012Validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.llm import LLM, LLMError, model_for
from app.core.campaigns import Conflict, get_viewer, master_seat
from app.core.scenario_game.context import build_scenario_context
from app.core.scenario_game.graph_v2 import (
    is_v2,
    v2_active_node,
    v2_authored_npc_blocks,
    v2_nodes_index,
    v2_opening_node,
)
from app.core.scenario_game.journal import (
    NAME_PROMPT,
    JournalBlock,
    journal_text,
    master_prompt,
    opening_fallback,
    present_npc_lines,
    scene_goal_prompt,
)
from app.core.scenario_game.resolution import (
    ResolutionError,
    accessible_location_ids,
    apply_intro_transition_v2,
    apply_resolution,
    apply_resolution_v2,
    party_owned_items,
    permitted_approach_effects,
    v2_approach_effects,
)
from app.core.scenario_game.session import (
    get_scenario_session,
    load_scenario_document,
    opening_guide,
    opening_narration,
)
from app.core.scenario_game.turns import (
    PHASE_DECIDING,
    PHASE_RESOLVING,
    apply_master_decision,
    current_round,
    finish_round_resolution,
)
from app.db.models import AgentConfig, Campaign, Character, ScenarioRound, ScenarioSession, User, now
from app.rules.universal.contracts import ABILITY_KEYS

log = logging.getLogger(__name__)
ToolResult = TypeVar("ToolResult")
MASTER_ATTEMPT_TIMEOUT = 30

_PROMPT_ENV = jinja2.Environment(
    loader=jinja2.FileSystemLoader(Path(__file__).resolve().parents[1] / "prompts"),
    autoescape=False,
    keep_trailing_newline=False,
)

SCENE_BLOCKS = {
    "type": "array",
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["role", "text"],
        "properties": {
            "role": {"type": "string", "enum": ["narration", "npc"]},
            "text": {"type": "string"},
            "speaker": {"type": "string"},
            "speaker_id": {"type": "string", "description": "ID говорящего NPC из локации, где происходит сцена."},
        },
    },
}

NPC_LINES = {
    "type": "array",
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["speaker", "text"],
        "properties": {"speaker": {"type": "string"}, "speaker_id": {"type": "string"}, "text": {"type": "string"}},
    },
}

SCENE_OBJECTIVE = {
    "type": "object",
    "description": "Ближайшая цель группы, обоснованная тем, что игроки увидели в этой сцене.",
    "required": ["quest_task_id", "text", "evidence"],
    "additionalProperties": False,
    "properties": {
        "text": {"type": "string", "minLength": 12, "maxLength": 150},
        "evidence": {"type": "string", "minLength": 12, "maxLength": 180},
        "quest_task_id": {"type": ["string", "null"], "description": "ID задачи основного квеста после этого хода."},
    },
}

OPENING_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_scenario_opening",
        "description": "Распределить авторский текст вступления по ролям без переписывания.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["blocks"],
            "properties": {
                "blocks": {
                    **SCENE_BLOCKS,
                    "items": {
                        **SCENE_BLOCKS["items"],
                        "properties": {
                            **SCENE_BLOCKS["items"]["properties"],
                            "role": {"type": "string", "enum": ["narration", "npc", "master"]},
                        },
                    },
                },
            },
        },
    },
}

DECIDE_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_scenario_decision",
            "description": "Зафиксировать решение по действию из заявки, сохранив выбранный игроком способ.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["kind", "action_summary"],
            "properties": {
                "kind": {"type": "string", "enum": ["impossible", "obvious", "check", "dialogue"]},
                "approach_id": {
                    "type": ["string", "null"],
                    "description": "ID способа, который игрок действительно выбрал. Для свободного действия — null.",
                },
                "dialogue_npc_id": {"type": ["string", "null"], "description": "Адресат обычного вопроса или реплики."},
                "action_summary": {"type": "string", "minLength": 1},
                "actor_character_id": {"type": ["string", "null"]},
                "trait": {"type": ["string", "null"], "enum": [*ABILITY_KEYS, None]},
                "difficulty": {"type": ["integer", "null"]},
                "risk": {"type": ["string", "null"]},
                "narration": {"type": ["string", "null"]},
                "move_to_location_id": {"type": ["string", "null"]},
            },
        },
    },
}

RESOLVE_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_scenario_resolution",
        "description": "Применить допустимые последствия и вернуть короткий ответ мастера.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["outcome_text"],
            "properties": {
                "move_to_location_id": {"type": ["string", "null"]},
                "used_items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["item_id"],
                        "properties": {
                            "item_id": {"type": "string"},
                            "transfer_to_character_id": {"type": ["string", "null"]},
                        },
                    },
                },
                "introduce_npc": {
                    "type": ["object", "null"],
                    "additionalProperties": False,
                    "required": ["id", "title", "location_id"],
                    "properties": {
                        "id": {"type": "string"},
                        "title": {"type": "string"},
                        "description": {"type": "string"},
                        "location_id": {"type": "string"},
                    },
                },
                "effects": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["kind", "target_id"],
                        "properties": {
                            "kind": {
                                "type": "string",
                                "enum": ["reveal_clue", "open_passage", "give_item", "change_npc_attitude"],
                            },
                            "target_id": {"type": "string"},
                            "delta": {"type": "integer"},
                        },
                    },
                },
                "npc_lines": NPC_LINES,
                "outcome_text": {"type": "string", "minLength": 1},
                "scene": SCENE_BLOCKS,
                "scene_objective": SCENE_OBJECTIVE,
            },
        },
    },
}

DECIDE_V2_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_scenario_decision_v2",
        "description": "Отделить уточнение в текущей сцене от заявки на действие и выбрать способ действия.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["action_summary"],
            "properties": {
                "kind": {"type": "string", "enum": ["action", "clarification"]},
                "approach_id": {"type": "string", "minLength": 1},
                "dialogue_npc_id": {"type": "string", "minLength": 1},
                "action_summary": {"type": "string", "minLength": 1},
                "risk": {"type": ["string", "null"]},
                "narration": {"type": ["string", "null"]},
                "move_to_location_id": {"type": ["string", "null"]},
            },
        },
    },
}

CLARIFICATION_V2_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_scenario_clarification_v2",
        "description": "Ответить на вопрос о текущей сцене.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["text"],
            "properties": {"text": {"type": "string", "minLength": 1}},
        },
    },
}

RESOLVE_V2_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_scenario_resolution_v2",
        "description": "Оформить итог хода и вступление в следующий узел графа v2.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["outcome_text"],
            "properties": {
                "npc_lines": NPC_LINES,
                "outcome_text": {"type": "string", "minLength": 1},
                "outcome_npc_lines": NPC_LINES,
                "scene": SCENE_BLOCKS,
            },
        },
    },
}

INTRO_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_scenario_intro",
        "description": "Вплести название команды и созданных героев в завязку без бросков и изменений мира.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["intro_text"],
            "properties": {
                "npc_lines": NPC_LINES,
                "intro_text": {"type": "string", "minLength": 1},
                "scene": SCENE_BLOCKS,
                "scene_objective": SCENE_OBJECTIVE,
            },
        },
    },
}


class ScenarioMasterError(Exception):
    """Raised when the AI master reply is invalid or interrupted; leaves phase recoverable."""


def _render_prompt(template_name: str, **kwargs: Any) -> str:
    return _PROMPT_ENV.get_template(template_name).render(**kwargs).strip()


async def _master_llm_params(session: AsyncSession, campaign: Campaign) -> tuple[str, float, str | None]:
    seat = master_seat(campaign)
    agent = await session.get(AgentConfig, seat.agent_config_id) if seat.agent_config_id else None
    if agent is None or agent.provider == "env":
        return model_for(), (agent.temperature if agent else 0.7), None
    resolved = model_for(agent.provider, agent.model or None)
    api_base = (agent.settings or {}).get("api_base")
    return resolved, float(agent.temperature), api_base


def _scene_blocks(value: Any, *, opening: bool = False) -> list[JournalBlock]:
    if not isinstance(value, list):
        return []
    blocks: list[JournalBlock] = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            return []
        text = item["text"].strip()
        role = item.get("role")
        if not text:
            return []
        if role == "narration":
            blocks.append({"role": "narration", "text": text})
        elif role == "npc":
            block: JournalBlock = {"role": "npc", "text": text}
            if isinstance(speaker := item.get("speaker"), str) and speaker.strip():
                block["speaker"] = speaker.strip()
            if isinstance(speaker_id := item.get("speaker_id"), str) and speaker_id.strip():
                block["speaker_id"] = speaker_id.strip()
            if block.get("speaker") or block.get("speaker_id"):
                blocks.append(block)
        elif role == "master" and opening:
            blocks.append({"role": "master", "text": text})
        else:
            return []
    return blocks


async def prepare_scenario_opening(maker, campaign_id: str, user: User, llm: LLM) -> list[JournalBlock] | None:
    """Форматирует вступление до запуска таймера и без открытой транзакции во время запроса к модели."""
    from app.core.chat import has_ready_player_hero

    async with maker() as db:
        viewer = await get_viewer(db, user, campaign_id)
        scenario = await get_scenario_session(db, campaign_id)
        if not viewer.can_control_session or scenario is None or scenario.status != "lobby":
            return None
        if not await has_ready_player_hero(db, campaign_id):
            return None
        document = await load_scenario_document(db, scenario)
        source = opening_narration(document)
        guide = opening_guide(document)
        v2_npc_blocks = (
            v2_authored_npc_blocks(v2_opening_node(document), document, scenario.state or {})
            if is_v2(document)
            else []
        )
        model, _, api_base = await _master_llm_params(db, viewer.campaign)

    prompt = _render_prompt("scenario_opening.j2", source=source, guide=guide)
    try:
        async with asyncio.timeout(12):
            reply = await llm.complete(
                [{"role": "user", "content": prompt}],
                model=model, tools=[OPENING_TOOL], tool_choice="required",
                temperature=0, api_base=api_base, thinking=False,
            )
    except (LLMError, TimeoutError):
        blocks = opening_fallback(source, guide)
        if v2_npc_blocks:
            prompt_block = blocks[-1] if blocks and blocks[-1].get("role") == "master" else None
            body_blocks = blocks[:-1] if prompt_block else blocks
            blocks = [*body_blocks, *v2_npc_blocks, *([prompt_block] if prompt_block else [])]
        return blocks

    call = next((tc for tc in reply.tool_calls if tc.name == "submit_scenario_opening"), None)
    blocks = _scene_blocks(call.arguments.get("blocks"), opening=True) if call else []
    # Модель может делить текст и подписывать говорящего, сохраняя авторские слова и их порядок.
    if not blocks or re.sub(r"\s+", "", "".join(b["text"] for b in blocks)) != re.sub(r"\s+", "", source):
        blocks = opening_fallback(source, guide)
    invitation = next((b for b in reversed(blocks) if b["role"] == "master"), None)
    if v2_npc_blocks and not any(b.get("role") == "npc" for b in blocks):
        idx = blocks.index(invitation) if invitation else len(blocks)
        blocks = [*blocks[:idx], *v2_npc_blocks, *blocks[idx:]]
    if invitation:
        invitation["action"] = "name"
    else:
        blocks.append(master_prompt(NAME_PROMPT, "name"))
    return blocks


def _validate_decision_args(
    args: dict[str, Any],
    document: dict[str, Any],
    scenario: ScenarioSession,
    round_row: ScenarioRound,
    context: dict[str, Any],
) -> dict[str, Any]:
    kind = args.get("kind")
    if kind not in ("impossible", "obvious", "check", "dialogue"):
        raise ScenarioMasterError(f"неизвестный тип решения: {kind!r}")

    action_summary = str(args.get("action_summary") or "").strip()
    if not action_summary:
        raise ScenarioMasterError("решение мастера не содержит описания действия")

    if kind == "dialogue":
        if args.get("approach_id") or args.get("move_to_location_id"):
            raise ScenarioMasterError("обычный разговор не меняет локацию и не запускает сценарный способ")
        npc = next(
            (npc for location in context["accessible_locations"] if location["is_current"]
             for npc in location["npcs"] if npc["id"] == args.get("dialogue_npc_id")),
            None,
        )
        if npc is None:
            raise ScenarioMasterError("для разговора укажи dialogue_npc_id присутствующего в этой локации NPC")
        return {
            "kind": "obvious", "approach_id": None, "action_summary": action_summary,
            "dialogue_npc_id": npc["id"], "dialogue_npc_title": npc["title"],
        }

    approach_id = args.get("approach_id") or None
    approaches = {a["id"]: a for a in context["situation"]["approaches"]}
    if approach_id is not None and (not isinstance(approach_id, str) or approach_id not in approaches):
        raise ScenarioMasterError(f"неизвестный способ действия «{approach_id}»")
    authored_check = approaches[approach_id].get("check") if approach_id else None

    narration = str(args.get("narration") or "").strip()
    if kind == "impossible":
        if not narration:
            raise ScenarioMasterError("невыполнимая заявка требует краткого объяснения")
        return {
            "kind": "impossible",
            "approach_id": None,
            "action_summary": action_summary,
            "narration": narration,
        }

    move_to = args.get("move_to_location_id") or None
    if move_to is not None and not isinstance(move_to, str):
        raise ScenarioMasterError("локацию нужно указать по её идентификатору")
    try:
        permitted_approach_effects(
            document, scenario.state, approach_id=approach_id, success=True, move_to_location_id=move_to,
        )
    except ResolutionError as exc:
        raise ScenarioMasterError(str(exc)) from exc
    if kind == "obvious":
        if authored_check:
            raise ScenarioMasterError(f"способ «{approach_id}» требует броска")
        # Dry-run location validity if obvious move is requested.
        if move_to is not None:
            try:
                apply_resolution(
                    document,
                    scenario.state,
                    winning_card={"text": round_row.selected_text},
                    approach_id=approach_id,
                    success=True,
                    move_to_location_id=move_to,
                    summary=action_summary,
                    round_number=round_row.round_number,
                )
            except ResolutionError as exc:
                raise ScenarioMasterError(str(exc)) from exc
        return {
            "kind": "obvious",
            "approach_id": approach_id,
            "action_summary": action_summary,
            "move_to_location_id": move_to,
            "narration": narration or None,
        }

    # kind == "check"
    trait = args.get("trait")
    difficulty = args.get("difficulty")
    if trait not in ABILITY_KEYS:
        raise ScenarioMasterError(f"недопустимая характеристика проверки: {trait!r}")
    if type(difficulty) is not int or not (1 <= difficulty <= 40):
        raise ScenarioMasterError(f"сложность проверки вне диапазона 1..40: {difficulty!r}")

    if approach_id and not authored_check:
        raise ScenarioMasterError(
            f"способ «{approach_id}» задан без броска. "
            "Если игрок выбрал другое рискованное действие, верни проверку этого действия с approach_id: null."
        )

    if authored_check:
        if trait != authored_check["trait"]:
            raise ScenarioMasterError(
                f"способ «{approach_id}» требует характеристику «{authored_check['trait']}». "
                "Сверь способ с заявкой: если игрок выбрал другое действие, верни проверку этого действия "
                "с подходящей характеристикой и approach_id: null. Сохрани тактику игрока."
            )
        if not (authored_check["min_difficulty"] <= difficulty <= authored_check["max_difficulty"]):
            raise ScenarioMasterError(
                f"сложность {difficulty} вне границ способа «{approach_id}» "
                f"({authored_check['min_difficulty']}..{authored_check['max_difficulty']})"
            )

    heroes = context["party"]["heroes"]
    actor_id = context["winning_proposal"].get("character_id")
    if not actor_id or not any(hero["character_id"] == actor_id for hero in heroes):
        raise ScenarioMasterError("для проверки нужен герой автора победившей заявки")
    if args.get("actor_character_id") not in (None, actor_id):
        raise ScenarioMasterError("проверку проходит герой автора победившей заявки")

    actor_name = next((h["name"] for h in heroes if h.get("character_id") == actor_id), None)
    risk = str(args.get("risk") or "").strip() or "Потеря времени и осложнение положения."

    return {
        "kind": "check",
        "approach_id": approach_id,
        "action_summary": action_summary,
        "actor_character_id": actor_id,
        "actor_name": actor_name,
        "trait": trait,
        "difficulty": difficulty,
        "risk": risk,
        "narration": narration or None,
        "move_to_location_id": move_to,
    }


def _validate_decision_args_v2(
    args: dict[str, Any],
    document: dict[str, Any],
    scenario: ScenarioSession,
    round_row: ScenarioRound,
    context: dict[str, Any],
) -> dict[str, Any]:
    approach_id = str(args.get("approach_id") or "").strip()
    action_summary = str(args.get("action_summary") or "").strip()
    if not action_summary:
        raise ScenarioMasterError("решение мастера v2 требует action_summary")

    narration = str(args.get("narration") or "").strip()
    move_to = args.get("move_to_location_id") or None
    if move_to is not None and not isinstance(move_to, str):
        raise ScenarioMasterError("локацию нужно указать по её идентификатору")

    _, node = v2_active_node(document, scenario.state or {})
    if node is None or node.get("kind") != "scene":
        raise ScenarioMasterError("активный узел не является игровой сценой")

    npc_id = args.get("dialogue_npc_id")
    if args.get("kind") == "clarification":
        if approach_id or move_to:
            raise ScenarioMasterError("для уточнения оставь только action_summary и, при обращении к NPC, dialogue_npc_id")
        if npc_id and not _current_npc(context, npc_id):
            raise ScenarioMasterError("для диалога укажи присутствующего в текущей сцене NPC")
        return {"kind": "clarification", "action_summary": action_summary, "dialogue_npc_id": npc_id}

    if not approach_id or npc_id:
        raise ScenarioMasterError("для заявки на действие укажи approach_id без dialogue_npc_id")

    if approach_id == "$unmatched":
        try:
            v2_approach_effects(document, scenario.state, approach_id="$unmatched", success=False)
        except ResolutionError as exc:
            raise ScenarioMasterError(str(exc)) from exc
        return {
            "kind": "obvious",
            "approach_id": "$unmatched",
            "action_summary": action_summary,
            "narration": narration or None,
            "v2_outcome": "failure",
        }

    if move_to and move_to not in accessible_location_ids(document, scenario.state):
        raise ScenarioMasterError(f"нет открытого прохода в локацию «{move_to}»")

    check_cfg: dict[str, Any] | None = None
    if approach_id == "$improvised":
        fallback = node.get("fallback")
        if fallback is None:
            raise ScenarioMasterError(f"в узле «{node['id']}» нет резервной проверки ($improvised)")
        check_cfg = fallback["check"]
    else:
        try:
            v2_approach_effects(
                document,
                scenario.state,
                approach_id=approach_id,
                success=True,
                move_to_location_id=move_to,
            )
        except ResolutionError as exc:
            raise ScenarioMasterError(str(exc)) from exc
        approach = next((a for a in node.get("approaches") or [] if a["id"] == approach_id), None)
        if approach is None:
            raise ScenarioMasterError(f"неизвестный способ «{approach_id}»")
        check_cfg = approach.get("check")

    if move_to:
        try:
            for success in (True, False) if check_cfg else (True,):
                apply_resolution_v2(
                    document, scenario.state, approach_id=approach_id, success=success,
                    move_to_location_id=move_to,
                )
        except ResolutionError as exc:
            raise ScenarioMasterError(str(exc)) from exc

    if check_cfg is None:
        return {
            "kind": "obvious",
            "approach_id": approach_id,
            "action_summary": action_summary,
            "move_to_location_id": move_to,
            "narration": narration or None,
        }

    heroes = context["party"]["heroes"]
    actor_id = context["winning_proposal"].get("character_id")
    if not actor_id or not any(hero["character_id"] == actor_id for hero in heroes):
        raise ScenarioMasterError("для проверки нужен герой автора победившей заявки")
    actor_name = next((h["name"] for h in heroes if h.get("character_id") == actor_id), None)
    risk = str(args.get("risk") or "").strip() or "Осложнение обстановки в следующем узле."

    return {
        "kind": "check",
        "approach_id": approach_id,
        "action_summary": action_summary,
        "actor_character_id": actor_id,
        "actor_name": actor_name,
        "trait": check_cfg["trait"],
        "difficulty": int(check_cfg["difficulty"]),
        "risk": risk,
        "narration": narration or None,
        "move_to_location_id": move_to,
    }


async def _request_validated_master_tool(
    llm: LLM,
    prompt: str,
    tool: dict[str, Any],
    validate: Callable[[dict[str, Any]], ToolResult],
    *,
    model: str,
    temperature: float,
    api_base: str | None,
) -> ToolResult:
    tool_name = tool["function"]["name"]
    schema = tool["function"]["parameters"]
    validator = Draft202012Validator(schema)
    messages = [{"role": "user", "content": prompt}]
    try:
        for attempt in range(2):
            try:
                async with asyncio.timeout(MASTER_ATTEMPT_TIMEOUT):
                    reply = await llm.complete(
                        messages, model=model, tools=[tool], tool_choice="required",
                        temperature=temperature, api_base=api_base,
                    )
                call = next((tc for tc in reply.tool_calls if tc.name == tool_name), None)
                if call is None or not isinstance(call.arguments, dict) or "__invalid_json__" in call.arguments:
                    raise ScenarioMasterError(f"требуется корректный вызов {tool_name}")
                # Ignore older presentation fields such as next_prompt.
                args = {name: value for name, value in call.arguments.items() if name in schema["properties"]}
                # A malformed scene objective must not discard an otherwise valid resolution.
                errors = (
                    error for error in validator.iter_errors(args)
                    if error.validator != "additionalProperties" and list(error.path)[:1] != ["scene_objective"]
                )
                if error := next(errors, None):
                    raise ScenarioMasterError(f"{error.json_path}: {error.message[:200]}")
                return validate(args)
            except (ScenarioMasterError, ResolutionError, LLMError, TimeoutError) as exc:
                if attempt == 1:
                    raise
                if isinstance(exc, (ScenarioMasterError, ResolutionError)):
                    messages.append({
                        "role": "user",
                        "content": (
                            f"Сервер отклонил ответ: {exc}. Исправь ответ с учётом состояния сцены. Вызови {tool_name}."
                        ),
                    })
    except (ResolutionError, LLMError, TimeoutError) as exc:
        raise ScenarioMasterError(str(exc) or type(exc).__name__) from exc
    raise AssertionError("unreachable master attempt")


def _npc_blocks(npc_lines: Any) -> list[JournalBlock]:
    blocks: list[JournalBlock] = []
    for npc_line in npc_lines or []:
        speaker = str(npc_line.get("speaker") or "").strip()
        speaker_id = str(npc_line.get("speaker_id") or "").strip()
        text = str(npc_line.get("text") or "").strip()
        if (speaker or speaker_id) and text:
            quote = text if text.startswith("«") and text.endswith("»") else f"«{text}»"
            block: JournalBlock = {"role": "npc", "speaker": speaker, "text": quote}
            if speaker_id:
                block["speaker_id"] = speaker_id
            blocks.append(block)
    return blocks


def _current_npc(context: dict[str, Any], npc_id: str | None) -> dict[str, Any] | None:
    return next(
        (npc for location in context.get("accessible_locations", []) if location["is_current"]
         for npc in location["npcs"] if npc["id"] == npc_id),
        None,
    )


def _resolution_journal(
    args: dict[str, Any],
    *,
    document: dict[str, Any],
    state: dict[str, Any],
    previous_state: dict[str, Any],
    ending_id: str | None,
    dialogue_npc_id: str | None = None,
) -> list[JournalBlock]:
    scene = _scene_blocks(args.get("scene"))
    blocks = present_npc_lines(scene or _npc_blocks(args.get("npc_lines")), document, state)
    if dialogue_npc_id:
        blocks = [block for block in blocks if block["role"] != "npc" or block.get("speaker_id") == dialogue_npc_id]
    if not scene or not blocks:
        if outcome_text := str(args.get("outcome_text") or "").strip():
            blocks.append({"role": "narration", "text": outcome_text})
    if ending_id:
        ending = next((e for e in document["adventure"]["endings"] if e["id"] == ending_id), None)
        if ending:
            blocks.append({"role": "narration", "text": f"{ending['title']}. {ending['description']}"})
    else:
        blocks.append(scene_goal_prompt(
            document, state, blocks, args.get("scene_objective"), previous_state=previous_state,
        ))
    return blocks


def _intro_journal(args: dict[str, Any], intro_text: str, document: dict, state: dict) -> list[JournalBlock]:
    scene = _scene_blocks(args.get("scene"))
    blocks = present_npc_lines(scene or _npc_blocks(args.get("npc_lines")), document, state)
    if not scene or not blocks:
        blocks.append({"role": "narration", "text": intro_text})
    blocks.append(scene_goal_prompt(document, state, blocks, args.get("scene_objective")))
    return blocks


async def _recent_scene_outcomes(db: AsyncSession, round_row: ScenarioRound) -> list[str]:
    narration = ScenarioRound.resolution["narration"].as_string()
    scenes = await db.scalars(
        select(narration).where(
            ScenarioRound.session_id == round_row.session_id,
            ScenarioRound.round_number < round_row.round_number,
            narration.is_not(None),
        ).order_by(ScenarioRound.round_number.desc()).limit(2)
    )
    return [text[-1500:] for text in reversed(scenes.all())]


def _observe_nearby(context: dict, obstacle: str | None = None) -> str:
    location = context["party"]["current_location"] or {}
    return " ".join(filter(None, (
        obstacle, "Вы осматриваете место, где собирались действовать.", location.get("description"),
    )))


async def _finish_nearby_observation(
    maker, campaign_id: str, round_number: int, phase: str, document: dict, state: dict, context: dict,
    now_fn: Callable[[], Any], *, decision: dict | None = None,
) -> tuple[ScenarioSession | None, ScenarioRound | None]:
    summary = _observe_nearby(context, decision.get("narration") if decision else None)
    journal = [{"role": "narration", "text": summary}]
    journal.append(scene_goal_prompt(document, state, journal, None))
    async with maker() as db:
        try:
            scenario, next_round, _ = await finish_round_resolution(
                db, campaign_id, round_number, expected_phase=phase, consume_turn=False,
                resolution_data={"kind": "alternative", "summary": summary, "narration": journal_text(journal)},
                journal=journal, decision_patch=decision, now_fn=now_fn,
            )
        except Conflict:
            await db.rollback()
            return None, None
        await db.commit()
        return scenario, next_round


def _saved_outcome_options(document, state, context, decision, roll, permitted):
    """Yield the nearest outcomes supported by the recorded decision and authored rules."""
    kind = decision.get("kind")
    if kind not in ("obvious", "check") or (kind == "check" and not roll):
        return
    if speaker := decision.get("dialogue_npc_title"):
        yield {
            "outcome_text": f"{speaker} выслушивает вас.",
            "npc_lines": [{
                "speaker": speaker, "speaker_id": decision["dialogue_npc_id"],
                "text": "Я вас услышал. Пока мне нечего добавить.",
            }],
        }
        return

    move_to = decision.get("move_to_location_id")
    destination = next((loc["title"] for loc in document["world"]["locations"] if loc["id"] == move_to), None)
    arrived = f"Отряд переходит в «{destination}»." if destination and move_to != state.get("location_id") else ""
    for effect in permitted:
        target = effect["target_id"]
        operation = effect["kind"]
        applied = {"kind": operation, "target_id": target}
        if operation == "open_passage" and not state.get("passages", {}).get(target, {}).get("open"):
            passage = next(p["title"] for p in document["world"]["passages"] if p["id"] == target)
            result = f"Открывается проход «{passage}»."
        elif operation == "reveal_clue" and target not in state.get("revealed_clue_ids", []):
            clue = next(c for c in document["adventure"]["clues"] if c["id"] == target)
            result = f"Вы замечаете улику «{clue['title']}». {clue['description']}"
        elif operation == "give_item" and target not in party_owned_items(state):
            if target in state.get("consumed_item_ids", []):
                continue
            item = next(i["title"] for i in document["world"]["items"] if i["id"] == target)
            result = f"Отряд получает предмет «{item}»."
        elif operation == "change_npc_attitude" and target in state.get("npcs", {}):
            delta = min(max(0, effect["min_delta"]), effect["max_delta"])
            if not delta:
                continue
            npc = next(n["title"] for n in document["world"]["npcs"] if n["id"] == target)
            applied["delta"] = delta
            result = f"{npc} относится к вам {'теплее' if delta > 0 else 'настороженнее'}."
        else:
            continue
        yield {"outcome_text": " ".join(filter(None, (result, arrived))), "effects": [applied]}

    if arrived or roll:
        obstacle = "Ваша попытка не приводит к ожидаемому результату." if roll and not roll.get("success") else None
        summary = " ".join(filter(None, (obstacle, arrived))) if arrived else _observe_nearby(context, obstacle)
        yield {"outcome_text": summary}


async def decide_scenario_round(
    maker: async_sessionmaker[AsyncSession],
    campaign_id: str,
    llm: LLM,
    *,
    now_fn: Callable[[], Any] = now,
) -> ScenarioRound | None:
    """Validate the master's decision before committing it or requesting a roll."""
    async with maker() as db:
        scenario = await get_scenario_session(db, campaign_id)
        if scenario is None or scenario.status != "active":
            return None
        round_row = await current_round(db, scenario.id, scenario.current_round_number)
        if round_row is None or round_row.phase != PHASE_DECIDING:
            return None
        campaign = await db.get(Campaign, campaign_id)
        document = await load_scenario_document(db, scenario)
        chars = list((await db.scalars(select(Character).where(Character.campaign_id == campaign_id))).all())
        context = build_scenario_context(document, scenario, round_row, chars)
        context["recent_scenes"] = await _recent_scene_outcomes(db, round_row)
        model, temperature, api_base = await _master_llm_params(db, campaign)
        round_number = round_row.round_number
        snapshot_state = copy.deepcopy(scenario.state)
        snapshot_round = ScenarioRound(
            id=round_row.id,
            session_id=round_row.session_id,
            round_number=round_row.round_number,
            phase=round_row.phase,
            participants=copy.deepcopy(round_row.participants),
            cards=copy.deepcopy(round_row.cards),
            selected_card_id=round_row.selected_card_id,
            selected_user_id=round_row.selected_user_id,
            selected_seat_id=round_row.selected_seat_id,
            selected_text=round_row.selected_text,
        )
        snapshot_scenario = ScenarioSession(
            id=scenario.id,
            campaign_id=scenario.campaign_id,
            project_id=scenario.project_id,
            draft_id=scenario.draft_id,
            draft_revision=scenario.draft_revision,
            turn_limit=scenario.turn_limit,
            turns_played=scenario.turns_played,
            state=snapshot_state,
        )

    if is_v2(document):
        prompt = _render_prompt("scenario_decide_v2.j2", context=context)
        decision = await _request_validated_master_tool(
            llm,
            prompt,
            DECIDE_V2_TOOL,
            lambda args: _validate_decision_args_v2(args, document, snapshot_scenario, snapshot_round, context),
            model=model,
            temperature=temperature,
            api_base=api_base,
        )
        async with maker() as db:
            next_or_updated, _ = await apply_master_decision(db, campaign_id, round_number, decision, now_fn=now_fn)
            await db.commit()
            return next_or_updated

    prompt = _render_prompt("scenario_decide.j2", context=context)
    try:
        decision = await _request_validated_master_tool(
            llm, prompt, DECIDE_TOOL,
            lambda args: _validate_decision_args(args, document, snapshot_scenario, snapshot_round, context),
            model=model, temperature=temperature, api_base=api_base,
        )
    except ScenarioMasterError as exc:
        log.warning("сценарий %s, окно %s: запасное действие при выборе: %s", campaign_id, round_number, exc)
        decision = None

    if decision is None or decision["kind"] == "impossible":
        _, next_round = await _finish_nearby_observation(
            maker, campaign_id, round_number, PHASE_DECIDING, document, snapshot_state, context, now_fn,
            decision=decision,
        )
        return next_round

    async with maker() as db:
        next_or_updated, _ = await apply_master_decision(db, campaign_id, round_number, decision, now_fn=now_fn)
        await db.commit()
        return next_or_updated


async def _resolve_v2_clarification(
    maker, campaign_id: str, round_number: int, context: dict, decision: dict,
    llm: LLM, *, model: str, temperature: float, api_base: str | None, now_fn: Callable[[], Any],
) -> tuple[ScenarioSession | None, ScenarioRound | None]:
    npc_id = decision.get("dialogue_npc_id")
    npc = _current_npc(context, npc_id)
    if npc_id and npc is None:
        text = "В этой сцене некому ответить на этот вопрос."
    else:
        situation = context["situation"]
        location = next((loc for loc in context["accessible_locations"] if loc["is_current"]), {})
        prompt = _render_prompt(
            "scenario_clarification_v2.j2",
            question=context["winning_proposal"]["text"],
            location=location.get("title", "Текущая сцена"),
            description=location.get("description", ""),
            features=location.get("features", []),
            objects=location.get("objects", []),
            facts=[fact for fact in situation["existing_facts"] if fact["visibility"] == "public"],
            clues=situation["revealed_clues"],
            recent_scenes=context["recent_scenes"],
            npc_title=npc["title"] if npc else None,
            npc_role=npc["role"] if npc else None,
        )

        def validate_reply(args: dict[str, Any]) -> str:
            text = args["text"].strip()
            if not text:
                raise ScenarioMasterError("ответ на уточнение должен содержать текст")
            return text

        try:
            text = await _request_validated_master_tool(
                llm, prompt, CLARIFICATION_V2_TOOL, validate_reply,
                model=model, temperature=temperature, api_base=api_base,
            )
        except ScenarioMasterError as exc:
            log.warning("сценарий %s, окно %s: ответ на уточнение недоступен: %s", campaign_id, round_number, exc)
            text = "Я ничего больше не могу сказать об этом." if npc else "Пока об этом ничего больше не известно."

    if npc:
        blocks = _npc_blocks([{"speaker": npc["title"], "speaker_id": npc["id"], "text": text}])
    else:
        blocks = [{"role": "narration", "text": text}]
    async with maker() as db:
        try:
            scenario, next_round, _ = await finish_round_resolution(
                db, campaign_id, round_number, consume_turn=False, journal=blocks,
                resolution_data={"kind": "clarification", "summary": text, "narration": journal_text(blocks)},
                now_fn=now_fn,
            )
        except Conflict:
            await db.rollback()
            return None, None
        await db.commit()
        return scenario, next_round


async def resolve_scenario_round(
    maker: async_sessionmaker[AsyncSession],
    campaign_id: str,
    llm: LLM,
    *,
    now_fn: Callable[[], Any] = now,
) -> tuple[ScenarioSession | None, ScenarioRound | None]:
    """Run the resolving phase for ``campaign_id`` using the saved decision and saved roll result."""
    async with maker() as db:
        scenario = await get_scenario_session(db, campaign_id)
        if scenario is None or scenario.status != "active":
            return None, None
        round_row = await current_round(db, scenario.id, scenario.current_round_number)
        if round_row is None or round_row.phase != PHASE_RESOLVING:
            return None, None
        campaign = await db.get(Campaign, campaign_id)
        document = await load_scenario_document(db, scenario)
        chars = list((await db.scalars(select(Character).where(Character.campaign_id == campaign_id))).all())
        context = build_scenario_context(document, scenario, round_row, chars)
        context["recent_scenes"] = await _recent_scene_outcomes(db, round_row)
        model, temperature, api_base = await _master_llm_params(db, campaign)
        round_number = round_row.round_number
        decision = copy.deepcopy(round_row.decision or {})
        roll_result = copy.deepcopy(round_row.roll_result)
        success = True if decision.get("kind") == "obvious" else bool((roll_result or {}).get("success", False))
        winning_card = next(
            (c for c in (round_row.cards or []) if c["card_id"] == round_row.selected_card_id),
            {"text": round_row.selected_text},
        )
        base_state = copy.deepcopy(scenario.state)

    dialogue_npc_id = decision.get("dialogue_npc_id")

    if is_v2(document):
        if decision.get("kind") == "clarification":
            return await _resolve_v2_clarification(
                maker, campaign_id, round_number, context, decision, llm,
                model=model, temperature=temperature, api_base=api_base, now_fn=now_fn,
            )

        approach_id = str(decision.get("approach_id") or "$unmatched")
        if approach_id == "$unmatched" or decision.get("v2_outcome") == "failure":
            v2_success = False
        elif decision.get("kind") == "obvious":
            v2_success = True
        else:
            v2_success = bool((roll_result or {}).get("success", False))

        _, cur_node = v2_active_node(document, base_state)
        move_to = decision.get("move_to_location_id")
        if move_to and move_to not in accessible_location_ids(document, base_state):
            # Older decisions could save a move to a closed or unknown location.
            move_to = None
        new_state, outcome_meta = apply_resolution_v2(
            document,
            base_state,
            winning_card=winning_card,
            approach_id=approach_id,
            success=v2_success,
            move_to_location_id=move_to,
            summary=str(decision.get("action_summary") or "").strip(),
            round_number=round_number,
        )
        next_turn, next_node = v2_nodes_index(document)[outcome_meta["transitioned_to"]]
        next_npc_lines = (
            v2_authored_npc_blocks(next_node, document, new_state) if next_node.get("kind") == "scene" else []
        )
        unmatched_desc = ((cur_node or {}).get("unmatched") or {}).get("description", "")
        prompt = _render_prompt(
            "scenario_result_v2.j2",
            context=context,
            decision=decision,
            roll_result=roll_result,
            applied_effects=outcome_meta["applied_effects"],
            next_node=next_node,
            next_turn=next_turn,
            next_npc_lines=next_npc_lines,
            unmatched_description=unmatched_desc,
        )

        def validate_v2(args: dict[str, Any]) -> dict[str, Any]:
            if not str(args.get("outcome_text") or "").strip():
                raise ScenarioMasterError("итог требует непустого outcome_text")
            return args

        alternate = False
        try:
            args = await _request_validated_master_tool(
                llm, prompt, RESOLVE_V2_TOOL, validate_v2, model=model, temperature=temperature, api_base=api_base,
            )
        except ScenarioMasterError as exc:
            log.warning("сценарий %s, окно %s: использован авторский итог v2: %s", campaign_id, round_number, exc)
            alternate = True
            if approach_id == "$unmatched" and unmatched_desc:
                fallback_outcome = unmatched_desc
            elif roll_result:
                fallback_outcome = (
                    f"{decision.get('action_summary') or 'Попытка'}: "
                    f"{'успех' if v2_success else 'провал'}."
                )
            else:
                fallback_outcome = f"{decision.get('action_summary') or 'Действие выполнено'}."
            args = {"outcome_text": fallback_outcome}

        outcome_text = str(args.get("outcome_text") or "").strip()
        outcome_block: JournalBlock = {"role": "narration", "text": outcome_text}
        blocks = [outcome_block, *present_npc_lines(_npc_blocks(args.get("outcome_npc_lines")), document, base_state)]
        if outcome_meta.get("ending_id"):
            blocks.append({
                "role": "narration",
                "text": f"{next_node['title']}. {next_node['description']}",
            })
        else:
            scene = present_npc_lines(_scene_blocks(args.get("scene")), document, new_state)
            if scene and scene[0] == outcome_block:
                scene = scene[1:]
            if not scene:
                scene = [{"role": "narration", "text": next_node["description"]}]
                scene.extend(present_npc_lines(_npc_blocks(args.get("npc_lines")), document, new_state))
            if not any(block["role"] == "npc" for block in scene):
                scene.extend(next_npc_lines)
            blocks.extend(scene)
            blocks.append(scene_goal_prompt(document, new_state, blocks, None, previous_state=base_state))

        new_history = list(new_state.get("history") or [])
        if new_history:
            new_history[-1]["summary"] = outcome_text
            new_state["history"] = new_history

        async with maker() as db:
            try:
                sc, next_r, _ = await finish_round_resolution(
                    db,
                    campaign_id,
                    round_number,
                    state_patch=new_state,
                    resolution_data={
                        **outcome_meta,
                        **({"kind": "alternative"} if alternate else {}),
                        "summary": outcome_text,
                        "narration": journal_text(blocks),
                    },
                    journal=blocks,
                    ending_id=outcome_meta.get("ending_id"),
                    consume_turn=True,
                    now_fn=now_fn,
                )
                await db.commit()
                return sc, next_r
            except Conflict:
                await db.rollback()
                return None, None

    def validate(args: dict[str, Any]) -> tuple[dict, dict, dict]:
        if not args["outcome_text"].strip():
            raise ScenarioMasterError("итог требует непустого outcome_text")
        move_to = args.get("move_to_location_id") or decision.get("move_to_location_id")
        if dialogue_npc_id:
            if move_to or any(args.get(field) for field in ("effects", "used_items", "introduce_npc")):
                raise ScenarioMasterError("в ответе NPC оставь только повествование и его реплику")
            blocks = _scene_blocks(args.get("scene")) or _npc_blocks(args.get("npc_lines"))
            if not any(
                block.get("speaker_id") == dialogue_npc_id for block in present_npc_lines(blocks, document, base_state)
            ):
                raise ScenarioMasterError("ответь репликой NPC, к которому обратились, и укажи его speaker_id")
        new_state, outcome_meta = apply_resolution(
            document,
            base_state,
            winning_card=winning_card,
            approach_id=decision.get("approach_id"),
            success=success,
            move_to_location_id=move_to,
            used_items=args.get("used_items") or [],
            introduce_npc=args.get("introduce_npc"),
            effects=args.get("effects") or [],
            summary=args["outcome_text"].strip(),
            round_number=round_number,
        )
        return args, new_state, outcome_meta

    try:
        permitted = permitted_approach_effects(
            document, base_state, approach_id=decision.get("approach_id"), success=success,
            move_to_location_id=decision.get("move_to_location_id"),
        )
    except ResolutionError as exc:
        log.warning("сценарий %s, окно %s: сохранённое действие недоступно: %s", campaign_id, round_number, exc)
        return await _finish_nearby_observation(
            maker, campaign_id, round_number, PHASE_RESOLVING, document, base_state, context, now_fn,
        )

    prompt = _render_prompt(
        "scenario_result.j2", context=context, decision=decision,
        roll_result=roll_result, permitted_effects=permitted,
    )
    alternate = False
    try:
        args, new_state, outcome_meta = await _request_validated_master_tool(
            llm, prompt, RESOLVE_TOOL, validate, model=model, temperature=temperature, api_base=api_base,
        )
    except ScenarioMasterError as exc:
        log.warning("сценарий %s, окно %s: запасное действие при подведении итога: %s", campaign_id, round_number, exc)
        alternate = True
        for option in _saved_outcome_options(document, base_state, context, decision, roll_result, permitted):
            try:
                args, new_state, outcome_meta = validate(option)
                break
            except (ResolutionError, ScenarioMasterError):
                continue
        else:
            return await _finish_nearby_observation(
                maker, campaign_id, round_number, PHASE_RESOLVING, document, base_state, context, now_fn,
            )

    # Check if this resolution would exhaust the turn limit without a normal ending, so we format the right ending.
    projected_ending_id = outcome_meta.get("ending_id")
    if projected_ending_id is None:
        async with maker() as db:
            sc_check = await get_scenario_session(db, campaign_id)
            if sc_check and sc_check.turns_played + 1 >= sc_check.turn_limit:
                projected_ending_id = next(
                    (e["id"] for e in document["adventure"]["endings"] if e["kind"] == "limit"),
                    None,
                )

    journal = _resolution_journal(
        args, document=document, state=new_state, previous_state=base_state,
        ending_id=projected_ending_id, dialogue_npc_id=dialogue_npc_id,
    )

    async with maker() as db:
        try:
            sc, next_r, _ = await finish_round_resolution(
                db,
                campaign_id,
                round_number,
                state_patch=new_state,
                resolution_data={
                    **outcome_meta,
                    **({"kind": "alternative"} if alternate else {}),
                    "summary": str(args.get("outcome_text") or "").strip(),
                    "narration": journal_text(journal),
                },
                journal=journal,
                ending_id=outcome_meta.get("ending_id"),
                consume_turn=True,
                now_fn=now_fn,
            )
            await db.commit()
            return sc, next_r
        except Conflict:
            # Already resolved by another concurrent worker; do not duplicate!
            await db.rollback()
            return None, None


async def resolve_scenario_intro(
    maker: async_sessionmaker[AsyncSession],
    campaign_id: str,
    llm: LLM,
    *,
    now_fn: Callable[[], Any] = now,
) -> tuple[ScenarioSession | None, ScenarioRound | None]:
    """Integrate the winning team name and created heroes into the authored opening without rolls or state mutations."""
    async with maker() as db:
        scenario = await get_scenario_session(db, campaign_id)
        if scenario is None or scenario.status != "active":
            return None, None
        base_state = copy.deepcopy(scenario.state or {})
        if base_state.get("intro_completed"):
            return None, None
        round_row = await current_round(db, scenario.id, scenario.current_round_number)
        if round_row is None or round_row.phase != PHASE_DECIDING:
            return None, None
        campaign = await db.get(Campaign, campaign_id)
        document = await load_scenario_document(db, scenario)
        chars = list((await db.scalars(select(Character).where(Character.campaign_id == campaign_id))).all())
        round_number = round_row.round_number
        team_name = str(round_row.selected_text or "").strip()
        if not team_name:
            raise ScenarioMasterError("не выбрано название команды")
        model, temperature, api_base = await _master_llm_params(db, campaign)
        context = build_scenario_context(document, scenario, round_row, chars)

    prompt = _render_prompt("scenario_intro.j2", context=context, team_name=team_name)

    def validate_intro(args: dict[str, Any]) -> dict[str, Any]:
        if not args["intro_text"].strip():
            raise ScenarioMasterError("введение мастера не содержит текста сцены")
        return args

    try:
        args = await _request_validated_master_tool(
            llm, prompt, INTRO_TOOL, validate_intro, model=model, temperature=temperature, api_base=api_base,
        )
    except ScenarioMasterError as exc:
        log.warning("сценарий %s: использовано краткое вступление: %s", campaign_id, exc)
        args = {"intro_text": f"Отряд выбирает название «{team_name}». Приключение начинается."}

    if is_v2(document):
        new_state, intro_meta = apply_intro_transition_v2(
            document, base_state, team_name=team_name, round_number=round_number,
        )
        next_node = v2_nodes_index(document)[intro_meta["transitioned_to"]][1]
        intro_text = args["intro_text"].strip()
        scene = _scene_blocks(args.get("scene"))
        blocks = present_npc_lines(scene or _npc_blocks(args.get("npc_lines")), document, new_state)
        if not scene or not blocks:
            blocks = [{"role": "narration", "text": intro_text}]
            if next_node.get("description") and next_node["description"] not in intro_text:
                blocks.append({"role": "narration", "text": next_node["description"]})
        next_npc_lines = (
            v2_authored_npc_blocks(next_node, document, new_state) if next_node.get("kind") == "scene" else []
        )
        if next_npc_lines and not any(b.get("role") == "npc" for b in blocks):
            blocks.extend(next_npc_lines)
        ending_id = intro_meta.get("ending_id")
        if ending_id:
            blocks.append({"role": "narration", "text": f"{next_node['title']}. {next_node['description']}"})
        else:
            blocks.append(scene_goal_prompt(document, new_state, blocks, args.get("scene_objective")))
        journal = blocks
    else:
        ending_id = None
        journal = _intro_journal(args, args["intro_text"].strip(), document, base_state)
        new_state = {
            **base_state,
            "party_name": team_name,
            "intro_completed": True,
        }
        history = list(new_state.get("history") or [])
        history.append({"round": round_number, "summary": f"Команда «{team_name}» вступает в приключение"})
        new_state["history"] = history[-12:]

    async with maker() as db:
        try:
            sc, next_r, _ = await finish_round_resolution(
                db,
                campaign_id,
                round_number,
                state_patch=new_state,
                resolution_data={
                    "kind": "intro",
                    "party_name": team_name,
                    "summary": f"Отряд выбрал название «{team_name}».",
                    "narration": journal_text(journal),
                },
                journal=journal,
                ending_id=ending_id,
                consume_turn=False,
                expected_phase=PHASE_DECIDING,
                decision_patch={"kind": "intro", "action_summary": f"Команда: {team_name}"},
                now_fn=now_fn,
            )
            await db.commit()
            return sc, next_r
        except Conflict:
            await db.rollback()
            return None, None


async def drive_scenario_round(
    maker: async_sessionmaker[AsyncSession],
    campaign_id: str,
    llm: LLM,
    *,
    now_fn: Callable[[], Any] = now,
    on_state_changed: Callable[[str], Awaitable[None]] | None = None,
) -> None:
    """Drive ``deciding`` -> (intro / optional ``resolving``) or ``resolving`` -> next round/finished."""
    async with maker() as db:
        scenario = await get_scenario_session(db, campaign_id)
        if scenario is None or scenario.status != "active":
            return
        cur = await current_round(db, scenario.id, scenario.current_round_number)
        if cur is None:
            return
        phase = cur.phase
        is_intro = not (scenario.state or {}).get("intro_completed")

    if phase == PHASE_DECIDING:
        if is_intro:
            await resolve_scenario_intro(maker, campaign_id, llm, now_fn=now_fn)
            if on_state_changed is not None:
                await on_state_changed(campaign_id)
            return
        updated = await decide_scenario_round(maker, campaign_id, llm, now_fn=now_fn)
        if on_state_changed is not None:
            await on_state_changed(campaign_id)
        if updated is not None and updated.phase == PHASE_RESOLVING:
            await resolve_scenario_round(maker, campaign_id, llm, now_fn=now_fn)
            if on_state_changed is not None:
                await on_state_changed(campaign_id)
    elif phase == PHASE_RESOLVING:
        await resolve_scenario_round(maker, campaign_id, llm, now_fn=now_fn)
        if on_state_changed is not None:
            await on_state_changed(campaign_id)
