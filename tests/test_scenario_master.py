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
    resolve_scenario_intro,
    resolve_scenario_round,
)
from app.core.scenario_game.context import build_scenario_context
from app.core.scenario_game.resolution import ResolutionError, apply_resolution
from app.core.scenario_game.turns import (
    PHASE_DECIDING,
    PHASE_RESOLVING,
    advance_due_round,
    cast_vote,
    current_round,
    mark_scene_ready,
    roll_check,
    save_draft,
    submit_proposal,
)
from app.db.models import Campaign, Character, Message, ScenarioRound, ScenarioSession, Seat, User
from app.rules.dice import Dice
from tests.conftest import login


def example():
    path = Path(__file__).resolve().parents[1] / "web/src/author/adventure/adventure-v1.example.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_master_cannot_skip_an_authored_check_or_pick_another_hero():
    from app.agents.master.scenario import _validate_decision_args
    from app.core.scenario_game.context import build_scenario_context
    from app.core.scenario_game.session import build_initial_state

    document = example()
    scenario = ScenarioSession(state=build_initial_state(document), turns_played=0, turn_limit=5)
    turn = ScenarioRound(
        round_number=1,
        participants=[{"user_id": "u1", "character_id": "h1"}, {"user_id": "u2", "character_id": "h2"}],
        cards=[{"card_id": "card", "character_id": "h1"}],
        selected_card_id="card",
        selected_user_id="u1",
        selected_text="Прочесть герб",
    )
    context = build_scenario_context(document, scenario, turn, [])
    action = {"approach_id": "read_emblem", "action_summary": "Прочесть герб"}
    with pytest.raises(ScenarioMasterError):
        _validate_decision_args({**action, "kind": "obvious"}, document, scenario, turn, context)
    with pytest.raises(ScenarioMasterError, match="условия способа"):
        _validate_decision_args(
            {"kind": "obvious", "approach_id": "ask_keeper", "action_summary": "Попросить сторожа открыть проход"},
            document, scenario, turn, context,
        )
    check = {**action, "kind": "check", "trait": "wis", "difficulty": 12}
    with pytest.raises(ScenarioMasterError):
        _validate_decision_args({**check, "actor_character_id": "h2"}, document, scenario, turn, context)
    assert _validate_decision_args(check, document, scenario, turn, context)["actor_character_id"] == "h1"
    with pytest.raises(ResolutionError):
        apply_resolution(
            document, scenario.state, effects=[{"kind": "reveal_clue", "target_id": "seal_order"}],
        )


def test_question_to_present_npc_is_an_ordinary_conversation():
    from app.agents.master.scenario import _validate_decision_args
    from app.core.scenario_game.session import build_initial_state

    document = example()
    scenario = ScenarioSession(state=build_initial_state(document), turns_played=0, turn_limit=5)
    turn = ScenarioRound(round_number=1, selected_text="Илар, у тебя есть ключ?")
    context = build_scenario_context(document, scenario, turn, [])
    question = {"kind": "dialogue", "dialogue_npc_id": "keeper", "action_summary": "Спросить Илара о ключе"}
    decision = _validate_decision_args(question, document, scenario, turn, context)
    assert decision["kind"] == "obvious" and decision["approach_id"] is None
    assert decision["dialogue_npc_id"] == "keeper"
    with pytest.raises(ScenarioMasterError):
        _validate_decision_args({**question, "approach_id": "earn_trust"}, document, scenario, turn, context)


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
    # Create via library -> copy_library_hero or direct DB helper? Use library hero creation helper via DB for speed.
    async def insert_hero():
        async with client.app.state.sessionmaker() as db:
            from app.db.models import Seat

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


def _setup_two_player_scenario(client, admin, root, *, document=None, turn_limit=5):
    doc = document or example()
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
            "turn_limit": turn_limit,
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


def test_master_context_excludes_drafts_unchosen_cards_and_other_situations(client, admin, root):
    doc = copy.deepcopy(example())
    # Add a second hidden situation and hidden fact outside the active situation.
    doc["adventure"]["facts"].append(
        {
            "id": "vault_secret_fact",
            "title": "Тайна дальней комнаты",
            "description": "Скрытый секрет другой ситуации",
            "visibility": "author",
        }
    )
    doc["adventure"]["clues"].append(
        {
            "id": "vault_secret_clue",
            "title": "Улика дальней комнаты",
            "description": "Описание секретной улики",
            "fact_id": "vault_secret_fact",
            "sources": [{"situation_id": "inner_sanctum", "approach_id": "inspect_altar"}],
        }
    )
    doc["adventure"]["situations"].append(
        {
            "id": "inner_sanctum",
            "title": "Глубокое святилище",
            "description": "Секретная вторая ситуация",
            "location_ids": ["tomb"],
            "npc_ids": [],
            "clue_ids": ["vault_secret_clue"],
            "object_ids": [],
            "approaches": [
                {
                    "id": "inspect_altar",
                    "title": "Осмотреть алтарь",
                    "description": "Найти тайную надпись",
                    "location_ids": ["tomb"],
                    "requires": {"mode": "all", "predicates": []},
                    "on_success": [{"kind": "reveal_clue", "target_id": "vault_secret_clue"}],
                    "on_failure": [],
                }
            ],
            "author_notes": "Секретная заметка второй ситуации",
        }
    )
    doc["adventure"]["initial_state"]["existing_fact_ids"].append("vault_secret_fact")
    doc["adventure"]["transitions"].insert(
        0,
        {
            "id": "to_inner",
            "from": "sealed_tomb",
            "to": "inner_sanctum",
            "when": {"mode": "all", "predicates": [{"kind": "passage_open", "target_id": "family_tomb_gate"}]},
        },
    )

    campaign_id, scenario_id, u1, u2, h1, h2 = _setup_two_player_scenario(client, admin, root, document=doc)
    clock = FakeClock()

    # Give family_signet to teammate h2, and record one attempt in history.
    async def prep_state():
        async with client.app.state.sessionmaker() as db:
            sc = await db.get(ScenarioSession, scenario_id)
            st = copy.deepcopy(sc.state)
            st["inventories"][h2] = ["family_signet"]
            st["item_placements"].pop("family_signet", None)
            st["history"] = [
                {
                    "round_number": 0,
                    "proposal": "Осмотреться в зале",
                    "approach_id": None,
                    "success": True,
                    "summary": "Обнаружен герб и коридор на восток.",
                }
            ]
            sc.state = st
            r1 = await current_round(db, scenario_id, 1)
            r1.deadline_at = clock() + timedelta(seconds=30)
            await save_draft(db, campaign_id, u1, 1, "Секретный черновик u1 не должен утечь", now_fn=clock)
            await submit_proposal(db, campaign_id, u1, 1, "Приложить знак к печати", now_fn=clock)
            await submit_proposal(db, campaign_id, u2, 1, "Невыбранная карточка u2", now_fn=clock)
            await cast_vote(db, campaign_id, u1, 1, f"c_{u1}", now_fn=clock)
            await cast_vote(db, campaign_id, u2, 1, f"c_{u1}", now_fn=clock)
            await db.commit()

            sc = await db.get(ScenarioSession, scenario_id)
            r1 = await current_round(db, scenario_id, 1)
            chars = list((await db.scalars(select(Character).where(Character.campaign_id == campaign_id))).all())
            ctx = build_scenario_context(doc, sc, r1, chars)
            return ctx

    ctx = _run(prep_state())
    assert ctx["winning_proposal"]["text"] == "Приложить знак к печати"
    assert ctx["party"]["items_with_owners"][0]["owner_character_id"] == h2
    assert [loc["id"] for loc in ctx["accessible_locations"]] == ["crypt", "hall"]
    assert [f["id"] for f in ctx["situation"]["existing_facts"]] == ["seal_mechanism"]
    assert ctx["situation"]["revealed_clues"] == []
    assert [c["id"] for c in ctx["situation"]["permissible_reveals"]] == ["seal_order"]
    assert len(ctx["history"]) == 1

    llm = ScriptedLLM(
        [
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision",
                        {
                            "kind": "obvious",
                            "approach_id": "use_signet",
                            "action_summary": "Приложить семейный знак к печати усыпальницы",
                        },
                    )
                ]
            }
        ]
    )
    _run(decide_scenario_round(client.app.state.sessionmaker, campaign_id, llm, now_fn=clock))
    prompt_text = llm.requests[0]["messages"][0]["content"]
    assert "Приложить знак к печати" in prompt_text
    assert "family_signet" in prompt_text
    assert "Герой Mate" in prompt_text
    assert "Осмотреться в зале" in prompt_text
    assert "Невыбранная карточка u2" not in prompt_text
    assert "Секретный черновик u1" not in prompt_text
    assert "vault_secret_fact" not in prompt_text
    assert "Секретная заметка второй ситуации" not in prompt_text
    assert "tomb" not in [loc["id"] for loc in ctx["accessible_locations"]]

    # Public client endpoint must not leak author-only fact or unrevealed clue.
    pub = client.get(f"/api/campaigns/{campaign_id}/scenario", headers=admin).json()
    assert pub["public_facts"] == []
    assert pub["revealed_clues"] == []


def test_master_three_outcomes_risky_replacement_and_error_recovery(client, admin, root):
    campaign_id, scenario_id, u1, u2, h1, h2 = _setup_two_player_scenario(client, admin, root, turn_limit=3)
    clock = FakeClock()

    async def prepare_single_card(text: str, round_num: int):
        async with client.app.state.sessionmaker() as db:
            r = await current_round(db, scenario_id, round_num)
            if r.phase == "presenting":
                await mark_scene_ready(db, campaign_id, u1, round_num, now_fn=clock)
                await mark_scene_ready(db, campaign_id, u2, round_num, now_fn=clock)
            r.deadline_at = clock() + timedelta(seconds=30)
            await save_draft(db, campaign_id, u1, round_num, text, now_fn=clock)
            await db.commit()
        clock.advance(31)
        async with client.app.state.sessionmaker() as db:
            r = await advance_due_round(db, campaign_id, now_fn=clock)
            await db.commit()
            assert r.phase == PHASE_DECIDING

    # 1. Impossible action -> explanation published, turns_played stays 0.
    _run(prepare_single_card("Пролететь сквозь каменную стену", 1))
    llm_impossible = ScriptedLLM(
        [
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision",
                        {
                            "kind": "impossible",
                            "action_summary": "Пройти сквозь стену",
                            "narration": "Камень склепа куда твёрже лба, даже самого упрямого.",
                        },
                    )
                ]
            }
        ]
    )
    _run(decide_scenario_round(client.app.state.sessionmaker, campaign_id, llm_impossible, now_fn=clock))

    async def check_after_impossible():
        async with client.app.state.sessionmaker() as db:
            sc = await db.get(ScenarioSession, scenario_id)
            assert sc.turns_played == 0
            r1 = await current_round(db, scenario_id, 1)
            assert r1.resolution["kind"] == "alternative"
            assert "осматриваете" in r1.resolution["narration"]
            r2 = await current_round(db, scenario_id, 2)
            assert r2.phase == "presenting"
            msgs = list((await db.scalars(select(Message).where(Message.campaign_id == campaign_id))).all())
            assert any("Камень склепа" in m.content for m in msgs)

    _run(check_after_impossible())

    # A failed provider response leaves the round in deciding. The retried check can fail and consume the turn.
    _run(prepare_single_card("Уговорить сторожа отдать ключ, пообещав золото рода", 2))
    llm_fail_then_check = ScriptedLLM(
        [
            # A missing tool call leaves the round in deciding.
            {"text": "Я просто текст без инструмента"},
            # Second call succeeds with risky replacement check.
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision",
                        {
                            "kind": "check",
                            "approach_id": "earn_trust",
                            "action_summary": "Завоевать доверие Илара честным разговором",
                            "actor_character_id": h1,
                            "trait": "cha",
                            "difficulty": 14,
                            "risk": "Сторож насторожится и откажется говорить дальше.",
                            "narration": (
                                "Обещание золота настораживает сторожа, поэтому вы пробуете убедить его искренностью."
                            ),
                        },
                    )
                ]
            },
        ]
    )
    _run(decide_scenario_round(client.app.state.sessionmaker, campaign_id, llm_fail_then_check, now_fn=clock))
    assert len(llm_fail_then_check.requests) == 2

    # Perform roll that fails (Dice seed that gives low roll vs DC 14).
    class LowDice(Dice):
        def die(self, sides: int) -> int:
            return 2

    async def do_roll_and_check_saved():
        async with client.app.state.sessionmaker() as db:
            r2 = await roll_check(db, campaign_id, u1, 2, now_fn=clock, dice=LowDice())
            await db.commit()
            assert r2.phase == PHASE_RESOLVING
            assert r2.roll_result["success"] is False
            return r2.roll_result

    saved_roll = _run(do_roll_and_check_saved())

    # The model gets one correction. Only the following valid failure consumes the turn.
    llm_resolve = ScriptedLLM(
        [
            {
                "tool_calls": [
                    (
                        "submit_scenario_resolution",
                        {
                            "effects": [{"kind": "open_passage", "target_id": "family_tomb_gate"}],
                            "outcome_text": "Недопустимое открытие на провале.",
                            "next_prompt": "Что дальше?",
                        },
                    )
                ]
            },
            {
                "tool_calls": [
                    (
                        "submit_scenario_resolution",
                        {
                            "effects": [],
                            "npc_lines": [{"speaker": "Сторож Илар", "text": "Красивые слова, но нет."}],
                            "outcome_text": "Илар хмурится и качает головой.",
                            "next_prompt": "Что предпримете дальше?",
                        },
                    )
                ]
            },
        ]
    )
    _run(resolve_scenario_round(client.app.state.sessionmaker, campaign_id, llm_resolve, now_fn=clock))
    assert len(llm_resolve.requests) == 2
    assert "не допускается" in llm_resolve.requests[-1]["messages"][-1]["content"]
    # Re-running resolution after completion (recovery idempotency) must not publish a second message!
    _run(resolve_scenario_round(client.app.state.sessionmaker, campaign_id, llm_resolve, now_fn=clock))

    async def verify_single_message_and_npc_first():
        async with client.app.state.sessionmaker() as db:
            sc = await db.get(ScenarioSession, scenario_id)
            assert sc.turns_played == 1
            assert sc.state["passages"]["family_tomb_gate"]["open"] is False
            assert (await current_round(db, scenario_id, 2)).roll_result == saved_roll
            msgs = list((await db.scalars(select(Message).where(Message.campaign_id == campaign_id))).all())
            matches = [m for m in msgs if "Илар хмурится" in m.content]
            assert len(matches) == 1
            assert matches[0].content.startswith("Сторож Илар: «Красивые слова, но нет.»")

    _run(verify_single_message_and_npc_first())

    async def recover_bad_outcome(approach_id, llm, expected_requests, *, successful_check=False):
        roll = {**saved_roll, "success": True, "total": 17, "natural": 17} if successful_check else saved_roll
        async with client.app.state.sessionmaker() as db:
            sc = await db.get(ScenarioSession, scenario_id)
            old_state = copy.deepcopy(sc.state)
            number = sc.current_round_number
            row = await current_round(db, scenario_id, number)
            row.phase = PHASE_RESOLVING
            row.decision = {"kind": "check", "approach_id": approach_id}
            row.roll_result = roll
            await db.commit()

        await resolve_scenario_round(client.app.state.sessionmaker, campaign_id, llm, now_fn=clock)
        assert len(llm.requests) == expected_requests

        async with client.app.state.sessionmaker() as db:
            sc = await db.get(ScenarioSession, scenario_id)
            row = await current_round(db, scenario_id, number)
            assert sc.current_round_number == number + 1
            assert row.roll_result == roll and row.resolution["kind"] == "alternative"
            assert "Мастер не смог" not in row.resolution["narration"]
            assert sc.state["passages"]["family_tomb_gate"]["open"] is False
            if successful_check:
                assert sc.turns_played == 2 and sc.state["npcs"]["keeper"]["attitude"] == 1
                assert row.resolution["applied_effects"] == [
                    {"kind": "change_npc_attitude", "target_id": "keeper", "delta": 1},
                ]
            else:
                assert sc.turns_played == 1 and sc.state == old_state

    _run(recover_bad_outcome("ask_keeper", ScriptedLLM([]), 0))
    _run(recover_bad_outcome("earn_trust", ScriptedLLM([{"text": "Нет итога"}] * 2), 2, successful_check=True))

    proposal = "Делаю вид, что ухожу, подкрадываюсь к Илару и пытаюсь снять ключи с его пояса."
    _run(prepare_single_card(proposal, 5))

    def retry_as_free_action(messages, _tools):
        assert "Илар хмурится и качает головой" in messages[0]["content"]
        assert "approach_id: null" in messages[-1]["content"]
        return {"tool_calls": [("submit_scenario_decision", dexterity_check)]}

    dexterity_check = {
        "kind": "check", "approach_id": None, "action_summary": "Незаметно снять связку ключей с пояса Илара",
        "trait": "dex", "difficulty": 14, "risk": "Илар заметит руку у пояса.",
    }
    llm_free_action = ScriptedLLM([
        {"tool_calls": [("submit_scenario_decision", {**dexterity_check, "approach_id": "earn_trust"})]},
        retry_as_free_action,
    ])
    round_with_check = _run(
        decide_scenario_round(client.app.state.sessionmaker, campaign_id, llm_free_action, now_fn=clock)
    )
    assert round_with_check.phase == "awaiting_roll"
    assert round_with_check.decision["trait"] == "dex"
    assert round_with_check.decision["approach_id"] is None


def test_dialogue_publishes_npc_reply_without_a_roll_or_world_effects(client, admin, root):
    campaign_id, scenario_id, u1, _, _, _ = _setup_two_player_scenario(client, admin, root)
    maker = client.app.state.sessionmaker
    clock = FakeClock()

    async def close_proposals():
        async with maker() as db:
            await save_draft(db, campaign_id, u1, 1, "У тебя есть ключ?", now_fn=clock)
            row = await current_round(db, scenario_id, 1)
            row.deadline_at = clock()
            await advance_due_round(db, campaign_id, now_fn=clock)
            await db.commit()

    _run(close_proposals())
    llm = ScriptedLLM([
        {"tool_calls": [("submit_scenario_decision", {
            "kind": "dialogue", "dialogue_npc_id": "keeper", "action_summary": "Спросить у Илара, есть ли ключ",
        })]},
        {"tool_calls": [("submit_scenario_resolution", {
            "outcome_text": "Илар открывает печать.",
            "effects": [{"kind": "open_passage", "target_id": "family_tomb_gate"}],
        })]},
        {"tool_calls": [("submit_scenario_resolution", {
            "outcome_text": "Илар отвечает на вопрос о ключе.",
            "scene": [{"role": "npc", "speaker": "Илар", "text": "Обычным ключом эту печать не открыть."}],
        })]},
    ])
    _run(decide_scenario_round(maker, campaign_id, llm, now_fn=clock))
    scenario, _ = _run(resolve_scenario_round(maker, campaign_id, llm, now_fn=clock))
    assert scenario.state["passages"]["family_tomb_gate"]["open"] is False

    async def verify_result():
        async with maker() as db:
            row = await current_round(db, scenario_id, 1)
            assert row.roll_result is None
            assert "Сторож Илар: Обычным ключом эту печать не открыть." in row.resolution["narration"]

    _run(verify_result())


def test_apply_resolution_personal_items_npc_and_normal_ending_before_limit(client, admin, root):
    doc = example()
    campaign_id, scenario_id, u1, u2, h1, h2 = _setup_two_player_scenario(client, admin, root, turn_limit=2)
    clock = FakeClock()

    # Turn 1/2: Obvious move to crypt + take family_signet (assigned to h1).
    async def turn1():
        async with client.app.state.sessionmaker() as db:
            r1 = await current_round(db, scenario_id, 1)
            r1.deadline_at = clock() + timedelta(seconds=30)
            await save_draft(db, campaign_id, u1, 1, "Пойти в Восточную крипту и забрать знак", now_fn=clock)
            await db.commit()
        clock.advance(31)
        async with client.app.state.sessionmaker() as db:
            await advance_due_round(db, campaign_id, now_fn=clock)
            await db.commit()

    _run(turn1())
    llm_t1 = ScriptedLLM(
        [
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision",
                        {
                            "kind": "obvious",
                            "approach_id": "take_signet",
                            "action_summary": "Пройти в Восточную крипту и забрать знак",
                            "move_to_location_id": "crypt",
                        },
                    )
                ]
            },
            {
                "tool_calls": [
                    (
                        "submit_scenario_resolution",
                        {
                            "move_to_location_id": "crypt",
                            "effects": [{"kind": "give_item", "target_id": "family_signet"}],
                            "introduce_npc": {
                                "id": "acolyte_mira",
                                "title": "Послушница Мира",
                                "description": "Тихо зажигает свечи у ниши.",
                                "location_id": "crypt",
                            },
                            "npc_lines": [
                                {"speaker": "Послушница Мира", "text": "Берегите знак рода."},
                                {"speaker": "Илар", "text": "Слышите меня в крипте?"},
                            ],
                            "outcome_text": "Вы проходите в крипту и находите бронзовый знак.",
                            "next_prompt": "Куда дальше?",
                        },
                    )
                ]
            },
        ]
    )
    _run(decide_scenario_round(client.app.state.sessionmaker, campaign_id, llm_t1, now_fn=clock))
    _run(resolve_scenario_round(client.app.state.sessionmaker, campaign_id, llm_t1, now_fn=clock))

    # Turn 2/2 (THE LAST TURN!): Mate (u2 / h2) proposes returning to hall and using h1's family_signet!
    # Also verify ordinary item stays with h1, and normal ending triggers BEFORE turn limit ending!
    async def turn2():
        async with client.app.state.sessionmaker() as db:
            sc = await db.get(ScenarioSession, scenario_id)
            assert sc.turns_played == 1
            assert sc.state["location_id"] == "crypt"
            assert "family_signet" in sc.state["inventories"][h1]
            assert "acolyte_mira" in sc.state["npcs"]
            messages = await db.scalars(select(Message).where(Message.campaign_id == campaign_id).order_by(Message.seq))
            journal = messages.all()[-1].data["journal"]
            assert [block["speaker_id"] for block in journal if block["role"] == "npc"] == ["acolyte_mira"]
            assert any("Берегите знак рода" in block["text"] for block in journal)
            assert all("Слышите меня" not in block["text"] for block in journal)

            r2 = await current_round(db, scenario_id, 2)
            await mark_scene_ready(db, campaign_id, u1, 2, now_fn=clock)
            await mark_scene_ready(db, campaign_id, u2, 2, now_fn=clock)
            r2.deadline_at = clock() + timedelta(seconds=30)
            await save_draft(db, campaign_id, u2, 2, "Вернуться в Зал Мёртвых и вставить знак", now_fn=clock)
            await db.commit()
        clock.advance(31)
        async with client.app.state.sessionmaker() as db:
            await advance_due_round(db, campaign_id, now_fn=clock)
            await db.commit()

    _run(turn2())
    llm_t2 = ScriptedLLM(
        [
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision",
                        {
                            "kind": "obvious",
                            "approach_id": "use_signet",
                            "action_summary": "Вернуться в Зал Мёртвых и вставить знак в печать",
                            "move_to_location_id": "hall",
                        },
                    )
                ]
            },
            {
                "tool_calls": [
                    (
                        "submit_scenario_resolution",
                        {
                            "move_to_location_id": "hall",
                            "used_items": [{"item_id": "family_signet", "consumable": False}],
                            "effects": [{"kind": "open_passage", "target_id": "family_tomb_gate"}],
                            "outcome_text": "Печать сдвигается, открывая путь в усыпальницу.",
                            "scene": [
                                {"role": "narration", "text": "Каменные пластины раздвигаются."},
                                {"role": "npc", "speaker_id": "acolyte_mira", "text": "И я вернулась."},
                            ],
                            "next_prompt": "Путь открыт.",
                        },
                    )
                ]
            },
        ]
    )
    _run(decide_scenario_round(client.app.state.sessionmaker, campaign_id, llm_t2, now_fn=clock))
    _run(resolve_scenario_round(client.app.state.sessionmaker, campaign_id, llm_t2, now_fn=clock))

    async def verify_normal_ending_on_last_turn():
        async with client.app.state.sessionmaker() as db:
            sc = await db.get(ScenarioSession, scenario_id)
            assert sc.turns_played == 2
            assert sc.status == "finished"
            assert sc.ending_id == "tomb_opened"
            assert sc.state["location_id"] == "hall"
            assert "family_signet" in sc.state["inventories"][h1]
            messages = await db.scalars(select(Message).where(Message.campaign_id == campaign_id).order_by(Message.seq))
            journal = messages.all()[-1].data["journal"]
            assert any(block["text"] == "Каменные пластины раздвигаются." for block in journal)
            assert all(block["role"] != "npc" for block in journal)

            # Inventory metadata, not a model-supplied flag, controls consumption.
            state_reusable, _ = apply_resolution(
                doc, sc.state, used_items=[{"item_id": "family_signet", "consumable": True}],
            )
            assert "family_signet" in state_reusable["inventories"][h1]
            consumable_doc = copy.deepcopy(doc)
            consumable_doc["world"]["items"][0]["consumable"] = True
            state_consumable, _ = apply_resolution(
                consumable_doc,
                sc.state,
                used_items=[{"item_id": "family_signet"}],
            )
            assert "family_signet" not in state_consumable["inventories"][h1]
            assert "family_signet" in state_consumable["consumed_item_ids"]

            with pytest.raises(ResolutionError):
                apply_resolution(
                    doc,
                    sc.state,
                    introduce_npc={"id": "ghost", "title": "Призрак", "location_id": "nonexistent"},
                )

    _run(verify_normal_ending_on_last_turn())


def test_intro_integration_respects_heroes_team_name_and_optional_guide_npc(client, admin):
    # Test both guide_npc_id present ('keeper') and guide_npc_id=None (narrator-led).
    for guide_npc_id in ("keeper", None):
        doc = copy.deepcopy(example())
        doc["adventure"]["opening"]["guide_npc_id"] = guide_npc_id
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
                "turn_limit": 5,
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

        async def setup_hero_and_start(cid):
            async with client.app.state.sessionmaker() as db:
                c = await db.get(Campaign, cid)
                seat = await db.scalar(select(Seat).where(Seat.campaign_id == cid, Seat.user_id == c.owner_id))
                db.add(
                    Character(
                        campaign_id=cid,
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

        async def submit_team_name(cid):
            async with client.app.state.sessionmaker() as db:
                sc = await db.scalar(select(ScenarioSession).where(ScenarioSession.campaign_id == cid))
                c = await db.get(Campaign, cid)
                await mark_scene_ready(db, cid, c.owner_id, 1)
                rnd = await submit_proposal(db, cid, c.owner_id, 1, "Сыны Наковальни")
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
                                    [{"speaker": "Сторож Илар", "text": "Сыны Наковальни, заходите."}]
                                    if guide_npc_id
                                    else []
                                ),
                                "intro_text": "Отряд «Сыны Наковальни» и Торгрим Каменщик входят в Зал Мёртвых.",
                                "next_prompt": "Что делаете у печати?",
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
        assert sc_after.turns_played == 0  # intro never consumes turn_limit!
        assert sc_after.state["intro_completed"] is True
        assert sc_after.state["party_name"] == "Сыны Наковальни"
        # No world state mutated (location, clues, passages, NPCs remain identical).
        for key in ("situation_id", "location_id", "passages", "revealed_clue_ids", "npcs", "inventories"):
            assert sc_after.state[key] == state_before[key]
        # Prompt sent to LLM includes authored opening, team name, hero name/traits, stakes, room details, and NPC rule.
        sent_prompt = llm_intro.requests[0]["messages"][0]["content"]
        assert "Сыны Наковальни" in sent_prompt
        assert "Торгрим Каменщик" in sent_prompt
        assert "Книга рода" in sent_prompt
        assert "Семейный герб" in sent_prompt
        assert "Печать с тремя подвижными пластинами" in sent_prompt
        assert "НЕ пересказывай дословно" in sent_prompt
        if guide_npc_id:
            assert "Сторож Илар" in sent_prompt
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
               "winning_proposal": {"character_id": "hero"}}

    with pytest.raises(ScenarioMasterError, match="disconnected"):
        _validate_decision_args_v2(
            {"approach_id": "ap_check", "action_summary": "Check", "move_to_location_id": "disconnected"},
            document, SimpleNamespace(state=state), None, context,
        )

    for approach_id, available in (("$unmatched", False), ("ap_check", True)):
        next_state, _ = apply_resolution_v2(document, state, approach_id=approach_id, success=False)
        retry = {"approach_id": "ap_retry", "action_summary": "Retry"}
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


def test_v2_clarification_stays_in_scene_and_action_publishes_outcome_before_transition(client, admin, root):
    from tests.test_adventure_drafts import technical_v2_graph

    document = technical_v2_graph()
    document["adventure"]["facts"][0]["description"] = "Скрытое содержимое накладных"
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

    _run(choose(3, "Разбиваю накладные молотком"))
    action = ScriptedLLM([
        {"tool_calls": [("submit_scenario_decision_v2", {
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
    _, blocks = _run(journal(3))
    assert [block["text"] for block in blocks[1:4]] == [
        "Записи испорчены.", "«Берегите ящик!»", "Новая сцена у архива.",
    ]


def test_v2_master_authored_difficulty_unmatched_fallback_and_model_failures(client, admin, root, monkeypatch):
    from tests.test_adventure_drafts import technical_v2_graph
    from app.core.scenario_game.turns import round_view_for_user

    doc = technical_v2_graph()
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
            await submit_proposal(db, campaign_id, u1, 3, "Проверить механизм", now_fn=clock)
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
            assert r3.selected_text == "Проверить механизм"
            assert sc.state["node_id"] == "n1"

    _run(check_preserved())

    # Retry decide succeeds: server enforces exact authored difficulty=11 from JSON (model doesn't pass difficulty).
    llm_decide = ScriptedLLM([{
        "tool_calls": [("submit_scenario_decision_v2", {"approach_id": "ap_check", "action_summary": "Проверить"})]
    }])
    r3_updated = _run(decide_scenario_round(client.app.state.sessionmaker, campaign_id, llm_decide, now_fn=clock))
    assert r3_updated is not None
    assert r3_updated.decision["difficulty"] == 11
    assert r3_updated.decision["trait"] == "int"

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
            await submit_proposal(db, campaign_id, u1, 4, "Станцевать на месте", now_fn=clock)
            await submit_proposal(db, campaign_id, u2, 4, "Станцевать", now_fn=clock)
            await cast_vote(db, campaign_id, u1, 4, f"c_{u1}", now_fn=clock)
            await cast_vote(db, campaign_id, u2, 4, f"c_{u1}", now_fn=clock)
            await db.commit()

    _run(submit_unmatched())
    llm_unm = ScriptedLLM([
        {"tool_calls": [("submit_scenario_decision_v2", {"approach_id": "$unmatched", "action_summary": "Странный танец"})]},
        {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Попытка не срабатывает."})]},
    ])
    r4_decided = _run(decide_scenario_round(client.app.state.sessionmaker, campaign_id, llm_unm, now_fn=clock))
    assert r4_decided is not None and r4_decided.phase == PHASE_RESOLVING
    sc_end, next_none = _run(resolve_scenario_round(client.app.state.sessionmaker, campaign_id, llm_unm, now_fn=clock))
    assert sc_end is not None and sc_end.status == "finished"
    assert sc_end.ending_id == "n3_end"
    assert sc_end.turns_played == 2
    assert next_none is None


async def _roll_async(maker, campaign_id, user_id, round_number, clock):
    async with maker() as db:
        await roll_check(db, campaign_id, user_id, round_number, now_fn=clock)
        await db.commit()
