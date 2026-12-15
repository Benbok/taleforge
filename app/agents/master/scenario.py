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
    apply_resolution_v2,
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

DECIDE_V2_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_scenario_decision_v2",
        "description": "Отличить взаимодействие внутри сцены от явной сюжетной попытки и невозможного действия.",
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["kind", "action_summary"],
            "properties": {
                "kind": {"type": "string", "enum": ["action", "clarification", "impossible"]},
                "action_quote": {
                    "type": "string", "minLength": 1,
                    "description": "Только для action: дословная часть победившей заявки с попыткой действия.",
                },
                "approach_id": {"type": "string", "minLength": 1},
                "dialogue_npc_id": {"type": "string", "minLength": 1},
                "action_summary": {"type": "string", "minLength": 1},
                "risk": {"type": ["string", "null"]},
                "narration": {"type": ["string", "null"]},
                "move_to_location_id": {"type": ["string", "null"]},
                "used_items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["item_id"],
                        "properties": {
                            "item_id": {"type": "string", "minLength": 1},
                            "transfer_to_character_id": {"type": "string", "minLength": 1},
                        },
                    },
                },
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
        v2_npc_blocks = v2_authored_npc_blocks(v2_opening_node(document), document, scenario.state or {})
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
    used_items = args.get("used_items") or []
    if move_to is not None and not isinstance(move_to, str):
        raise ScenarioMasterError("локацию нужно указать по её идентификатору")

    _, node = v2_active_node(document, scenario.state or {})
    if node is None or node.get("kind") != "scene":
        raise ScenarioMasterError("активный узел не является игровой сценой")

    npc_id = args.get("dialogue_npc_id")
    if args.get("kind") != "action" and "action_quote" in args:
        raise ScenarioMasterError("action_quote допустима только для сюжетной попытки")
    if args.get("kind") == "impossible":
        if approach_id or move_to or used_items or npc_id:
            raise ScenarioMasterError("для невозможного действия допустимы только action_summary и narration")
        if not narration:
            raise ScenarioMasterError("для невозможного действия укажи narration с причиной отказа")
        return {"kind": "impossible", "action_summary": action_summary, "narration": narration}
    if args.get("kind") == "clarification":
        if approach_id or move_to or used_items:
            raise ScenarioMasterError("для уточнения допустимы только action_summary и dialogue_npc_id собеседника")
        if npc_id and not _current_npc(context, npc_id):
            raise ScenarioMasterError("для диалога укажи присутствующего в текущей сцене NPC")
        return {"kind": "clarification", "action_summary": action_summary, "dialogue_npc_id": npc_id}

    if args.get("kind") != "action" or not approach_id or npc_id:
        raise ScenarioMasterError("для сюжетной попытки укажи kind=action и approach_id без dialogue_npc_id")
    quote = (args.get("action_quote") or "").strip()
    if not quote or quote not in context["winning_proposal"]["text"]:
        raise ScenarioMasterError(
            "Приведи в action_quote дословную попытку из заявки. Если её нет, выбери clarification."
        )

    unmatched = approach_id == "$unmatched"
    if unmatched:
        check_cfg = None
    elif approach_id == "$improvised":
        fallback = node.get("fallback")
        if fallback is None:
            raise ScenarioMasterError(f"в узле «{node['id']}» нет резервной проверки ($improvised)")
        check_cfg = fallback["check"]
    else:
        approach = next((a for a in node.get("approaches") or [] if a["id"] == approach_id), None)
        if approach is None:
            raise ScenarioMasterError(f"неизвестный способ «{approach_id}»")
        check_cfg = approach.get("check")

    try:
        for success in (True, False) if check_cfg else (not unmatched,):
            apply_resolution_v2(
                document, scenario.state, approach_id=approach_id, success=success,
                winning_card=context["winning_proposal"], move_to_location_id=move_to, used_items=used_items,
            )
    except ResolutionError as exc:
        raise ScenarioMasterError(str(exc)) from exc

    action = {
        "approach_id": approach_id,
        "action_quote": quote,
        "action_summary": action_summary,
        "move_to_location_id": move_to,
        "narration": narration or None,
        **({"used_items": used_items} if used_items else {}),
    }

    if check_cfg is None:
        return {**action, "kind": "obvious"}

    heroes = context["party"]["heroes"]
    actor_id = context["winning_proposal"].get("character_id")
    if not actor_id or not any(hero["character_id"] == actor_id for hero in heroes):
        raise ScenarioMasterError("для проверки нужен герой автора победившей заявки")
    actor_name = next((h["name"] for h in heroes if h.get("character_id") == actor_id), None)
    risk = str(args.get("risk") or "").strip() or "Осложнение обстановки в следующем узле."

    return {
        **action,
        "kind": "check",
        "actor_character_id": actor_id,
        "actor_name": actor_name,
        "trait": check_cfg["trait"],
        "difficulty": int(check_cfg["difficulty"]),
        "risk": risk,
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


async def _recent_scene_outcomes(db: AsyncSession, round_row: ScenarioRound) -> list[str]:
    narration = ScenarioRound.resolution["narration"].as_string()
    scenes = await db.execute(
        select(ScenarioRound.selected_text, narration).where(
            ScenarioRound.session_id == round_row.session_id,
            ScenarioRound.round_number < round_row.round_number,
            narration.is_not(None),
        ).order_by(ScenarioRound.round_number.desc()).limit(8)
    )
    return [f"Игроки: {(proposal or '')[:500]}\nМастер: {text[-1500:]}" for proposal, text in reversed(scenes.all())]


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
            turns_played=scenario.turns_played,
            state=snapshot_state,
        )

    decision = await request_scenario_decision(
        llm, document, snapshot_scenario, snapshot_round, context,
        model=model, temperature=temperature, api_base=api_base,
    )
    async with maker() as db:
        next_or_updated, _ = await apply_master_decision(db, campaign_id, round_number, decision, now_fn=now_fn)
        await db.commit()
        return next_or_updated


async def request_scenario_decision(llm, document, scenario, round_row, context, *, model, temperature, api_base):
    return await _request_validated_master_tool(
        llm,
        _render_prompt("scenario_decide_v2.j2", context=context),
        DECIDE_V2_TOOL,
        lambda args: _validate_decision_args_v2(args, document, scenario, round_row, context),
        model=model,
        temperature=temperature,
        api_base=api_base,
    )


async def narrate_scenario_clarification(
    llm: LLM, context: dict, decision: dict, *, model: str, temperature: float, api_base: str | None,
) -> tuple[str, list[JournalBlock]]:
    npc_id = decision.get("dialogue_npc_id")
    npc = _current_npc(context, npc_id)
    if npc_id and npc is None:
        text = "В этой сцене некому ответить на этот вопрос."
    else:
        situation = context["situation"]
        location = next((loc for loc in context["accessible_locations"] if loc["is_current"]), {})
        npcs_by_id = {
            item["id"]: item
            for loc in context["accessible_locations"]
            for item in loc.get("npcs", [])
        }
        scene_npc_lines = []
        for line in situation.get("npc_lines") or []:
            if not isinstance(line, dict) or not str(line.get("text") or "").strip():
                continue
            npc_id = line.get("npc_id")
            speaker = (npcs_by_id.get(npc_id) or {}).get("title") or npc_id or "NPC"
            scene_npc_lines.append(f"{speaker}: {line['text'].strip()}")
        party_items = [
            {
                "title": item.get("title") or item.get("item_id") or "",
                "description": str(item.get("description") or "").strip(),
                "owner_name": item.get("owner_name") or "отряд",
            }
            for item in (context.get("party") or {}).get("items_with_owners") or []
            if str(item.get("description") or "").strip()
        ]
        prompt = _render_prompt(
            "scenario_clarification_v2.j2",
            question=context["winning_proposal"]["text"],
            scene=situation["description"],
            interaction_context=situation["interaction_context"],
            location=location.get("title", "Текущая сцена"),
            description=location.get("description", ""),
            features=location.get("features", []),
            objects=location.get("objects", []),
            scene_npc_lines=scene_npc_lines,
            party_items=party_items,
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
            log.warning("ответ на уточнение сценария недоступен: %s", exc)
            text = "Я ничего больше не могу сказать об этом." if npc else "Пока об этом ничего больше не известно."

    blocks: list[JournalBlock]
    if npc:
        blocks = _npc_blocks([{"speaker": npc["title"], "speaker_id": npc["id"], "text": text}])
    else:
        blocks = [{"role": "narration", "text": text}]
    return text, blocks


async def _resolve_v2_clarification(
    maker, campaign_id: str, round_number: int, context: dict, decision: dict,
    llm: LLM, *, model: str, temperature: float, api_base: str | None, now_fn: Callable[[], Any],
) -> tuple[ScenarioSession | None, ScenarioRound | None]:
    text, blocks = await narrate_scenario_clarification(
        llm, context, decision, model=model, temperature=temperature, api_base=api_base,
    )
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
        winning_card = next(
            (c for c in (round_row.cards or []) if c["card_id"] == round_row.selected_card_id),
            {"text": round_row.selected_text},
        )
        base_state = copy.deepcopy(scenario.state)

    if decision.get("kind") == "clarification":
        return await _resolve_v2_clarification(
            maker, campaign_id, round_number, context, decision, llm,
            model=model, temperature=temperature, api_base=api_base, now_fn=now_fn,
        )

    new_state, outcome_meta, blocks = await narrate_scenario_action(
        llm, document, base_state, context, decision, roll_result, winning_card, round_number,
        model=model, temperature=temperature, api_base=api_base,
    )
    async with maker() as db:
        try:
            sc, next_r, _ = await finish_round_resolution(
                db, campaign_id, round_number, state_patch=new_state, resolution_data=outcome_meta,
                journal=blocks, ending_id=outcome_meta.get("ending_id"), consume_turn=True, now_fn=now_fn,
            )
            await db.commit()
            return sc, next_r
        except Conflict:
            await db.rollback()
            return None, None


async def narrate_scenario_action(
    llm, document, base_state, context, decision, roll_result, winning_card, round_number,
    *, model, temperature, api_base,
):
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
        used_items=decision.get("used_items"),
        summary=str(decision.get("action_summary") or "").strip(),
        round_number=round_number,
    )
    next_turn, next_node = v2_nodes_index(document)[outcome_meta["transitioned_to"]]
    action_location = outcome_meta["moved_to"] or base_state["location_id"]
    next_npc_lines = (
        v2_authored_npc_blocks(next_node, document, new_state) if next_node.get("kind") == "scene" else []
    )
    unmatched_desc = ((cur_node or {}).get("unmatched") or {}).get("description", "")
    prompt = _render_prompt(
        "scenario_result_v2.j2",
        context=context,
        decision=decision,
        roll_result=roll_result,
        action_location_id=action_location,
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
        log.warning("сценарий, окно %s: использован авторский итог v2: %s", round_number, exc)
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
    action_state = {**base_state, "location_id": action_location}
    blocks = [outcome_block, *present_npc_lines(_npc_blocks(args.get("outcome_npc_lines")), document, action_state)]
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

    return new_state, {
        **outcome_meta,
        **({"kind": "alternative"} if alternate else {}),
        "summary": outcome_text,
        "narration": journal_text(blocks),
    }, blocks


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

    new_state, intro_meta, journal = await narrate_scenario_intro(
        llm, document, base_state, context, team_name, round_number,
        model=model, temperature=temperature, api_base=api_base,
    )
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
                ending_id=intro_meta.get("ending_id"),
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


async def narrate_scenario_intro(
    llm, document, base_state, context, team_name, round_number, *, model, temperature, api_base,
):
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
        log.warning("использовано краткое вступление: %s", exc)
        args = {"intro_text": f"Отряд выбирает название «{team_name}». Приключение начинается."}

    new_state, intro_meta = apply_intro_transition_v2(
        document, base_state, team_name=team_name, round_number=round_number,
    )
    next_node = v2_nodes_index(document)[intro_meta["transitioned_to"]][1]
    intro_text = args["intro_text"].strip()
    scene = _scene_blocks(args.get("scene"))
    blocks: list[JournalBlock] = present_npc_lines(scene or _npc_blocks(args.get("npc_lines")), document, new_state)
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
    return new_state, intro_meta, blocks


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
