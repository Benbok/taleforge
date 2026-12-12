"""Публичная история сценарной игры: каждый фрагмент сохраняет роль и порядок."""

from __future__ import annotations

import re
from typing import Literal, NotRequired, TypedDict

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import chat
from app.core.campaigns import master_seat
from app.core.scenario_game.graph_v2 import is_v2, v2_active_node
from app.core.scenario_game.quest import main_quest_tasks, quest_progress_view
from app.db.models import Campaign, Message, ScenarioRound

JournalAction = Literal["name", "propose", "roll"]
NAME_PROMPT = "Предложите название вашего отряда."
TURN_PROMPT = "Что делает отряд?"


class JournalBlock(TypedDict):
    role: Literal["narration", "npc", "hero", "master"]
    text: str
    speaker: NotRequired[str]
    speaker_id: NotRequired[str]
    portrait_url: NotRequired[str]
    action: NotRequired[JournalAction]


def master_prompt(text: str, action: JournalAction) -> JournalBlock:
    return {"role": "master", "text": text, "action": action}


def turn_goal_prompt(document: dict, state: dict) -> JournalBlock:
    """Берёт цель из авторской задачи (или objective узла v2), оставляя маршруты в движке."""
    if is_v2(document):
        _, node = v2_active_node(document, state)
        objective = str((node or {}).get("objective") or "").strip().rstrip(".!?…")
        if objective:
            return master_prompt(f"{objective}. {TURN_PROMPT}", "propose")
    quest, tasks = main_quest_tasks(document, state)
    if quest is None:
        return master_prompt(TURN_PROMPT, "propose")

    goal = next((task["title"] for task, completed in tasks if not completed), quest["description"]).strip()
    if not goal:
        return master_prompt(TURN_PROMPT, "propose")
    goal = goal[0].lower() + goal[1:].rstrip(".!?…")
    return master_prompt(f"Ваша цель — {goal}. {TURN_PROMPT}", "propose")


def scene_goal_prompt(
    document: dict, state: dict, scene: list[JournalBlock], objective: object, *, previous_state: dict | None = None,
) -> JournalBlock:
    """Give the group a next objective anchored to the outcome and the resulting quest stage."""
    if is_v2(document):
        _, node = v2_active_node(document, state)
        authored_objective = str((node or {}).get("objective") or "").strip().rstrip(".!?…")
        if authored_objective:
            return master_prompt(f"{authored_objective}. {TURN_PROMPT}", "propose")
    progress = quest_progress_view(document, state)
    active_id = progress.active_task_id if progress else None
    visible = [
        " ".join(block["text"].casefold().split()) for block in scene if block["role"] in ("narration", "npc")
    ]
    if isinstance(objective, dict) and objective.get("quest_task_id") == active_id:
        text, evidence = objective.get("text"), objective.get("evidence")
        if isinstance(text, str) and isinstance(evidence, str):
            text = " ".join(text.split()).rstrip(".!?…")
            evidence = " ".join(evidence.casefold().split())
            if 12 <= len(text) <= 150 and 12 <= len(evidence) <= 180 and any(
                evidence in block for block in visible
            ):
                return master_prompt(f"{text}. {TURN_PROMPT}", "propose")

    if progress is None or active_id is None:
        return turn_goal_prompt(document, state)
    task = next(task for task in progress.tasks if task.id == active_id)
    prior = quest_progress_view(document, previous_state) if previous_state is not None and task.evidence else None
    known = {(entry.kind, entry.id) for step in prior.tasks for entry in step.evidence} if prior else set()
    recent = next((entry for entry in task.evidence if prior is not None and (entry.kind, entry.id) not in known), None)
    focus = recent or next(
        (entry for entry in task.evidence if any(entry.title.casefold() in block for block in visible)), None,
    )
    if focus:
        subject = {"clue": "улика", "item": "предмет", "passage": "проход", "npc": "поддержка персонажа"}[focus.kind]
        text = f"Определите, как {subject} «{focus.title}» поможет выполнить задачу «{task.title}»."
        return master_prompt(f"{text} {TURN_PROMPT}", "propose")

    location_id = state.get("location_id")
    location = next((loc["title"] for loc in document["world"]["locations"] if loc["id"] == location_id), None)
    if location:
        text = f"Выясните, что в локации «{location}» мешает выполнить задачу «{task.title}»."
        return master_prompt(f"{text} {TURN_PROMPT}", "propose")
    return turn_goal_prompt(document, state)


def selected_proposal(round_row: ScenarioRound) -> list[JournalBlock]:
    """В журнал попадает выбранная заявка после завершения сбора и голосования."""
    selected = next((card for card in round_row.cards or [] if card["card_id"] == round_row.selected_card_id), None)
    if selected is None or not round_row.selected_text:
        return []
    speaker = selected.get("character_name") or selected.get("user_name") or "Игрок"
    block: JournalBlock = {"role": "hero", "speaker": speaker, "text": round_row.selected_text}
    if selected.get("character_id"):
        block["speaker_id"] = selected["character_id"]
    return [block]


def present_npc_lines(blocks: list[JournalBlock], document: dict, state: dict) -> list[JournalBlock]:
    """Resolve generated NPC speech against the scene location and the scenario's NPC roster."""
    npcs = state.get("npcs") or {}
    titles = {npc["id"]: npc["title"] for npc in document["world"]["npcs"]}
    names = {npc_id: titles.get(npc_id) or npc.get("title") or npc_id for npc_id, npc in npcs.items()}
    normalized = {npc_id: " ".join(title.casefold().split()) for npc_id, title in names.items()}
    location = state.get("location_id")
    result: list[JournalBlock] = []
    for block in blocks:
        if block["role"] != "npc":
            result.append(block)
            continue

        npc_id = block.get("speaker_id")
        if not npc_id:
            name = " ".join(block.get("speaker", "").casefold().split())
            matches = [key for key, title in normalized.items() if name and title == name]
            if not matches:
                matches = [key for key, title in normalized.items() if name and title.endswith(f" {name}")]
            if len(matches) != 1:
                continue
            npc_id = matches[0]

        npc = npcs.get(npc_id)
        if location and npc is not None and npc.get("location_id") == location:
            result.append({**block, "speaker_id": npc_id, "speaker": names[npc_id]})
    return result


def journal_text(blocks: list[JournalBlock]) -> str:
    return "\n\n".join(
        f"{block['speaker']}: {block['text']}" if block.get("speaker") else block["text"]
        for block in blocks
    )


async def record_journal(
    session: AsyncSession,
    campaign: Campaign,
    blocks: list[JournalBlock],
    *,
    round_number: int,
    roll: dict | None = None,
) -> Message:
    game = await chat.active_session(session, campaign.id)
    msg = Message(
        campaign_id=campaign.id,
        session_id=game.id if game else None,
        seq=await chat.next_seq(session, campaign.id),
        seat_id=master_seat(campaign).id,
        kind="narration",
        content=journal_text(blocks),
        data={"journal": blocks, "round_number": round_number, "roll": roll},
    )
    session.add(msg)
    return msg


def opening_fallback(text: str, guide: str | None) -> list[JournalBlock]:
    """Разбирает явную прямую речь во вступлении, если модель недоступна."""
    prompt = re.search(r"(?im)(?:^|(?<=[.!?…»])\s+)(предложите\s+[^.!?…]+[.!?…]?)\s*$", text)
    scene = text[:prompt.start(1)].strip() if prompt else text
    blocks: list[JournalBlock] = []
    for part in re.split(r"(«[^»]*[.!?…][^»]*»)", scene) if guide else [scene]:
        if not (part := part.strip()):
            continue
        if guide and part.startswith("«") and part.endswith("»"):
            blocks.append({"role": "npc", "speaker": guide, "text": part})
        else:
            blocks.append({"role": "narration", "text": part})
    blocks.append(master_prompt(prompt[1] if prompt else NAME_PROMPT, "name"))
    return blocks
