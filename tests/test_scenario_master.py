import asyncio
import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.agents.llm import ScriptedLLM
from app.agents.master.scenario import (
    ScenarioMasterError,
    decide_scenario_round,
    narrate_scenario_clarification,
    resolve_scenario_intro,
    resolve_scenario_round,
)
from app.core.scenario_game.resolution import ResolutionError
from app.core.scenario_game.turns import (
    PHASE_DECIDING,
    PHASE_RESOLVING,
    advance_due_round,
    cast_vote,
    current_round,
    mark_scene_ready,
    roll_check,
    submit_proposal,
)
from app.db.models import Campaign, Character, Message, ScenarioSession, Seat, User
from app.rules.dice import Dice
from tests.conftest import login


def example_v2():
    path = Path(__file__).resolve().parents[1] / "web/src/author/adventure/adventure-v2.example.json"
    return json.loads(path.read_text(encoding="utf-8"))


class FakeClock:
    def __init__(self):
        self.current = datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC)

    def __call__(self):
        return self.current

    def advance(self, seconds: int):
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


def _run(coro):
    return asyncio.run(coro)


def _create_hero(client, headers, campaign_id: str, name: str, *, wis=14, cha=12):
    async def insert_hero():
        async with client.app.state.sessionmaker() as db:
            user = await db.scalar(select(User).where(User.name == name))
            seat = await db.scalar(
                select(Seat).where(Seat.campaign_id == campaign_id, Seat.user_id == user.id)
            )
            ch = Character(
                campaign_id=campaign_id,
                seat_id=seat.id,
                owner_user_id=user.id,
                name=f"Герой {name}",
                status="approved",
                creation_method="builder",
                sheet={
                    "schema_version": 1,
                    "rules_version": "universal.v1",
                    "level": 1,
                    "xp": 0,
                    "abilities": {"str": 10, "dex": 12, "con": 10, "int": 10, "wis": wis, "cha": cha},
                    "description": {"name": f"Герой {name}", "identity": "Следопыт"},
                },
                resources={"hp": "20", "energies": {}},
            )
            db.add(ch)
            await db.commit()
            return ch.id

    return _run(insert_hero())


def _setup_two_player_scenario(client, admin, root, *, document=None):
    doc = document or example_v2()
    draft_id = str(uuid4())
    put = client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        json={"expected_revision": 0, "document": doc},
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
            "request_key": f"m-{uuid4()}",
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
    p2 = client.post(
        "/api/admin/users",
        json={"name": "Mate", "password": "secret1", "platform_role": "player"},
        headers=root,
    )
    assert p2.status_code == 201
    p2_headers = login(client, "Mate", "secret1")
    assert client.post(f"/api/invites/{inv.json()['token']}/accept", headers=p2_headers).status_code == 200

    h1 = _create_hero(client, admin, campaign_id, "Arty", wis=16, cha=10)
    h2 = _create_hero(client, p2_headers, campaign_id, "Mate", wis=10, cha=16)

    started = client.post(f"/api/campaigns/{campaign_id}/session/start", headers=admin)
    assert started.status_code == 200, started.text

    async def get_ids():
        async with client.app.state.sessionmaker() as db:
            u1 = (await db.scalar(select(User).where(User.name == "Arty"))).id
            u2 = (await db.scalar(select(User).where(User.name == "Mate"))).id
            sc = await db.scalar(select(ScenarioSession).where(ScenarioSession.campaign_id == campaign_id))
            await mark_scene_ready(db, campaign_id, u1, 1)
            await mark_scene_ready(db, campaign_id, u2, 1)
            await db.commit()
            return u1, u2, sc.id

    u1, u2, scenario_id = _run(get_ids())
    return campaign_id, scenario_id, u1, u2, h1, h2


def test_intro_integration_respects_heroes_team_name_and_optional_guide_npc(client, admin):
    # Test both guide_npc_id present ('harbor_master') and guide_npc_id=None (narrator-led).
    for guide_npc_id in ("harbor_master", None):
        doc = copy.deepcopy(example_v2())
        doc["adventure"]["turns"][0]["nodes"][0]["guide_npc_id"] = guide_npc_id
        draft_id = str(uuid4())
        assert client.put(
            f"/api/author/adventure-drafts/{draft_id}",
            json={"expected_revision": 0, "document": doc},
            headers=admin,
        ).status_code == 200
        proj = client.post(
            f"/api/author/adventure-drafts/{draft_id}/project",
            json={"expected_revision": 1},
            headers=admin,
        )
        assert proj.status_code == 200
        created = client.post(
            f"/api/author/projects/{proj.json()['project_id']}/scenario-games",
            json={
                "request_key": f"intro-{guide_npc_id}",
                "collect_duration_sec": 30,
                "voting_duration_sec": 30,
                "roll_duration_sec": 30,
                "players": 1,
                "owner_plays": True,
            },
            headers=admin,
        )
        assert created.status_code == 201
        cid = created.json()["campaign_id"]

        async def setup_hero_and_start(target_cid):
            async with client.app.state.sessionmaker() as db:
                c = await db.get(Campaign, target_cid)
                seat = await db.scalar(select(Seat).where(Seat.campaign_id == target_cid, Seat.user_id == c.owner_id))
                db.add(
                    Character(
                        campaign_id=target_cid,
                        seat_id=seat.id,
                        owner_user_id=c.owner_id,
                        name="Торгрим Каменщик",
                        status="approved",
                        creation_method="builder",
                        sheet={
                            "schema_version": 1,
                            "rules_version": "universal.v1",
                            "level": 1,
                            "xp": 0,
                            "abilities": {"str": 16, "dex": 10, "con": 14, "int": 10, "wis": 12, "cha": 10},
                            "description": {"name": "Торгрим Каменщик", "identity": "Дварф-камнетёс"},
                        },
                    )
                )
                await db.commit()

        asyncio.run(setup_hero_and_start(cid))
        assert client.post(f"/api/campaigns/{cid}/session/start", headers=admin).status_code == 200

        async def submit_team_name(target_cid):
            async with client.app.state.sessionmaker() as db:
                sc = await db.scalar(select(ScenarioSession).where(ScenarioSession.campaign_id == target_cid))
                c = await db.get(Campaign, target_cid)
                await mark_scene_ready(db, target_cid, c.owner_id, 1)
                rnd = await submit_proposal(db, target_cid, c.owner_id, 1, "Сыны Наковальни")
                assert rnd.phase == PHASE_DECIDING
                state_before = copy.deepcopy(sc.state)
                await db.commit()
                return state_before

        state_before = asyncio.run(submit_team_name(cid))
        llm_intro = ScriptedLLM(
            [
                {
                    "tool_calls": [
                        (
                            "submit_scenario_intro",
                            {
                                "npc_lines": (
                                    [{"speaker": "Смотритель Корнель", "text": "Сыны Наковальни, заходите."}]
                                    if guide_npc_id
                                    else []
                                ),
                                "intro_text": "Отряд «Сыны Наковальни» и Торгрим Каменщик выходят к причалу.",
                            },
                        )
                    ]
                }
            ]
        )
        if not guide_npc_id:
            llm_intro = ScriptedLLM([{"text": "Ответ без текста сцены"}] * 2)
        sc_after, next_round = asyncio.run(
            resolve_scenario_intro(client.app.state.sessionmaker, cid, llm_intro)
        )
        assert sc_after is not None
        assert next_round is not None and next_round.round_number == 2
        assert sc_after.turns_played == 0
        assert sc_after.state["intro_completed"] is True
        assert sc_after.state["party_name"] == "Сыны Наковальни"
        assert sc_after.state["node_id"] == "n1_tower_foot"
        for key in ("location_id", "passages", "revealed_clue_ids", "npcs", "inventories"):
            assert sc_after.state[key] == state_before[key]
        sent_prompt = llm_intro.requests[0]["messages"][0]["content"]
        assert "Сыны Наковальни" in sent_prompt
        assert "Торгрим Каменщик" in sent_prompt
        assert "НЕ пересказывай дословно" in sent_prompt
        if guide_npc_id:
            assert "Смотритель Корнель" in sent_prompt
        else:
            assert "Ведущего NPC у входа нет" in sent_prompt
            assert len(llm_intro.requests) == 2


def test_v2_disallows_disconnected_moves_and_checks_retry_history():
    from types import SimpleNamespace

    from app.agents.master.scenario import ScenarioMasterError, _validate_decision_args_v2
    from app.core.scenario_game.resolution import apply_intro_transition_v2, apply_resolution_v2
    from app.core.scenario_game.session import build_initial_state
    from tests.test_adventure_drafts import technical_v2_graph

    document = technical_v2_graph()
    document["world"]["locations"].append({**document["world"]["locations"][0], "id": "disconnected"})
    state, _ = apply_intro_transition_v2(document, build_initial_state(document), team_name="Test", round_number=1)
    context = {"party": {"heroes": [{"character_id": "hero", "name": "Test"}]},
               "winning_proposal": {"character_id": "hero", "text": "Check Retry"}}

    with pytest.raises(ScenarioMasterError, match="disconnected"):
        _validate_decision_args_v2(
            {"kind": "action", "action_quote": "Check", "approach_id": "ap_check",
             "action_summary": "Check", "move_to_location_id": "disconnected"},
            document, SimpleNamespace(state=state), None, context,
        )

    for approach_id, available in (("$unmatched", False), ("ap_check", True)):
        next_state, _ = apply_resolution_v2(document, state, approach_id=approach_id, success=False)
        retry = {"kind": "action", "action_quote": "Retry", "approach_id": "ap_retry", "action_summary": "Retry"}
        if available:
            assert _validate_decision_args_v2(retry, document, SimpleNamespace(state=next_state), None, context)[
                "difficulty"
            ] == 14
        else:
            with pytest.raises(ScenarioMasterError):
                _validate_decision_args_v2(retry, document, SimpleNamespace(state=next_state), None, context)


def test_v2_disallows_disconnected_destinations():
    from app.core.authoring.adventure_document import validate_adventure
    from app.core.scenario_game.resolution import apply_intro_transition_v2, apply_resolution_v2
    from app.core.scenario_game.session import build_initial_state
    from tests.test_adventure_drafts import technical_v2_graph

    document = technical_v2_graph()
    document["world"]["locations"].append({**document["world"]["locations"][0], "id": "disconnected"})
    node = document["adventure"]["turns"][2]["nodes"][1]
    node["location_ids"] = ["disconnected"]
    for approach in node["approaches"]:
        approach["location_ids"] = ["disconnected"]
    assert any(issue["path"].endswith(".to_node_id") for issue in validate_adventure(document))
    state, _ = apply_intro_transition_v2(document, build_initial_state(document), team_name="Test", round_number=1)
    with pytest.raises(ResolutionError, match="disconnected"):
        apply_resolution_v2(document, state, approach_id="$unmatched", success=False)


def test_v2_remote_approach_moves_before_resolving_its_outcome():
    from types import SimpleNamespace

    from app.agents.master.scenario import ScenarioMasterError, _validate_decision_args_v2
    from app.core.authoring.adventure_document import validate_adventure
    from app.core.scenario_game.resolution import apply_intro_transition_v2, apply_resolution_v2
    from app.core.scenario_game.session import build_initial_state
    from tests.test_adventure_drafts import example_v2

    document = example_v2()
    world = document["world"]
    world["locations"].append({**world["locations"][0], "id": "side_room"})
    passage = {
        **world["passages"][0], "id": "side_door", "from": "pier", "to": "side_room",
        "open": True, "direction": "one_way",
    }
    world["passages"].append(passage)
    node = document["adventure"]["turns"][1]["nodes"][0]
    node["location_ids"].append("side_room")
    node["approaches"][1]["location_ids"] = ["side_room"]
    state, _ = apply_intro_transition_v2(document, build_initial_state(document), team_name="Test", round_number=1)
    args = {"kind": "action", "action_quote": "Inspect", "approach_id": "inspect_chest", "action_summary": "Inspect"}
    context = {"winning_proposal": {"text": "Inspect"}}
    with pytest.raises(ScenarioMasterError, match="n2_archive_detour"):
        _validate_decision_args_v2(args, document, SimpleNamespace(state=state), None, context)
    assert any("n2_archive_detour" in issue["message"] for issue in validate_adventure(document))

    passage["direction"] = "two_way"
    assert not validate_adventure(document)
    result, outcome = apply_resolution_v2(document, state, approach_id="inspect_chest", success=True)
    assert outcome["moved_to"] == "side_room"
    assert result["location_id"] == "pier"
    assert result["revealed_clue_ids"] == ["oil_ledger_clue"]
    assert state["revealed_clue_ids"] == []


def test_v2_clarification_stays_in_scene_and_action_publishes_outcome_before_transition(client, admin, root):
    from tests.test_adventure_drafts import technical_v2_graph

    document = technical_v2_graph()
    document["adventure"]["facts"][0]["description"] = "Скрытое содержимое накладных"
    scene = document["adventure"]["turns"][1]["nodes"][0]
    scene["interaction_context"] = "В контракте указана оплата 50 монет."
    scene["author_notes"] = "Тайный заказчик — архивариус."
    scene["approaches"][0]["activation"] = "Сверить записи, не просто прочитать договор."
    cid, sid, u1, u2, _, _ = _setup_two_player_scenario(client, admin, root, document=document)
    maker = client.app.state.sessionmaker
    clock = FakeClock()

    async def choose(round_number, text):
        async with maker() as db:
            await mark_scene_ready(db, cid, u1, round_number, now_fn=clock)
            await mark_scene_ready(db, cid, u2, round_number, now_fn=clock)
            row = await current_round(db, sid, round_number)
            row.deadline_at = clock() + timedelta(seconds=30)
            for user_id in (u1, u2):
                await submit_proposal(db, cid, user_id, round_number, text, now_fn=clock)
            for user_id in (u1, u2):
                await cast_vote(db, cid, user_id, round_number, f"c_{u1}", now_fn=clock)
            await db.commit()

    _run(choose(1, "Искатели"))
    intro = ScriptedLLM([{"tool_calls": [("submit_scenario_intro", {"intro_text": "Отряд входит."})]}])
    initial, _ = _run(resolve_scenario_intro(maker, cid, intro, now_fn=clock))
    state_before = copy.deepcopy(initial.state)

    question = "Зачем смотреть накладные?"
    _run(choose(2, question))
    conversation = ScriptedLLM([
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "clarification", "dialogue_npc_id": "absent_npc", "action_summary": question,
        })]},
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "clarification", "dialogue_npc_id": "npc_1", "action_summary": question,
        })]},
        {"tool_calls": [("submit_scenario_clarification_v2", {"text": "Так вы сможете сверить записи."})]},
    ])
    _run(decide_scenario_round(maker, cid, conversation, now_fn=clock))
    still_here, next_round = _run(resolve_scenario_round(maker, cid, conversation, now_fn=clock))
    assert still_here.state == state_before
    assert still_here.turns_played == 0 and next_round.round_number == 3
    assert "Скрытое содержимое накладных" not in str(conversation.requests[-1]["messages"])
    assert scene["approaches"][0]["activation"] in str(conversation.requests[0]["messages"])
    assert scene["author_notes"] not in str(conversation.requests[-1]["messages"])

    async def journal(round_number):
        async with maker() as db:
            row = await current_round(db, sid, round_number)
            entries = await db.scalars(select(Message).where(Message.campaign_id == cid).order_by(Message.seq.desc()))
            message = next(m for m in entries if m.data.get("round_number") == round_number)
            return row, message.data["journal"]

    resolved, blocks = _run(journal(2))
    assert not resolved.turn_consumed and resolved.roll_result is None
    assert [(block["role"], block["text"]) for block in blocks] == [
        ("hero", question), ("npc", "«Так вы сможете сверить записи.»"),
    ]
    assert blocks[1]["speaker_id"] == "npc_1"

    request = "Я хочу ознакомиться с контрактом"
    _run(choose(3, request))
    reading = ScriptedLLM([
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "action", "approach_id": "$unmatched", "action_summary": "Уходит",
            "action_quote": "Отправляюсь в архив",
        })]},
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "clarification", "action_summary": request,
        })]},
        {"tool_calls": [("submit_scenario_clarification_v2", {"text": "Оплата — 50 монет."})]},
    ])
    _run(decide_scenario_round(maker, cid, reading, now_fn=clock))
    after_reading, following = _run(resolve_scenario_round(maker, cid, reading, now_fn=clock))
    assert after_reading is not None and following is not None
    assert after_reading.state == state_before and after_reading.turns_played == 0
    assert following.round_number == 4
    recorded, blocks = _run(journal(3))
    assert recorded is not None
    assert not recorded.turn_consumed and recorded.roll_result is None
    assert blocks[-1]["text"] == "Оплата — 50 монет."
    assert scene["interaction_context"] in str(reading.requests[-1]["messages"])
    assert question in str(reading.requests[-1]["messages"])
    assert "Так вы сможете сверить записи" in str(reading.requests[-1]["messages"])

    _run(choose(4, "Разбиваю накладные молотком"))
    action = ScriptedLLM([
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "action", "action_quote": "Разбиваю накладные",
            "approach_id": "$unmatched", "action_summary": "Портит накладные",
        })]},
        {"tool_calls": [("submit_scenario_resolution_v2", {
            "outcome_text": "Записи испорчены.",
            "outcome_npc_lines": [{"speaker": "Связной", "speaker_id": "npc_1", "text": "Берегите ящик!"}],
            "scene": [{"role": "narration", "text": "Новая сцена у архива."}],
        })]},
    ])
    _run(decide_scenario_round(maker, cid, action, now_fn=clock))
    advanced, _ = _run(resolve_scenario_round(maker, cid, action, now_fn=clock))
    assert advanced.state["node_id"] == "n2_retry" and advanced.turns_played == 1
    _, blocks = _run(journal(4))
    assert [block["text"] for block in blocks[1:4]] == [
        "Записи испорчены.", "«Берегите ящик!»", "Новая сцена у архива.",
    ]


def test_v2_master_authored_difficulty_unmatched_fallback_and_model_failures(client, admin, root, monkeypatch):
    from tests.test_adventure_drafts import technical_v2_graph

    doc = technical_v2_graph()
    doc["world"]["items"].append({
        **doc["world"]["items"][0], "id": "priming_oil", "title": "Масло", "consumable": True,
    })
    doc["adventure"]["initial_state"]["party_item_ids"] = ["priming_oil", "item_1"]
    campaign_id, scenario_id, u1, u2, h1, h2 = _setup_two_player_scenario(client, admin, root, document=doc)
    clock = FakeClock()

    # Complete intro -> transitions from n0 (turn 0) to n1 (turn 1), turns_played stays 0.
    async def prep_intro():
        async with client.app.state.sessionmaker() as db:
            r1 = await current_round(db, scenario_id, 1)
            r1.deadline_at = clock() + timedelta(seconds=30)
            await submit_proposal(db, campaign_id, u1, 1, "Искатели", now_fn=clock)
            await submit_proposal(db, campaign_id, u2, 1, "Искатели", now_fn=clock)
            await cast_vote(db, campaign_id, u1, 1, f"c_{u1}", now_fn=clock)
            await cast_vote(db, campaign_id, u2, 1, f"c_{u1}", now_fn=clock)
            await db.commit()

    _run(prep_intro())
    llm_intro = ScriptedLLM([{"tool_calls": [("submit_scenario_intro", {"intro_text": "Отряд вступает в сцену."})]}])
    sc_after_intro, r2 = _run(resolve_scenario_intro(client.app.state.sessionmaker, campaign_id, llm_intro))
    assert sc_after_intro is not None and sc_after_intro.turns_played == 0
    assert sc_after_intro.state["node_id"] == "n1"
    assert sc_after_intro.state["turn_number"] == 1
    assert r2 is not None

    # Empty collection repeats in the SAME node (n1, turn_number=1, round_number advances).
    async def empty_collect():
        async with client.app.state.sessionmaker() as db:
            await mark_scene_ready(db, campaign_id, u1, 2, now_fn=clock)
            await mark_scene_ready(db, campaign_id, u2, 2, now_fn=clock)
            r_cur = await current_round(db, scenario_id, 2)
            r_cur.deadline_at = clock() + timedelta(seconds=30)
            await db.commit()
        clock.advance(31)
        async with client.app.state.sessionmaker() as db:
            r3 = await advance_due_round(db, campaign_id, now_fn=clock)
            await db.commit()
            sc = await db.get(ScenarioSession, scenario_id)
            assert r3 is not None and r3.round_number == 3
            assert sc.state["node_id"] == "n1"
            assert sc.turns_played == 0

    _run(empty_collect())

    # Round 3: submit and vote proposal; model fails BEFORE decision -> proposal stays in deciding, not $unmatched!
    async def submit_round3():
        async with client.app.state.sessionmaker() as db:
            r3 = await current_round(db, scenario_id, 3)
            r3.deadline_at = clock() + timedelta(seconds=30)
            await submit_proposal(db, campaign_id, u1, 3, "Смазать механизм и передать жетон напарнику", now_fn=clock)
            await submit_proposal(db, campaign_id, u2, 3, "Отступить", now_fn=clock)
            await cast_vote(db, campaign_id, u1, 3, f"c_{u1}", now_fn=clock)
            await cast_vote(db, campaign_id, u2, 3, f"c_{u1}", now_fn=clock)
            await db.commit()

    _run(submit_round3())

    broken_llm = ScriptedLLM([{"text": "broken"}] * 3)
    with pytest.raises(ScenarioMasterError):
        _run(decide_scenario_round(client.app.state.sessionmaker, campaign_id, broken_llm, now_fn=clock))

    async def check_preserved():
        async with client.app.state.sessionmaker() as db:
            sc = await db.get(ScenarioSession, scenario_id)
            r3 = await current_round(db, scenario_id, 3)
            assert r3.phase == PHASE_DECIDING
            assert r3.selected_text == "Смазать механизм и передать жетон напарнику"
            assert sc.state["node_id"] == "n1"

    _run(check_preserved())

    # Retry decide succeeds: server enforces exact authored difficulty=11 from JSON (model doesn't pass difficulty).
    method = {
        "kind": "action", "action_quote": "Смазать механизм",
        "approach_id": "ap_check", "action_summary": "Проверить",
    }
    items = [
        {"item_id": "priming_oil"},
        {"item_id": "item_1", "transfer_to_character_id": h2},
    ]
    llm_decide = ScriptedLLM([
        {"tool_calls": [("submit_scenario_decision_v2", {**method, "used_items": [{"item_id": "missing"}]})]},
        {"tool_calls": [("submit_scenario_decision_v2", {**method, "used_items": items})]},
    ])
    r3_updated = _run(decide_scenario_round(client.app.state.sessionmaker, campaign_id, llm_decide, now_fn=clock))
    assert r3_updated is not None
    assert r3_updated.decision["difficulty"] == 11
    assert r3_updated.decision["trait"] == "int"
    assert r3_updated.decision["used_items"] == items
    assert len(llm_decide.requests) == 2

    async def persist_legacy_move():
        async with client.app.state.sessionmaker() as db:
            row = await current_round(db, scenario_id, 3)
            row.decision = {**row.decision, "move_to_location_id": "closed_room"}
            await db.commit()

    _run(persist_legacy_move())
    # Recovery keeps the failed roll and resolves the authored route despite the old invalid move.
    monkeypatch.setattr(Dice, "d20", lambda self: 2)
    _run((lambda: _roll_async(client.app.state.sessionmaker, campaign_id, u1, 3, clock))())
    sc_res, r4 = _run(resolve_scenario_round(client.app.state.sessionmaker, campaign_id, broken_llm, now_fn=clock))
    assert sc_res is not None
    assert sc_res.turns_played == 1
    assert sc_res.state["node_id"] == "n2_retry"
    assert sc_res.state["turn_number"] == 2
    assert sc_res.state["npcs"]["npc_1"]["attitude"] == -1  # mandatory on_failure delta applied once!
    assert sc_res.state["consumed_item_ids"] == ["priming_oil"]
    assert sc_res.state["inventories"][h1] == []
    assert sc_res.state["inventories"][h2] == ["item_1"]

    # Concurrent resolve attempt on already-completed round 3 does nothing.
    async def check_no_double():
        from app.core.scenario_game.session import build_scenario_state

        async with client.app.state.sessionmaker() as db:
            view = await build_scenario_state(db, sc_res, u1, now_fn=clock)
            assert view["turn_number"] == 2
            assert view["node_id"] == "n2_retry"

    _run(check_no_double())

    # Round 4 in n2_retry: test $unmatched (no roll, deterministic failure to n3_end ending!).
    async def submit_unmatched():
        async with client.app.state.sessionmaker() as db:
            await mark_scene_ready(db, campaign_id, u1, 4, now_fn=clock)
            await mark_scene_ready(db, campaign_id, u2, 4, now_fn=clock)
            r4_row = await current_round(db, scenario_id, 4)
            r4_row.deadline_at = clock() + timedelta(seconds=30)
            await submit_proposal(db, campaign_id, u1, 4, "Взломать замок танцем", now_fn=clock)
            await submit_proposal(db, campaign_id, u2, 4, "Станцевать", now_fn=clock)
            await cast_vote(db, campaign_id, u1, 4, f"c_{u1}", now_fn=clock)
            await cast_vote(db, campaign_id, u2, 4, f"c_{u1}", now_fn=clock)
            await db.commit()

    _run(submit_unmatched())
    llm_unm = ScriptedLLM([
        {"tool_calls": [("submit_scenario_decision_v2", {
            "approach_id": "$unmatched",
            "kind": "action", "action_quote": "Взломать замок танцем",
            "action_summary": "Взломать замок танцем",
        })]},
        {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Попытка не срабатывает."})]},
    ])
    r4_decided = _run(decide_scenario_round(client.app.state.sessionmaker, campaign_id, llm_unm, now_fn=clock))
    assert r4_decided is not None and r4_decided.phase == PHASE_RESOLVING
    sc_end, next_none = _run(resolve_scenario_round(client.app.state.sessionmaker, campaign_id, llm_unm, now_fn=clock))
    assert sc_end is not None and sc_end.status == "finished"
    assert sc_end.ending_id == "n3_end"
    assert sc_end.turns_played == 2
    assert next_none is None


def test_v2_destination_location_keeps_current_accessible_location():
    from app.core.scenario_game.resolution import apply_intro_transition_v2, apply_resolution_v2
    from app.core.scenario_game.session import build_initial_state
    from tests.test_adventure_drafts import example_v2

    document = example_v2()
    state = build_initial_state(document)
    state["passages"] = {p["id"]: {"open": True} for p in document["world"]["passages"]}
    state, _ = apply_intro_transition_v2(document, state, team_name="Test", round_number=1)
    assert state["location_id"] == "pier"

    next_state, outcome = apply_resolution_v2(document, state, approach_id="convince_kornel", success=True)
    assert outcome["transitioned_to"] == "n2_bell_short"
    assert next_state["location_id"] == "pier"


def test_v2_impossible_decision_stays_in_scene_and_preserves_retry(client, admin, root):
    from tests.test_adventure_drafts import technical_v2_graph

    doc = technical_v2_graph()
    cid, sid, u1, u2, _, _ = _setup_two_player_scenario(client, admin, root, document=doc)
    maker = client.app.state.sessionmaker
    clock = FakeClock()

    async def choose(round_number, text):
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

    _run(choose(1, "Искатели"))
    intro = ScriptedLLM([{"tool_calls": [("submit_scenario_intro", {"intro_text": "Отряд у двери."})]}])
    initial, _ = _run(resolve_scenario_intro(maker, cid, intro, now_fn=clock))
    state_before = copy.deepcopy(initial.state)

    _run(choose(2, "Выломать каменную дверь голыми руками"))
    impossible_llm = ScriptedLLM([
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "impossible",
            "action_summary": "Выломать дверь голыми руками",
            "narration": "Дверь слишком крепкая: вы только сбиваете костяшки о камень.",
        })]},
    ])
    next_round = _run(decide_scenario_round(maker, cid, impossible_llm, now_fn=clock))
    assert next_round is not None and next_round.round_number == 3

    async def verify():
        async with maker() as db:
            sc = await db.get(ScenarioSession, sid)
            r2 = await current_round(db, sid, 2)
            assert sc is not None and r2 is not None
            assert sc.state == state_before
            assert sc.turns_played == 0
            assert not r2.turn_consumed
            assert r2.resolution is not None and r2.resolution["kind"] == "impossible"

    _run(verify())


async def _roll_async(maker, campaign_id, user_id, round_number, clock):
    async with maker() as db:
        await roll_check(db, campaign_id, user_id, round_number, now_fn=clock)
        await db.commit()


def test_clarification_prompt_includes_scene_lines_and_party_documents_without_private_notes():
    context = {
        "winning_proposal": {"text": "Что написано в свитке?"},
        "recent_scenes": [],
        "situation": {
            "description": "На столе лежит свиток.",
            "interaction_context": "В договоре указана оплата 50 монет.",
            "author_notes": "СЕКРЕТНАЯ_ЗАМЕТКА_АВТОРА",
            "existing_facts": [
                {"title": "Скрытый факт", "description": "Скрытое содержимое", "visibility": "author"},
            ],
            "revealed_clues": [],
            "npc_lines": [{"npc_id": "npc_1", "text": "Прочитайте договор вслух."}],
        },
        "accessible_locations": [
            {
                "is_current": True,
                "title": "Комната",
                "description": "Тесная комната.",
                "features": [],
                "objects": [],
                "npcs": [{"id": "npc_1", "title": "Свидетель", "role": "Связной"}],
            }
        ],
        "party": {
            "items_with_owners": [
                {
                    "item_id": "item_contract",
                    "title": "Свиток с договором",
                    "description": "Текст свитка: оплата 50 монет после выполнения.",
                    "owner_character_id": None,
                    "owner_name": "общий рюкзак группы",
                }
            ]
        },
    }
    decision = {"kind": "clarification", "dialogue_npc_id": "npc_1", "action_summary": "Читает свиток"}
    llm = ScriptedLLM([
        {"tool_calls": [("submit_scenario_clarification_v2", {"text": "Оплата — 50 монет."})]},
    ])
    _run(narrate_scenario_clarification(llm, context, decision, model="test", temperature=0, api_base=None))
    prompt = str(llm.requests[-1]["messages"])
    assert "Прочитайте договор вслух." in prompt
    assert "Текст свитка: оплата 50 монет после выполнения." in prompt
    assert "В договоре указана оплата 50 монет." in prompt
    assert "СЕКРЕТНАЯ_ЗАМЕТКА_АВТОРА" not in prompt
    assert "Скрытое содержимое" not in prompt
