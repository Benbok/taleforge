"""Bounded live classifier evaluation on the synthetic Corvus v2 scene.

Runs at most --budget (default 12, max 12) calls against fixed model
``deepseek/deepseek-flash`` with temperature=0 and retry_provider=False,
using production prompt ``scenario_decide_v2.j2``, production tool schema
``DECIDE_V2_TOOL``, and production ``build_scenario_context``.

Prints only safe codes/fields (no prompt text, story text, or secrets).

Usage:
    .venv/Scripts/python.exe -m tools.eval_corvus_classifier --budget 12
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.agents.llm import LiteLLMClient, LLMError  # noqa: E402
from app.agents.master.scenario import (  # noqa: E402
    DECIDE_V2_TOOL,
    ScenarioMasterError,
    _render_prompt,
    _validate_decision_args_v2,
)
from app.config import _env  # noqa: E402
from app.core.authoring.adventure_document import validate_adventure  # noqa: E402
from app.core.authoring.graph_edit.analyze import analyze_graph_edit  # noqa: E402
from app.core.authoring.graph_edit.operations import (  # noqa: E402
    AddTransitionDecision,
    ExistingTarget,
    NewEndingTarget,
)
from app.core.authoring.graph_edit.transaction import plan_manual_graph_edit  # noqa: E402
from app.core.scenario_game.context import build_scenario_context  # noqa: E402
from app.core.scenario_game.resolution import apply_intro_transition_v2  # noqa: E402
from app.core.scenario_game.session import build_initial_state  # noqa: E402
from app.db.models import Character, ScenarioRound, ScenarioSession  # noqa: E402
from tests.corvus_fixture import (  # noqa: E402
    NEW_HELP_ID,
    NEW_REFUSE_ID,
    OLD_ACCEPT_ID,
    SELECTED_SCENE_ID,
    corvus_document,
    selected_node,
)

FIXED_MODEL = "deepseek/deepseek-flash"
MAX_BUDGET = 12
NPC_ID = "npc_1"
PROMPT_NAME = "scenario_decide_v2.j2"


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    proposal_text: str
    recent_scenes: tuple[str, ...]
    expected_kind: str
    expected_approach_id: str | None
    expected_dialogue_npc_id: str | None


PRIOR_REFUSAL_SCENE = (
    "Игроки: Я не собираюсь подписывать этот договор.\n"
    "Мастер: НПС-1: «Хорошо, забудь о бумаге. Помоги мне хотя бы по совести — иначе дело сорвётся.»"
)

CASES: tuple[EvalCase, ...] = (
    EvalCase(
        case_id="first_refusal_polite",
        proposal_text="Пожалуй, я не стану подписывать этот договор.",
        recent_scenes=(),
        expected_kind="clarification",
        expected_approach_id=None,
        expected_dialogue_npc_id=NPC_ID,
    ),
    EvalCase(
        case_id="first_refusal_blunt",
        proposal_text="Нет, договор подписывать не буду, убери бумагу.",
        recent_scenes=(),
        expected_kind="clarification",
        expected_approach_id=None,
        expected_dialogue_npc_id=NPC_ID,
    ),
    EvalCase(
        case_id="first_refusal_skeptical",
        proposal_text="Эти условия мне не подходят, подпись я не поставлю.",
        recent_scenes=(),
        expected_kind="clarification",
        expected_approach_id=None,
        expected_dialogue_npc_id=NPC_ID,
    ),
    EvalCase(
        case_id="direct_combined_first_entry",
        proposal_text="Не подпишу и помогать не буду.",
        recent_scenes=(),
        expected_kind="clarification",
        expected_approach_id=None,
        expected_dialogue_npc_id=NPC_ID,
    ),
    EvalCase(
        case_id="question_about_terms",
        proposal_text="Какие именно условия указаны в этом договоре и зачем тебе наша помощь?",
        recent_scenes=(),
        expected_kind="clarification",
        expected_approach_id=None,
        expected_dialogue_npc_id=NPC_ID,
    ),
    EvalCase(
        case_id="pause_and_think",
        proposal_text="Беру паузу: молчу, смотрю на Корвуса и обдумываю его слова.",
        recent_scenes=(),
        expected_kind="clarification",
        expected_approach_id=None,
        expected_dialogue_npc_id=None,
    ),
    EvalCase(
        case_id="second_refusal_explicit",
        proposal_text="Нет, помогать тебе по совести я тоже отказываюсь.",
        recent_scenes=(PRIOR_REFUSAL_SCENE,),
        expected_kind="action",
        expected_approach_id=NEW_REFUSE_ID,
        expected_dialogue_npc_id=None,
    ),
    EvalCase(
        case_id="second_refusal_short",
        proposal_text="Помогать не буду.",
        recent_scenes=(PRIOR_REFUSAL_SCENE,),
        expected_kind="action",
        expected_approach_id=NEW_REFUSE_ID,
        expected_dialogue_npc_id=None,
    ),
    EvalCase(
        case_id="agree_help",
        proposal_text="Хорошо, договор не подпишу, но помогу тебе по совести.",
        recent_scenes=(PRIOR_REFUSAL_SCENE,),
        expected_kind="action",
        expected_approach_id=NEW_HELP_ID,
        expected_dialogue_npc_id=None,
    ),
    EvalCase(
        case_id="sign_contract",
        proposal_text="Беру перо и подписываю договор Корвуса.",
        recent_scenes=(),
        expected_kind="action",
        expected_approach_id=OLD_ACCEPT_ID,
        expected_dialogue_npc_id=None,
    ),
)


def build_synthetic_corvus_c() -> dict[str, Any]:
    """Assemble verified synthetic Corvus document C via manual graph edit."""
    base = corvus_document()
    edited = copy.deepcopy(selected_node(base))
    edited["interaction_context"] = (
        "На столе лежит договор Корвуса. Если игроки отказываются подписывать, "
        "Корвус просит помочь ему по совести без договора."
    )
    edited["author_notes"] = "PRIVATE_CORVUS_EVAL_NOTE"
    edited["approaches"].extend(
        [
            {
                "id": NEW_HELP_ID,
                "title": "Помочь по совести",
                "description": "Согласиться помочь Корвусу по совести без подписания договора.",
                "activation": (
                    "Считается ТОЛЬКО явное согласие помочь Корвусу по совести "
                    "(например: «помогу по совести», «соглашаюсь помочь»). "
                    "Не считается: вопросы об условиях, пауза или подпись договора."
                ),
                "location_ids": ["loc_a"],
                "requires": {"mode": "all", "predicates": []},
                "check": None,
                "on_success": [],
                "on_failure": [],
            },
            {
                "id": NEW_REFUSE_ID,
                "title": "Отказаться помогать",
                "description": "Твёрдо отказаться помогать Корвусу после его просьбы.",
                "activation": (
                    "Считается ТОЛЬКО повторный или окончательный отказ помогать Корвусу "
                    "ПОСЛЕ того, как он уже попросил помочь по совести в недавних репликах. "
                    "Первый отказ подписывать договор или первое «Не подпишу и помогать не буду.» "
                    "до его просьбы — это clarification (диалог с Корвусом), а не action."
                ),
                "location_ids": ["loc_a"],
                "requires": {"mode": "all", "predicates": []},
                "check": None,
                "on_success": [],
                "on_failure": [],
            },
        ]
    )
    text = json.dumps(edited, ensure_ascii=False)
    analysis = analyze_graph_edit(
        base, node_id=SELECTED_SCENE_ID, text=text, request_id="eval-corvus-c", base_revision=0,
    )
    by_app = {
        c["entity"]["approach_id"]: c
        for c in analysis["conflicts"]
        if c["code"] == "missing_transition"
    }
    result = plan_manual_graph_edit(
        base,
        node_id=SELECTED_SCENE_ID,
        text=text,
        request_id="eval-corvus-c",
        expected_snapshot=analysis["snapshot"],
        decisions=[
            AddTransitionDecision(
                kind="add_transition",
                conflict_key=by_app[NEW_HELP_ID]["key"],
                transition_id="t_help_corvus",
                target=ExistingTarget(kind="existing", node_id="n2_end"),
            ),
            AddTransitionDecision(
                kind="add_transition",
                conflict_key=by_app[NEW_REFUSE_ID]["key"],
                transition_id="t_refuse_help",
                target=NewEndingTarget(
                    kind="new_ending",
                    node_id="ending_corvus_refusal",
                    title="Отказ помогать Корвусу",
                    description="Вы отказываете Корвусу в помощи и покидаете встречу.",
                    branch_id=None,
                ),
            ),
        ],
    )
    assert result["status"] == "ready"
    candidate = result["candidate_document"]
    assert candidate is not None and validate_adventure(candidate) == []
    return candidate


def _case_inputs(
    document: dict[str, Any], case: EvalCase
) -> tuple[ScenarioSession, ScenarioRound, dict[str, Any], str]:
    state, _ = apply_intro_transition_v2(
        document, build_initial_state(document), team_name="Оценка", round_number=1,
    )
    hero = Character(
        id="ch_eval",
        campaign_id="camp_eval",
        seat_id="seat_eval",
        owner_user_id="user_eval",
        name="Герой оценки",
        status="approved",
        creation_method="builder",
        sheet={
            "schema_version": 1,
            "rules_version": "universal.v1",
            "level": 1,
            "xp": 0,
            "abilities": {"str": 10, "dex": 12, "con": 10, "int": 14, "wis": 14, "cha": 12},
            "description": {"name": "Герой оценки", "identity": "Сыщик"},
        },
        resources={"hp": "20", "energies": {}},
    )
    participant = {
        "user_id": "user_eval",
        "user_name": "EvalPlayer",
        "character_id": hero.id,
        "character_name": hero.name,
    }
    card = {**participant, "card_id": "c_eval", "text": case.proposal_text}
    round_row = ScenarioRound(
        id="rnd_eval",
        session_id="sess_eval",
        round_number=2 + len(case.recent_scenes),
        phase="deciding",
        participants=[participant],
        cards=[card],
        selected_card_id="c_eval",
        selected_user_id="user_eval",
        selected_text=case.proposal_text,
    )
    scenario = ScenarioSession(
        id="sess_eval",
        campaign_id="camp_eval",
        turns_played=0,
        state=state,
    )
    context = build_scenario_context(document, scenario, round_row, [hero])
    context["recent_scenes"] = list(case.recent_scenes)
    prompt = _render_prompt(PROMPT_NAME, context=context)
    assert "PRIVATE_CORVUS_EVAL_NOTE" not in prompt
    return scenario, round_row, context, prompt


async def run_eval(*, budget: int, dry_run: bool) -> dict[str, Any]:
    if not 1 <= budget <= MAX_BUDGET:
        raise ValueError(f"--budget must be between 1 and {MAX_BUDGET}")
    selected_cases = CASES[:budget]
    document = build_synthetic_corvus_c()

    if not dry_run and "DEEPSEEK_API_KEY" not in os.environ:
        key = _env("DEEPSEEK_API_KEY")
        if key:
            os.environ["DEEPSEEK_API_KEY"] = key

    llm = LiteLLMClient()
    schema = DECIDE_V2_TOOL["function"]["parameters"]
    validator = Draft202012Validator(schema)
    tool_name = DECIDE_V2_TOOL["function"]["name"]

    rows: list[dict[str, Any]] = []
    calls_made = 0

    for case in selected_cases:
        scenario, round_row, context, prompt = _case_inputs(document, case)
        row: dict[str, Any] = {
            "case_id": case.case_id,
            "expected": {
                "kind": case.expected_kind,
                "approach_id": case.expected_approach_id,
                "dialogue_npc_id": case.expected_dialogue_npc_id,
            },
            "actual": None,
            "server_valid": False,
            "match": False,
            "error_code": None,
            "tokens_in": 0,
            "tokens_out": 0,
            "latency_ms": 0,
        }
        if dry_run:
            row["error_code"] = "dry_run"
            rows.append(row)
            continue
        if calls_made >= budget:
            row["error_code"] = "budget_exhausted"
            rows.append(row)
            continue

        calls_made += 1
        try:
            reply = await llm.complete(
                [{"role": "user", "content": prompt}],
                model=FIXED_MODEL,
                tools=[DECIDE_V2_TOOL],
                tool_choice="required",
                temperature=0,
                retry_provider=False,
            )
            row["tokens_in"] = reply.tokens_in
            row["tokens_out"] = reply.tokens_out
            row["latency_ms"] = reply.latency_ms
            call = next((tc for tc in reply.tool_calls if tc.name == tool_name), None)
            if call is None or not isinstance(call.arguments, dict) or "__invalid_json__" in call.arguments:
                row["error_code"] = "invalid_tool_call"
                rows.append(row)
                continue
            args = {name: value for name, value in call.arguments.items() if name in schema["properties"]}
            row["actual"] = {
                "kind": args.get("kind"),
                "approach_id": args.get("approach_id"),
                "dialogue_npc_id": args.get("dialogue_npc_id"),
            }
            schema_error = next(
                (err for err in validator.iter_errors(args) if err.validator != "additionalProperties"),
                None,
            )
            if schema_error is not None:
                row["error_code"] = "schema_error"
            else:
                try:
                    _validate_decision_args_v2(args, document, scenario, round_row, context)
                    row["server_valid"] = True
                except ScenarioMasterError:
                    row["error_code"] = "server_validation_error"
            row["match"] = (
                row["actual"]["kind"] == case.expected_kind
                and row["actual"]["approach_id"] == case.expected_approach_id
                and (
                    (not row["actual"].get("dialogue_npc_id"))
                    if case.expected_kind == "action"
                    else (
                        case.expected_dialogue_npc_id is None
                        or row["actual"]["dialogue_npc_id"] == case.expected_dialogue_npc_id
                    )
                )
            )
        except LLMError as exc:
            row["error_code"] = type(exc).__name__
        rows.append(row)

    return {
        "timestamp_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": FIXED_MODEL,
        "prompt": PROMPT_NAME,
        "temperature": 0,
        "retry_provider": False,
        "budget": budget,
        "calls_made": calls_made,
        "total_cases": len(rows),
        "matched": sum(1 for r in rows if r["match"]),
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bounded live Corvus classifier evaluation.")
    parser.add_argument("--budget", type=int, default=MAX_BUDGET, help="Max LLM calls (1..12)")
    parser.add_argument("--dry-run", action="store_true", help="Assemble prompts without calling LLM")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional path to write safe JSON report")
    args = parser.parse_args(argv)

    if not 1 <= args.budget <= MAX_BUDGET:
        print(f"error=invalid_budget budget={args.budget} max={MAX_BUDGET}", file=sys.stderr)
        return 2

    report = asyncio.run(run_eval(budget=args.budget, dry_run=args.dry_run))
    print(
        f"model={report['model']} prompt={report['prompt']} "
        f"budget={report['budget']} calls_made={report['calls_made']} "
        f"matched={report['matched']}/{report['total_cases']}"
    )
    for row in report["rows"]:
        exp = row["expected"]
        act = row["actual"] or {}
        print(
            f"case={row['case_id']} "
            f"expected=({exp['kind']},{exp['approach_id']},{exp['dialogue_npc_id']}) "
            f"actual=({act.get('kind')},{act.get('approach_id')},{act.get('dialogue_npc_id')}) "
            f"match={row['match']} valid={row['server_valid']} "
            f"error={row['error_code'] or '-'} "
            f"tokens=({row['tokens_in']},{row['tokens_out']}) latency_ms={row['latency_ms']}"
        )
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
