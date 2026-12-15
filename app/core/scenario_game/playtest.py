"""Single-player, process-local playtests over a snapshot of an authoring document."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Literal, cast
from uuid import uuid4

from pydantic import BaseModel

from app.agents.llm import LLM, model_for
from app.agents.master.scenario import (
    narrate_scenario_action,
    narrate_scenario_clarification,
    narrate_scenario_intro,
    request_scenario_decision,
)
from app.core.campaigns import Conflict, NotFound
from app.core.scenario_game.context import build_scenario_context
from app.core.scenario_game.graph_v2 import v2_authored_npc_blocks, v2_find_transition, v2_nodes_index
from app.core.scenario_game.journal import NAME_PROMPT, JournalBlock, journal_text, master_prompt, turn_goal_prompt
from app.core.scenario_game.session import build_initial_state, opening_narration
from app.db.models import ScenarioRound, ScenarioSession
from app.rules.dice import Dice
from app.rules.universal.profiles import resolve_check

_TTL = 30 * 60
_MAX_RUNS = 64
_MAX_PER_AUTHOR = 4
_HERO = "playtest-hero"
_HERO_NAME = "Тестовый герой"
PlaytestDecision = Literal["intro", "clarification", "impossible", "obvious", "check"]


class PlaytestBlock(BaseModel):
    role: Literal["narration", "npc", "hero", "master"]
    text: str
    speaker: str | None = None


class PlaytestTransition(BaseModel):
    id: str
    from_title: str
    to_title: str
    approach_id: str | None = None
    outcome: Literal["success", "failure"] | None = None


class PlaytestRoll(BaseModel):
    trait: str
    natural: int
    total: int
    difficulty: int
    success: bool
    critical: bool
    critical_failure: bool


class PlaytestView(BaseModel):
    id: str
    step: int
    node_id: str
    node_title: str
    node_kind: Literal["opening", "scene", "ending"]
    turn_number: int
    finished: bool
    blocks: list[PlaytestBlock]
    transition: PlaytestTransition | None = None
    roll: PlaytestRoll | None = None
    decision: PlaytestDecision | None = None


@dataclass
class NodePlaytest:
    project_id: str
    owner_id: str
    document: dict[str, Any]
    state: dict[str, Any]
    id: str = field(default_factory=lambda: str(uuid4()))
    touched: float = field(default_factory=monotonic)
    busy: bool = False
    step: int = 0
    turns_played: int = 0
    recent: list[str] = field(default_factory=list)
    last_text: str | None = None
    last_result: PlaytestView | None = None

    def view(
        self, blocks: list[JournalBlock], *, transition: PlaytestTransition | None = None,
        roll: PlaytestRoll | None = None, decision: PlaytestDecision | None = None,
    ) -> PlaytestView:
        node_id = self.state["node_id"]
        number, node = v2_nodes_index(self.document)[node_id]
        return PlaytestView(
            id=self.id, step=self.step, node_id=node_id, node_title=node["title"], node_kind=node["kind"],
            turn_number=number, finished=node["kind"] == "ending",
            blocks=[PlaytestBlock(role=b["role"], text=b["text"], speaker=b.get("speaker")) for b in blocks],
            transition=transition, roll=roll, decision=decision,
        )

    def opening(self) -> PlaytestView:
        _, node = v2_nodes_index(self.document)[self.state["node_id"]]
        kind = node["kind"]
        text = opening_narration(self.document) if kind == "opening" else node["description"]
        blocks: list[JournalBlock] = [{"role": "narration", "text": text}]
        if kind != "ending":
            blocks.extend(cast("list[JournalBlock]", v2_authored_npc_blocks(node, self.document, self.state)))
            blocks.append(master_prompt(NAME_PROMPT, "name") if kind == "opening" else
                          turn_goal_prompt(self.document, self.state))
        return self.view(blocks)

    async def turn(self, text: str, step: int, llm: LLM, dice: Dice) -> PlaytestView:
        if step == self.step - 1 and self.last_result is not None and text == self.last_text:
            return self.last_result
        if self.busy or step != self.step:
            raise Conflict("ход симуляции уже обработан или ещё выполняется")
        _, node = v2_nodes_index(self.document)[self.state["node_id"]]
        if node["kind"] == "ending":
            raise Conflict("симуляция завершена; начните её заново")
        self.busy = True
        try:
            return await self._turn(text, node, llm, dice)
        finally:
            self.busy = False
            self.touched = monotonic()

    async def _turn(self, text: str, node: dict, llm: LLM, dice: Dice) -> PlaytestView:
        number = self.step + 1
        participant = {"user_id": self.owner_id, "character_id": _HERO, "character_name": _HERO_NAME}
        card = {**participant, "card_id": "solo", "text": text}
        round_row = ScenarioRound(participants=[participant], cards=[card], selected_card_id="solo",
                                  selected_user_id=self.owner_id, selected_text=text, round_number=number)
        scenario = ScenarioSession(state=self.state, turns_played=self.turns_played)
        context = build_scenario_context(self.document, scenario, round_row, [])
        context["recent_scenes"] = self.recent
        params = {"model": model_for(), "temperature": 0.7, "api_base": None}
        result_state = self.state
        roll = None
        edge = None
        approach = None
        outcome = None
        blocks: list[JournalBlock]
        kind: PlaytestDecision
        consumes_turn = False
        if node["kind"] == "opening":
            kind = "intro"
            result_state, _, blocks = await narrate_scenario_intro(
                llm, self.document, self.state, context, text, number, **params,
            )
            edge = v2_find_transition(self.document, node["id"], ready=True)
        else:
            decision = await request_scenario_decision(llm, self.document, scenario, round_row, context, **params)
            kind = decision["kind"]
            if kind == "clarification":
                _, blocks = await narrate_scenario_clarification(llm, context, decision, **params)
            elif kind == "impossible":
                blocks = [{"role": "narration", "text": decision["narration"]},
                          turn_goal_prompt(self.document, self.state)]
            else:
                if kind == "check":
                    difficulty = decision["difficulty"]
                    check = resolve_check(dice, 10, False, difficulty)
                    assert check.natural is not None and check.total is not None
                    roll = PlaytestRoll(
                        trait=decision["trait"], natural=check.natural, total=check.total, difficulty=difficulty,
                        success=check.success, critical=check.critical, critical_failure=check.critical_failure,
                    )
                roll_context = {**roll.model_dump(), "actor_name": _HERO_NAME, "modifier": 0} if roll else None
                result_state, _, blocks = await narrate_scenario_action(
                    llm, self.document, self.state, context, decision, roll_context,
                    card, number, **params,
                )
                if roll and decision.get("narration"):
                    blocks.insert(0, {"role": "narration", "text": decision["narration"]})
                approach = decision["approach_id"]
                outcome = "success" if result_state["history"][-1]["success"] else "failure"
                edge = v2_find_transition(self.document, node["id"], approach_id=approach, outcome=outcome)
                consumes_turn = True
        transition = None
        if edge:
            destination = v2_nodes_index(self.document)[edge["to_node_id"]][1]
            transition = PlaytestTransition(
                id=edge["id"], from_title=node["title"], to_title=destination["title"],
                approach_id=approach, outcome=outcome,
            )
        self.state = result_state
        self.step = number
        self.turns_played += consumes_turn
        self.recent = [*self.recent[-7:], f"Игроки: {text[:500]}\nМастер: {journal_text(blocks)[-1500:]}"]
        self.last_text = text
        self.last_result = self.view(blocks, transition=transition, roll=roll, decision=kind)
        return self.last_result


class NodePlaytests:
    def __init__(self) -> None:
        self._runs: dict[str, NodePlaytest] = {}

    def _prune(self) -> None:
        cutoff = monotonic() - _TTL
        for run in list(self._runs.values()):
            if not run.busy and run.touched < cutoff:
                self._runs.pop(run.id)

    def start(self, project_id: str, owner_id: str, document: dict, node_id: str) -> PlaytestView:
        self._prune()
        mine = [run for run in self._runs.values() if run.owner_id == owner_id]
        if len(mine) >= _MAX_PER_AUTHOR:
            self._evict(mine)
        if len(self._runs) >= _MAX_RUNS:
            self._evict(self._runs.values())
        number, node = v2_nodes_index(document)[node_id]
        state = build_initial_state(document)
        if node["kind"] != "opening":
            locations = node.get("location_ids") or []
            if locations and state["location_id"] not in locations:
                state["location_id"] = locations[0]
            state.update(node_id=node_id, turn_number=number, intro_completed=True, party_name="Тестовый отряд")
        run = NodePlaytest(project_id, owner_id, document, state)
        view = run.opening()
        self._runs[run.id] = run
        return view

    def _evict(self, runs: Iterable[NodePlaytest]) -> None:
        oldest = min((run for run in runs if not run.busy), key=lambda run: run.touched, default=None)
        if oldest is None:
            raise Conflict("слишком много активных симуляций; дождитесь окончания хода")
        self._runs.pop(oldest.id)

    def get(self, project_id: str, owner_id: str, run_id: str) -> NodePlaytest:
        self._prune()
        run = self._runs.get(run_id)
        if run is None or (run.project_id, run.owner_id) != (project_id, owner_id):
            raise NotFound("симуляция недоступна; запустите её заново")
        return run
