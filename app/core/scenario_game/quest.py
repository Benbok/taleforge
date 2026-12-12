"""Player-facing progress derived from the authored quest and confirmed world state."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.core.scenario_game.graph_v2 import is_v2
from app.core.scenario_game.resolution import evaluate_condition, party_owned_items


class QuestEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["clue", "item", "passage", "npc"]
    id: str
    title: str
    description: str


class QuestTaskProgress(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    completed: bool
    evidence: list[QuestEvidence]


class QuestProgress(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    total_tasks: int
    active_task_id: str | None
    active_task_number: int | None
    tasks: list[QuestTaskProgress]


def main_quest_tasks(document: dict, state: dict) -> tuple[dict | None, list[tuple[dict, bool]]]:
    adventure = document["adventure"]
    quest = next((quest for quest in adventure["quests"] if quest["id"] == adventure["main_quest_id"]), None)
    if quest is None:
        return None, []
    by_id = {task["id"]: task for task in adventure["tasks"]}
    tasks = [by_id[task_id] for task_id in quest["task_ids"] if task_id in by_id]
    return quest, [(task, evaluate_condition(task["completion"], state)) for task in tasks]


PREDICATE_EVIDENCE = {
    "clue_revealed": "clue", "party_has_item": "item", "passage_open": "passage", "npc_attitude_at_least": "npc",
}
EFFECT_EVIDENCE = {"reveal_clue": "clue", "give_item": "item", "open_passage": "passage", "change_npc_attitude": "npc"}


def _step_key(step: dict) -> tuple[str, str]:
    node_id = step.get("node_id") or step.get("situation_id") or ""
    return node_id, step["approach_id"]


def _task_evidence(task: dict, approaches: dict, clues: list[dict]) -> set[tuple[str, str]]:
    steps = {_step_key(step) for route in task["routes"] for step in route["steps"]}
    evidence = {("clue", clue["id"]) for clue in clues if any(_step_key(source) in steps for source in clue["sources"])}
    predicates = list(task["completion"]["predicates"])
    for step in steps:
        approach = approaches.get(step)
        if not approach:
            continue
        if "requires" in approach:
            predicates.extend(approach["requires"]["predicates"])
        for effect in (*approach.get("on_success", ()), *approach.get("on_failure", ())):
            evidence.add((EFFECT_EVIDENCE[effect["kind"]], effect["target_id"]))
    evidence.update((PREDICATE_EVIDENCE[predicate["kind"]], predicate["target_id"]) for predicate in predicates)
    return evidence


def _confirmed_evidence(document: dict, state: dict) -> list[QuestEvidence]:
    adventure, world = document["adventure"], document["world"]
    clues = {clue["id"]: clue for clue in adventure["clues"]}
    entries = [
        QuestEvidence(kind="clue", id=clue_id, title=clues[clue_id]["title"], description=clues[clue_id]["description"])
        for clue_id in dict.fromkeys(state.get("revealed_clue_ids") or []) if clue_id in clues
    ]

    consumed = set(state.get("consumed_item_ids") or [])
    obtained = (party_owned_items(state) | consumed) - set(adventure["initial_state"]["party_item_ids"])
    for item in world["items"]:
        if item["id"] in obtained:
            description = "Уже использован отрядом." if item["id"] in consumed else "Получен отрядом."
            entries.append(QuestEvidence(kind="item", id=item["id"], title=item["title"], description=description))

    passages = state.get("passages") or {}
    for passage in world["passages"]:
        current = passages.get(passage["id"], {})
        if current.get("open") and not passage["open"] and not current.get("hidden", passage["hidden"]):
            entries.append(QuestEvidence(
                kind="passage", id=passage["id"], title=passage["title"], description="Проход открыт.",
            ))

    npcs = state.get("npcs") or {}
    for npc in world["npcs"]:
        initial_attitude = npc["attitude"]
        if npc["id"] in npcs and npcs[npc["id"]].get("attitude", initial_attitude) > initial_attitude:
            entries.append(QuestEvidence(kind="npc", id=npc["id"], title=npc["title"], description="Доверие выросло."))
    return entries


def quest_progress_view(document: dict, state: dict) -> QuestProgress | None:
    quest, tasks = main_quest_tasks(document, state)
    if quest is None or not tasks:
        return None
    active_index = next((index for index, (_, complete) in enumerate(tasks) if not complete), None)
    adventure = document["adventure"]
    if is_v2(document):
        approaches: dict[tuple[str, str], dict] = {}
        for turn in adventure.get("turns") or []:
            for node in turn.get("nodes") or []:
                if node.get("kind") != "scene":
                    continue
                for approach in node.get("approaches") or []:
                    approaches[(node["id"], approach["id"])] = approach
                if node.get("fallback"):
                    approaches[(node["id"], "$improvised")] = node["fallback"]
                if node.get("unmatched"):
                    approaches[(node["id"], "$unmatched")] = {
                        "on_success": [],
                        "on_failure": node["unmatched"].get("on_failure", []),
                    }
    else:
        approaches = {
            (situation["id"], approach["id"]): approach
            for situation in adventure["situations"] for approach in situation["approaches"]
        }
    discoveries = _confirmed_evidence(document, state)
    visible_tasks = []
    for index, (task, complete) in enumerate(tasks):
        if not complete and index != active_index:
            continue
        evidence = _task_evidence(task, approaches, adventure["clues"])
        visible_tasks.append(QuestTaskProgress(
            id=task["id"], title=task["title"], completed=complete,
            evidence=[entry for entry in discoveries if (entry.kind, entry.id) in evidence],
        ))

    return QuestProgress(
        id=quest["id"], title=quest["title"], total_tasks=len(tasks),
        active_task_id=tasks[active_index][0]["id"] if active_index is not None else None,
        active_task_number=active_index + 1 if active_index is not None else None,
        tasks=visible_tasks,
    )
