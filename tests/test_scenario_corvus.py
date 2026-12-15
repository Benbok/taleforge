"""Deterministic Corvus v2 scenario tests (no live LLM calls)."""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select

from app.agents.llm import ScriptedLLM
from app.agents.master.scenario import (
    decide_scenario_round,
    resolve_scenario_intro,
    resolve_scenario_round,
)
from app.core.authoring.adventure_document import validate_adventure
from app.core.authoring.graph_edit.analyze import analyze_graph_edit
from app.core.authoring.graph_edit.operations import (
    AddTransitionDecision,
    ExistingTarget,
    NewEndingTarget,
)
from app.core.authoring.graph_edit.transaction import plan_manual_graph_edit
from app.core.scenario_game.turns import (
    PHASE_AWAITING_ROLL,
    PHASE_RESOLVING,
    cast_vote,
    current_round,
    mark_scene_ready,
    roll_check,
    submit_proposal,
)
from app.db.models import Character, Message, ScenarioSession, Seat, User
from app.rules.dice import Dice
from tests.conftest import login
from tests.corvus_fixture import (
    CLUE_ID,
    NEW_HELP_ID,
    NEW_REFUSE_ID,
    OLD_ACCEPT_ID,
    OLD_PROBE_ID,
    SELECTED_SCENE_ID,
    corvus_document,
    selected_node,
)

NPC_ID = "npc_1"
HELP_TRANSITION_ID = "t_help_corvus"
REFUSE_TRANSITION_ID = "t_refuse_help"
REFUSE_ENDING_ID = "ending_corvus_refusal"
PRIVATE_AUTHOR_NOTE = "PRIVATE_CORVUS_NOTE_DO_NOT_LEAK_TO_CLASSIFIER"
SAFE_INTERACTION_CONTEXT = (
    "На столе лежит договор Корвуса. Если игроки отказываются подписывать, "
    "Корвус просит помочь ему по совести без договора."
)
HELP_ACTIVATION = (
    "Считается ТОЛЬКО явное согласие помочь Корвусу по совести "
    "(например: «помогу по совести», «соглашаюсь помочь»). "
    "Не считается: вопросы об условиях, пауза или подпись договора."
)
REFUSE_ACTIVATION = (
    "Считается ТОЛЬКО повторный или окончательный отказ помогать Корвусу "
    "ПОСЛЕ того, как он попросил помочь по совести. "
    "Первый отказ подписывать договор или первое «Не подпишу и помогать не буду.» "
    "до его просьбы — это clarification (диалог с Корвусом), а не action."
)


class _FakeClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 12, 14, 15, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


def _run(coro):
    return asyncio.run(coro)


def build_corvus_candidate_c() -> tuple[dict, dict]:
    """Build verified candidate document C from corvus_document() via plan_manual_graph_edit."""
    base = corvus_document()
    before = copy.deepcopy(base)

    edited_node = copy.deepcopy(selected_node(base))
    edited_node["interaction_context"] = SAFE_INTERACTION_CONTEXT
    edited_node["author_notes"] = PRIVATE_AUTHOR_NOTE
    edited_node["approaches"].extend(
        [
            {
                "id": NEW_HELP_ID,
                "title": "Помочь по совести",
                "description": "Согласиться помочь Корвусу по совести без подписания договора.",
                "activation": HELP_ACTIVATION,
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
                "activation": REFUSE_ACTIVATION,
                "location_ids": ["loc_a"],
                "requires": {"mode": "all", "predicates": []},
                "check": None,
                "on_success": [],
                "on_failure": [],
            },
        ]
    )

    text = json.dumps(edited_node, ensure_ascii=False)
    analysis = analyze_graph_edit(
        base,
        node_id=SELECTED_SCENE_ID,
        text=text,
        request_id="corvus-pr6-c",
        base_revision=0,
    )
    conflicts_by_approach = {
        c["entity"]["approach_id"]: c
        for c in analysis["conflicts"]
        if c["code"] == "missing_transition"
    }
    assert set(conflicts_by_approach) == {NEW_HELP_ID, NEW_REFUSE_ID}

    decisions = [
        AddTransitionDecision(
            kind="add_transition",
            conflict_key=conflicts_by_approach[NEW_HELP_ID]["key"],
            transition_id=HELP_TRANSITION_ID,
            target=ExistingTarget(kind="existing", node_id="n2_end"),
        ),
        AddTransitionDecision(
            kind="add_transition",
            conflict_key=conflicts_by_approach[NEW_REFUSE_ID]["key"],
            transition_id=REFUSE_TRANSITION_ID,
            target=NewEndingTarget(
                kind="new_ending",
                node_id=REFUSE_ENDING_ID,
                title="Отказ помогать Корвусу",
                description="Вы отказываете Корвусу в помощи и покидаете встречу.",
                branch_id=None,
            ),
        ),
    ]
    result = plan_manual_graph_edit(
        base,
        node_id=SELECTED_SCENE_ID,
        text=text,
        request_id="corvus-pr6-c",
        expected_snapshot=analysis["snapshot"],
        decisions=decisions,
    )
    assert result["status"] == "ready", result
    assert base == before
    candidate = result["candidate_document"]
    assert candidate is not None
    assert validate_adventure(candidate) == []
    return before, candidate


def _setup_corvus_session(client, admin, root, document: dict):
    draft_id = str(uuid4())
    put = client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        json={"expected_revision": 0, "document": document},
        headers=admin,
    )
    assert put.status_code == 200, put.text
    proj = client.post(
        f"/api/author/adventure-drafts/{draft_id}/project",
        json={"expected_revision": 1},
        headers=admin,
    )
    assert proj.status_code == 200, proj.text
    created = client.post(
        f"/api/author/projects/{proj.json()['project_id']}/scenario-games",
        json={
            "request_key": f"corvus-{uuid4()}",
            "collect_duration_sec": 30,
            "voting_duration_sec": 20,
            "roll_duration_sec": 15,
            "players": 2,
            "owner_plays": True,
        },
        headers=admin,
    )
    assert created.status_code == 201, created.text
    campaign_id = created.json()["campaign_id"]

    inv = client.post(f"/api/campaigns/{campaign_id}/invites", json={"max_uses": 1}, headers=admin)
    assert inv.status_code == 201
    mate_name = f"CorvusMate_{uuid4().hex[:6]}"
    p2 = client.post(
        "/api/admin/users",
        json={"name": mate_name, "password": "secret1", "platform_role": "player"},
        headers=root,
    )
    assert p2.status_code == 201
    p2_headers = login(client, mate_name, "secret1")
    assert client.post(f"/api/invites/{inv.json()['token']}/accept", headers=p2_headers).status_code == 200

    async def insert_heroes_and_ids():
        async with client.app.state.sessionmaker() as db:
            u1 = (await db.scalar(select(User).where(User.name == "Arty"))).id
            u2 = (await db.scalar(select(User).where(User.name == mate_name))).id
            for uid, uname in ((u1, "Arty"), (u2, mate_name)):
                seat = await db.scalar(
                    select(Seat).where(Seat.campaign_id == campaign_id, Seat.user_id == uid)
                )
                db.add(
                    Character(
                        campaign_id=campaign_id,
                        seat_id=seat.id,
                        owner_user_id=uid,
                        name=f"Герой {uname}",
                        status="approved",
                        creation_method="builder",
                        sheet={
                            "schema_version": 1,
                            "rules_version": "universal.v1",
                            "level": 1,
                            "xp": 0,
                            "abilities": {"str": 10, "dex": 12, "con": 10, "int": 14, "wis": 14, "cha": 12},
                            "description": {"name": f"Герой {uname}", "identity": "Сыщик"},
                        },
                        resources={"hp": "20", "energies": {}},
                    )
                )
            await db.commit()
            return u1, u2

    u1, u2 = _run(insert_heroes_and_ids())
    started = client.post(f"/api/campaigns/{campaign_id}/session/start", headers=admin)
    assert started.status_code == 200, started.text

    async def ready_and_session():
        async with client.app.state.sessionmaker() as db:
            sc = await db.scalar(select(ScenarioSession).where(ScenarioSession.campaign_id == campaign_id))
            await mark_scene_ready(db, campaign_id, u1, 1)
            await mark_scene_ready(db, campaign_id, u2, 1)
            await db.commit()
            return sc.id

    scenario_id = _run(ready_and_session())
    return campaign_id, scenario_id, u1, u2


def _submit_winning_proposal(
    maker, cid: str, sid: str, u1: str, u2: str, round_number: int, text: str, clock: _FakeClock
):
    async def _do():
        async with maker() as db:
            if round_number > 1:
                await mark_scene_ready(db, cid, u1, round_number, now_fn=clock)
                await mark_scene_ready(db, cid, u2, round_number, now_fn=clock)
            row = await current_round(db, sid, round_number)
            row.deadline_at = clock() + timedelta(seconds=30)
            await submit_proposal(db, cid, u1, round_number, text, now_fn=clock)
            await submit_proposal(db, cid, u2, round_number, text, now_fn=clock)
            await cast_vote(db, cid, u1, round_number, f"c_{u1}", now_fn=clock)
            await cast_vote(db, cid, u2, round_number, f"c_{u1}", now_fn=clock)
            await db.commit()

    _run(_do())


def _enter_corvus_scene(client, admin, root, candidate: dict, clock: _FakeClock):
    cid, sid, u1, u2 = _setup_corvus_session(client, admin, root, candidate)
    maker = client.app.state.sessionmaker
    _submit_winning_proposal(maker, cid, sid, u1, u2, 1, "Отряд Совы", clock)
    intro_llm = ScriptedLLM([{"tool_calls": [("submit_scenario_intro", {"intro_text": "Вы встречаете Корвуса."})]}])
    sc, next_round = _run(resolve_scenario_intro(maker, cid, intro_llm, now_fn=clock))
    assert sc is not None and next_round is not None
    assert sc.state["node_id"] == SELECTED_SCENE_ID
    assert sc.state["turn_number"] == 1
    assert sc.turns_played == 0
    return cid, sid, u1, u2, maker, sc


def _journal_for_round(maker, cid: str, sid: str, round_number: int):
    async def _fetch():
        async with maker() as db:
            row = await current_round(db, sid, round_number)
            entries = await db.scalars(
                select(Message).where(Message.campaign_id == cid).order_by(Message.seq.desc())
            )
            msg = next(m for m in entries if m.data.get("round_number") == round_number)
            return row, msg.data["journal"]

    return _run(_fetch())


def test_corvus_candidate_c_valid_and_preserves_existing_entities():
    before, candidate = build_corvus_candidate_c()
    assert validate_adventure(candidate) == []
    assert before == corvus_document()

    scene = selected_node(candidate)
    approach_ids = [ap["id"] for ap in scene["approaches"]]
    assert approach_ids == [OLD_ACCEPT_ID, OLD_PROBE_ID, NEW_HELP_ID, NEW_REFUSE_ID]
    assert all(ap["check"] is None for ap in scene["approaches"] if ap["id"] in {NEW_HELP_ID, NEW_REFUSE_ID})
    assert scene.get("fallback") is not None
    assert scene["clue_ids"] == [CLUE_ID]
    assert candidate["adventure"]["clues"] == before["adventure"]["clues"]

    old_ids = {t["id"] for t in before["adventure"]["transitions"]}
    new_transitions = {t["id"]: t for t in candidate["adventure"]["transitions"]}
    assert old_ids <= set(new_transitions)
    assert new_transitions[HELP_TRANSITION_ID] == {
        "id": HELP_TRANSITION_ID,
        "from_node_id": SELECTED_SCENE_ID,
        "to_node_id": "n2_end",
        "trigger": {"kind": "approach", "approach_id": NEW_HELP_ID, "outcome": "success"},
    }
    assert new_transitions[REFUSE_TRANSITION_ID] == {
        "id": REFUSE_TRANSITION_ID,
        "from_node_id": SELECTED_SCENE_ID,
        "to_node_id": REFUSE_ENDING_ID,
        "trigger": {"kind": "approach", "approach_id": NEW_REFUSE_ID, "outcome": "success"},
    }
    turn2_nodes = {n["id"]: n for n in candidate["adventure"]["turns"][2]["nodes"]}
    assert turn2_nodes[REFUSE_ENDING_ID]["kind"] == "ending"
    assert turn2_nodes[REFUSE_ENDING_ID]["title"] == "Отказ помогать Корвусу"


def test_corvus_first_refusal_and_second_refusal_flow(client, admin, root):
    _, candidate = build_corvus_candidate_c()
    clock = _FakeClock()
    cid, sid, u1, u2, maker, initial = _enter_corvus_scene(client, admin, root, candidate, clock)
    state_before = copy.deepcopy(initial.state)

    # Round 2: first refusal -> clarification with NPC_ID
    first_refusal = "Я не собираюсь подписывать этот договор."
    _submit_winning_proposal(maker, cid, sid, u1, u2, 2, first_refusal, clock)
    npc_reply = "Хорошо, забудь о бумаге. Помоги мне хотя бы по совести — иначе дело сорвётся."
    first_llm = ScriptedLLM(
        [
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision_v2",
                        {
                            "kind": "clarification",
                            "dialogue_npc_id": NPC_ID,
                            "action_summary": "Игрок отказывается подписывать договор.",
                        },
                    )
                ]
            },
            {"tool_calls": [("submit_scenario_clarification_v2", {"text": npc_reply})]},
        ]
    )
    decided_r2 = _run(decide_scenario_round(maker, cid, first_llm, now_fn=clock))
    assert decided_r2 is not None and decided_r2.phase == PHASE_RESOLVING and decided_r2.roll_result is None
    sc_r2, r3 = _run(resolve_scenario_round(maker, cid, first_llm, now_fn=clock))
    assert sc_r2 is not None and r3 is not None and r3.round_number == 3
    assert sc_r2.state == state_before
    assert sc_r2.state["node_id"] == SELECTED_SCENE_ID
    assert sc_r2.state["turn_number"] == 1
    assert sc_r2.turns_played == 0

    classifier_messages_r2 = str(first_llm.requests[0]["messages"])
    assert PRIVATE_AUTHOR_NOTE not in classifier_messages_r2
    assert SAFE_INTERACTION_CONTEXT in classifier_messages_r2
    assert HELP_ACTIVATION in classifier_messages_r2
    assert REFUSE_ACTIVATION in classifier_messages_r2

    r2_row, r2_journal = _journal_for_round(maker, cid, sid, 2)
    assert r2_row is not None and r2_row.roll_result is None and not r2_row.turn_consumed
    assert [(b["role"], b["text"]) for b in r2_journal] == [
        ("hero", first_refusal),
        ("npc", f"«{npc_reply}»"),
    ]
    assert r2_journal[1]["speaker_id"] == NPC_ID

    # Round 3: follow-up clarification check + context inspection, then Round 4: second refusal -> action
    followup_question = "А почему ты сам не можешь справиться?"
    _submit_winning_proposal(maker, cid, sid, u1, u2, 3, followup_question, clock)
    followup_reply = "Мне не хватает людей на месте, поэтому прошу тебя вмешаться."
    followup_llm = ScriptedLLM(
        [
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision_v2",
                        {
                            "kind": "clarification",
                            "dialogue_npc_id": NPC_ID,
                            "action_summary": "Игрок уточняет причину просьбы Корвуса.",
                        },
                    )
                ]
            },
            {"tool_calls": [("submit_scenario_clarification_v2", {"text": followup_reply})]},
        ]
    )
    _run(decide_scenario_round(maker, cid, followup_llm, now_fn=clock))
    sc_r3, r4 = _run(resolve_scenario_round(maker, cid, followup_llm, now_fn=clock))
    assert sc_r3 is not None and r4 is not None and r4.round_number == 4
    assert sc_r3.state["node_id"] == SELECTED_SCENE_ID
    assert sc_r3.state["turn_number"] == 1
    assert sc_r3.turns_played == 0

    classifier_messages_r3 = str(followup_llm.requests[0]["messages"])
    assert first_refusal in classifier_messages_r3
    assert npc_reply in classifier_messages_r3
    assert HELP_ACTIVATION in classifier_messages_r3
    assert REFUSE_ACTIVATION in classifier_messages_r3
    assert SAFE_INTERACTION_CONTEXT in classifier_messages_r3
    assert PRIVATE_AUTHOR_NOTE not in classifier_messages_r3

    # Round 4: second refusal -> action with NEW_REFUSE_ID and verbatim quote
    second_refusal = "Нет, помогать тебе по совести я тоже отказываюсь."
    _submit_winning_proposal(maker, cid, sid, u1, u2, 4, second_refusal, clock)
    refuse_llm = ScriptedLLM(
        [
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision_v2",
                        {
                            "kind": "action",
                            "approach_id": NEW_REFUSE_ID,
                            "action_quote": "помогать тебе по совести я тоже отказываюсь",
                            "action_summary": "Игрок твёрдо отказывается помогать Корвусу.",
                        },
                    )
                ]
            },
            {
                "tool_calls": [
                    (
                        "submit_scenario_resolution_v2",
                        {"outcome_text": "Корвус молча убирает бумаги и отступает в тень."},
                    )
                ]
            },
        ]
    )
    decided_r4 = _run(decide_scenario_round(maker, cid, refuse_llm, now_fn=clock))
    assert decided_r4 is not None
    assert decided_r4.phase == PHASE_RESOLVING
    assert decided_r4.decision["kind"] == "obvious"
    assert decided_r4.roll_result is None

    classifier_messages_r4 = str(refuse_llm.requests[0]["messages"])
    assert PRIVATE_AUTHOR_NOTE not in classifier_messages_r4
    assert followup_question in classifier_messages_r4
    assert followup_reply in classifier_messages_r4

    sc_end, next_none = _run(resolve_scenario_round(maker, cid, refuse_llm, now_fn=clock))
    assert next_none is None
    assert sc_end is not None and sc_end.status == "finished"
    assert sc_end.ending_id == REFUSE_ENDING_ID
    assert sc_end.state["node_id"] == REFUSE_ENDING_ID
    assert sc_end.state["turn_number"] == 2
    assert sc_end.turns_played == 1
    assert len(sc_end.state["history"]) == 2
    assert sc_end.state["history"][-1]["node_id"] == SELECTED_SCENE_ID
    assert sc_end.state["history"][-1]["approach_id"] == NEW_REFUSE_ID
    assert sc_end.state["history"][-1]["success"] is True
    assert sc_end.state["history"][-1]["round_number"] == 4

    r4_row, r4_journal = _journal_for_round(maker, cid, sid, 4)
    assert r4_row is not None and r4_row.roll_result is None and r4_row.turn_consumed
    assert r4_row.resolution["transitioned_to"] == REFUSE_ENDING_ID
    assert any(b["text"] == "Корвус молча убирает бумаги и отступает в тень." for b in r4_journal)
    assert any("Отказ помогать Корвусу" in b["text"] for b in r4_journal)


def test_corvus_direct_combined_refusal_stays_clarification_on_first_entry(client, admin, root):
    _, candidate = build_corvus_candidate_c()
    clock = _FakeClock()
    cid, sid, u1, u2, maker, initial = _enter_corvus_scene(client, admin, root, candidate, clock)
    state_before = copy.deepcopy(initial.state)

    direct_phrase = "Не подпишу и помогать не буду."
    _submit_winning_proposal(maker, cid, sid, u1, u2, 2, direct_phrase, clock)
    llm = ScriptedLLM(
        [
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision_v2",
                        {
                            "kind": "clarification",
                            "dialogue_npc_id": NPC_ID,
                            "action_summary": "Первая реплика с отказом до уточняющего ответа Корвуса.",
                        },
                    )
                ]
            },
            {
                "tool_calls": [
                    (
                        "submit_scenario_clarification_v2",
                        {"text": "Постой, выслушай сначала: мне нужна помощь по совести, а не подпись."},
                    )
                ]
            },
        ]
    )
    decided = _run(decide_scenario_round(maker, cid, llm, now_fn=clock))
    assert decided is not None and decided.phase == PHASE_RESOLVING and decided.roll_result is None
    sc_after, next_round = _run(resolve_scenario_round(maker, cid, llm, now_fn=clock))
    assert sc_after is not None and next_round is not None and next_round.round_number == 3
    assert sc_after.state == state_before
    assert sc_after.state["node_id"] == SELECTED_SCENE_ID
    assert sc_after.state["turn_number"] == 1
    assert sc_after.turns_played == 0

    classifier_messages = str(llm.requests[0]["messages"])
    assert PRIVATE_AUTHOR_NOTE not in classifier_messages
    assert SAFE_INTERACTION_CONTEXT in classifier_messages
    assert REFUSE_ACTIVATION in classifier_messages


def test_corvus_control_help_and_sign_continue_to_n2_end(client, admin, root, monkeypatch):
    _, candidate = build_corvus_candidate_c()

    # Control A: agree to help (NEW_HELP_ID, no roll -> n2_end)
    clock_help = _FakeClock()
    cid_h, sid_h, u1_h, u2_h, maker_h, _ = _enter_corvus_scene(client, admin, root, candidate, clock_help)
    _submit_winning_proposal(maker_h, cid_h, sid_h, u1_h, u2_h, 2, "Хорошо, помогу по совести.", clock_help)
    help_llm = ScriptedLLM(
        [
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision_v2",
                        {
                            "kind": "action",
                            "approach_id": NEW_HELP_ID,
                            "action_quote": "помогу по совести",
                            "action_summary": "Игрок соглашается помочь Корвусу по совести.",
                        },
                    )
                ]
            },
            {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Корвус кивает с облегчением."})]},
        ]
    )
    decided_h = _run(decide_scenario_round(maker_h, cid_h, help_llm, now_fn=clock_help))
    assert decided_h is not None and decided_h.decision["kind"] == "obvious" and decided_h.roll_result is None
    sc_h_end, next_h = _run(resolve_scenario_round(maker_h, cid_h, help_llm, now_fn=clock_help))
    assert next_h is None and sc_h_end is not None
    assert sc_h_end.status == "finished"
    assert sc_h_end.ending_id == "n2_end"
    assert sc_h_end.state["node_id"] == "n2_end"
    assert sc_h_end.state["turn_number"] == 2
    assert sc_h_end.turns_played == 1

    # Control B: sign contract (OLD_ACCEPT_ID, deterministic roll -> n2_end)
    clock_sign = _FakeClock()
    cid_s, sid_s, u1_s, u2_s, maker_s, _ = _enter_corvus_scene(client, admin, root, candidate, clock_sign)
    _submit_winning_proposal(maker_s, cid_s, sid_s, u1_s, u2_s, 2, "Подписываю договор Корвуса.", clock_sign)
    sign_llm = ScriptedLLM(
        [
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision_v2",
                        {
                            "kind": "action",
                            "approach_id": OLD_ACCEPT_ID,
                            "action_quote": "Подписываю договор",
                            "action_summary": "Игрок подписывает договор Корвуса.",
                            "risk": "Условия могут связать отряд.",
                        },
                    )
                ]
            },
            {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Договор скреплён подписью."})]},
        ]
    )
    decided_s = _run(decide_scenario_round(maker_s, cid_s, sign_llm, now_fn=clock_sign))
    assert decided_s is not None
    assert decided_s.phase == PHASE_AWAITING_ROLL
    assert decided_s.decision["kind"] == "check"
    assert decided_s.decision["approach_id"] == OLD_ACCEPT_ID

    monkeypatch.setattr(Dice, "d20", lambda self: 20)

    async def do_roll():
        async with maker_s() as db:
            await roll_check(db, cid_s, u1_s, 2, now_fn=clock_sign)
            await db.commit()

    _run(do_roll())
    sc_s_end, next_s = _run(resolve_scenario_round(maker_s, cid_s, sign_llm, now_fn=clock_sign))
    assert next_s is None and sc_s_end is not None
    assert sc_s_end.status == "finished"
    assert sc_s_end.ending_id == "n2_end"
    assert sc_s_end.state["node_id"] == "n2_end"
    assert sc_s_end.state["turn_number"] == 2
    assert sc_s_end.turns_played == 1
    assert "item_1" in sc_s_end.state["inventories"][next(iter(sc_s_end.state["inventories"]))]
