import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.agents.llm import ScriptedLLM
from app.core.scenario_game.recovery import process_due_campaign
from app.core.scenario_game.turns import current_round
from app.db.models import (
    Campaign,
    Character,
    Message,
    ScenarioRound,
    ScenarioSession,
    Seat,
    User,
)
from app.gateway.scenario_events import drive_and_publish_scenario, publish_scenario_state
from app.main import create_app
from app.rules.dice import Dice
from tests.conftest import login
from tests.test_ws import _receive_json_with_deadline, connect, next_of


def _tick_due(client, cid: str, *, offset_sec: int = 0) -> str | None:
    future = datetime.now(UTC) + timedelta(seconds=offset_sec)

    async def _run_tick():
        return await process_due_campaign(
            client.app.state.sessionmaker,
            cid,
            now_fn=lambda: future,
            master_driver=lambda target_cid: drive_and_publish_scenario(client.app, target_cid),
            on_state_changed=lambda target_cid: publish_scenario_state(
                client.app.state.sessionmaker,
                client.app.state.bus,
                client.app.state.hub,
                target_cid,
            ),
        )

    return client.portal.call(_run_tick)


def _example():
    path = Path(__file__).resolve().parents[1] / "web/src/author/adventure/adventure-v1.example.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _run(coro):
    return asyncio.run(coro)


def _setup_three_player_game(client, root, *, turn_limit=10):
    admin = login(client, "root", "rootpass")
    players = []
    for name in ("Arty", "Bob", "Cara"):
        res = client.post(
            "/api/admin/users",
            json={"name": name, "password": "secret1", "platform_role": "player"},
            headers=root,
        )
        assert res.status_code == 201, res.text
        players.append((name, login(client, name, "secret1")))

    draft_id = str(uuid4())
    assert client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        json={"expected_revision": 0, "document": _example()},
        headers=admin,
    ).status_code == 200
    proj = client.post(
        f"/api/author/adventure-drafts/{draft_id}/project",
        json={"expected_revision": 1},
        headers=admin,
    )
    assert proj.status_code == 200, proj.text
    project_id = proj.json()["project_id"]

    created = client.post(
        f"/api/author/projects/{project_id}/scenario-games",
        json={
            "request_key": f"acc-{uuid4()}",
            "turn_limit": turn_limit,
            "collect_duration_sec": 60,
            "voting_duration_sec": 60,
            "roll_duration_sec": 60,
            "players": 3,
            "owner_plays": False,
        },
        headers=admin,
    )
    assert created.status_code == 201, created.text
    cid = created.json()["campaign_id"]

    inv = client.post(f"/api/campaigns/{cid}/invites", json={"max_uses": 3}, headers=admin)
    assert inv.status_code == 201
    token = inv.json()["token"]
    for _, hdrs in players:
        assert client.post(f"/api/invites/{token}/accept", headers=hdrs).status_code == 200

    async def seed_heroes():
        async with client.app.state.sessionmaker() as db:
            for name, _ in players:
                u = await db.scalar(select(User).where(User.name == name))
                seat = await db.scalar(select(Seat).where(Seat.campaign_id == cid, Seat.user_id == u.id))
                db.add(
                    Character(
                        campaign_id=cid,
                        seat_id=seat.id,
                        owner_user_id=u.id,
                        name=f"Герой {name}",
                        status="approved",
                        creation_method="builder",
                        sheet={
                            "schema_version": 1,
                            "rules_version": "universal.v1",
                            "level": 1,
                            "xp": 0,
                            "abilities": {"str": 10, "dex": 12, "con": 10, "int": 12, "wis": 14, "cha": 12},
                            "description": {"name": f"Герой {name}", "identity": "Следопыт"},
                        },
                    )
                )
            await db.commit()

    client.portal.call(seed_heroes)
    start = client.post(f"/api/campaigns/{cid}/session/start", headers=admin)
    assert start.status_code == 200, start.text
    return admin, players, cid


def _wait_phase(ws, target_phase: str, *, min_round: int = 1, draft_text: str | None = None):
    for _ in range(30):
        msg = ws.receive_json()
        if msg["type"] == "error":
            raise AssertionError(f"Unexpected WS error while waiting for {target_phase}: {msg['payload']}")
        if msg["type"] == "scenario.state":
            ev = msg["payload"]
            if ev["phase"] == target_phase and ev["round_number"] >= min_round:
                if draft_text is None or (ev.get("my_entry") or {}).get("draft_text") == draft_text:
                    return ev
    raise AssertionError(f"Did not reach scenario phase {target_phase}")


def _wait_finished(ws, *, min_round: int = 1):
    saw_session_ended = False
    for _ in range(30):
        msg = ws.receive_json()
        if msg["type"] == "error":
            raise AssertionError(f"Unexpected WS error while waiting for finish: {msg['payload']}")
        if msg["type"] == "session.ended":
            saw_session_ended = True
        if msg["type"] == "scenario.state":
            ev = msg["payload"]
            if ev["status"] == "finished" and ev["phase"] == "completed" and ev["round_number"] >= min_round:
                return ev, saw_session_ended
    raise AssertionError("Did not reach finished scenario state")


def _finish_reading(round_number, *sockets):
    if round_number != 1:
        state = _wait_phase(sockets[0], "presenting", min_round=round_number)
        assert state["scene_message_id"]
    for ws in sockets:
        ws.send_json({"type": "scenario.scene.ready", "payload": {"round_number": round_number}})
    return _wait_phase(sockets[0], "collecting", min_round=round_number)


def test_davos_crypt_three_player_playthrough_recovery_and_normal_ending(settings, monkeypatch):
    # Deterministic low roll on turn 1 check failure, then high roll on turn 2 check success.
    rolls = iter([1, 18])
    monkeypatch.setattr(Dice, "d20", lambda self: next(rolls))

    llm = ScriptedLLM(
        [
            # Intro (round 2 after empty round 1): GM integrates team name and hero roster without rolls.
            {
                "tool_calls": [
                    (
                        "submit_scenario_intro",
                        {
                            "npc_lines": [{"speaker": "Сторож Илар", "text": "Записал «Стражи Завета». Добро пожаловать."}],
                            "intro_text": "Герой Arty, Герой Bob и Герой Cara вступают в Зал Мёртвых.",
                            "next_prompt": "С чего начнёте в склепе?",
                        },
                    )
                ]
            },
            # Turn 1: check on read_emblem (will fail with roll 1)
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision",
                        {
                            "kind": "check",
                            "approach_id": "read_emblem",
                            "action_summary": "Изучить потемневший герб",
                            "trait": "wis",
                            "difficulty": 12,
                            "risk": "Потеря времени у печати",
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
                            "npc_lines": [{"speaker": "Сторож Илар", "text": "Не торопитесь, знаки коварны."}],
                            "outcome_text": "Пыль скрывает порядок фигур, разгадать с наскока не удаётся.",
                            "next_prompt": "Как поступите дальше?",
                        },
                    )
                ]
            },
            # Turn 2: check on read_emblem (will pass with roll 18) -> reveals seal_order
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision",
                        {
                            "kind": "check",
                            "approach_id": "read_emblem",
                            "action_summary": "Сверить фигуры на гербе",
                            "trait": "wis",
                            "difficulty": 10,
                            "risk": "Шум привлечёт эхо",
                        },
                    )
                ]
            },
            {
                "tool_calls": [
                    (
                        "submit_scenario_resolution",
                        {
                            "effects": [{"kind": "reveal_clue", "target_id": "seal_order"}],
                            "npc_lines": [{"speaker": "Сторож Илар", "text": "Верно, ворон смотрит первым."}],
                            "outcome_text": "Порядок пластин становится ясен.",
                            "next_prompt": "Что теперь?",
                        },
                    )
                ]
            },
            # Turn 3 (after simulated process restart between voting & resolution): move to crypt
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision",
                        {
                            "kind": "obvious",
                            "approach_id": None,
                            "action_summary": "Перейти в Восточную крипту",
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
                            "move_to_location_id": "crypt",
                            "npc_lines": [],
                            "outcome_text": "Отряд спускается по узкому коридору в Восточную крипту.",
                            "next_prompt": "Осмотрите саркофаг или вернитесь в зал?",
                        },
                    )
                ]
            },
            # Turn 4: take_signet -> give_item family_signet + return to hall
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision",
                        {
                            "kind": "obvious",
                            "approach_id": "take_signet",
                            "action_summary": "Забрать семейный знак из саркофага",
                        },
                    )
                ]
            },
            {
                "tool_calls": [
                    (
                        "submit_scenario_resolution",
                        {
                            "effects": [{"kind": "give_item", "target_id": "family_signet"}],
                            "move_to_location_id": "hall",
                            "npc_lines": [],
                            "outcome_text": "Знак рода найден в нише саркофага, отряд возвращается к печати.",
                            "next_prompt": "Примените знак?",
                        },
                    )
                ]
            },
            # Turn 5: use_signet -> open_passage(family_tomb_gate) -> transition to tomb_opened
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision",
                        {
                            "kind": "obvious",
                            "approach_id": "use_signet",
                            "action_summary": "Вставить семейный знак в печать",
                        },
                    )
                ]
            },
            {
                "tool_calls": [
                    (
                        "submit_scenario_resolution",
                        {
                            "effects": [{"kind": "open_passage", "target_id": "family_tomb_gate"}],
                            "npc_lines": [{"speaker": "Сторож Илар", "text": "Кровь и знак признаны. Путь открыт."}],
                            "outcome_text": "Каменная плита усыпальницы со скрежетом отъезжает в сторону.",
                            "next_prompt": None,
                        },
                    )
                ]
            },
        ]
    )

    with TestClient(create_app(settings, llm=llm)) as client:
        root = login(client, "root", "rootpass")
        _, players, cid = _setup_three_player_game(client, root, turn_limit=10)
        (_, h1), (_, h2), (_, h3) = players

        with (
            connect(client, h1, cid) as (ws1, snap1),
            connect(client, h2, cid) as (ws2, _snap2),
            connect(client, h3, cid) as (ws3, _snap3),
        ):
            assert snap1["payload"]["scenario"]["phase"] == "presenting"
            _finish_reading(1, ws1, ws2, ws3)
            assert snap1["payload"]["scenario"]["location"]["id"] == "hall"

            # Draft saved then cleared before deadline + empty collection expiry -> opens new collecting round without consuming a turn.
            ws1.send_json({"type": "scenario.draft.save", "payload": {"round_number": 1, "text": "Временный черновик"}})
            _wait_phase(ws1, "collecting", draft_text="Временный черновик")
            ws1.send_json({"type": "scenario.draft.save", "payload": {"round_number": 1, "text": ""}})
            _wait_phase(ws1, "collecting", draft_text="")

            assert _tick_due(client, cid, offset_sec=120) == "collecting"

            async def check_round_still_collecting():
                async with client.app.state.sessionmaker() as db:
                    sc = await db.scalar(select(ScenarioSession).where(ScenarioSession.campaign_id == cid))
                    rnd = await current_round(db, sc.id)
                    return sc.turns_played, rnd.round_number, rnd.phase

            turns_played, rnum, rphase = client.portal.call(check_round_still_collecting)
            assert (turns_played, rnum, rphase) == (0, 2, "collecting")

            # Consume any buffered round 2 state before continuing on round 2.
            r2_open = _wait_phase(ws1, "collecting", min_round=2)
            _wait_phase(ws2, "collecting", min_round=2)
            _wait_phase(ws3, "collecting", min_round=2)

            # Round 2 (intro): propose team names, vote -> GM integrates team name + heroes -> Round 3 (turn 1)!
            ws1.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": r2_open["round_number"], "text": "Стражи Завета"}})
            ws2.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": r2_open["round_number"], "text": "Дети Тумана"}})
            ws3.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": r2_open["round_number"], "text": "Искатели"}})
            intro_v = _wait_phase(ws1, "voting", min_round=2)
            assert intro_v["round_kind"] == "intro"
            intro_card = next(c["card_id"] for c in intro_v["cards"] if c["text"] == "Стражи Завета")
            for ws in (ws1, ws2, ws3):
                ws.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 2, "card_id": intro_card}})
            r3_open = _finish_reading(3, ws1, ws2, ws3)
            assert r3_open["round_kind"] == "turn"
            assert r3_open["party_name"] == "Стражи Завета"
            assert r3_open["turns_played"] == 0
            _wait_phase(ws2, "collecting", min_round=3)
            _wait_phase(ws3, "collecting", min_round=3)

            # Turn 1 (round 3): two players submit proposals, third keeps cleared draft -> collecting deadline closes into voting with 2 cards.
            ws1.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 3, "text": "Прочесть герб"}})
            _wait_phase(ws1, "collecting", min_round=3)
            ws2.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 3, "text": "Спросить сторожа"}})
            _wait_phase(ws1, "collecting", min_round=3)

            async def expire_deadline():
                async with client.app.state.sessionmaker() as db:
                    sc = await db.scalar(select(ScenarioSession).where(ScenarioSession.campaign_id == cid))
                    rnd = await current_round(db, sc.id)
                    rnd.deadline_at = datetime.now(UTC) - timedelta(seconds=5)
                    await db.commit()
                    return rnd.id

            client.portal.call(expire_deadline)
            assert _tick_due(client, cid) == "voting"
            vote_st = _wait_phase(ws1, "voting", min_round=3)
            assert len(vote_st["cards"]) == 2
            _wait_phase(ws2, "voting", min_round=3)
            _wait_phase(ws3, "voting", min_round=3)

            # Cast votes for "Прочесть герб" -> deciding -> awaiting_roll -> auto-roll on roll expiry -> failed check!
            emblem_card = next(c["card_id"] for c in vote_st["cards"] if c["text"] == "Прочесть герб")
            ws1.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 3, "card_id": emblem_card}})
            _wait_phase(ws1, "voting", min_round=3)
            ws2.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 3, "card_id": emblem_card}})
            _wait_phase(ws1, "voting", min_round=3)
            ws3.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 3, "card_id": emblem_card}})

            roll_st = _wait_phase(ws1, "awaiting_roll", min_round=3)
            assert roll_st["decision"]["kind"] == "check"
            _wait_phase(ws2, "awaiting_roll", min_round=3)
            _wait_phase(ws3, "awaiting_roll", min_round=3)

            client.portal.call(expire_deadline)
            assert _tick_due(client, cid) == "resolving"
            r4_st = _finish_reading(4, ws1, ws2, ws3)
            assert r4_st["round_number"] == 4
            assert r4_st["turns_played"] == 1
            assert r4_st["revealed_clues"] == []

            # Turn 2 (round 4): propose + vote -> explicit roll by winner -> clue seal_order revealed!
            ws1.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 4, "text": "Внимательно прочесть герб"}})
            ws2.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 4, "text": "Ждать"}})
            ws3.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 4, "text": "Осмотреть стену"}})
            v4 = _wait_phase(ws1, "voting", min_round=4)
            c4 = next(c["card_id"] for c in v4["cards"] if "герб" in c["text"])
            for ws in (ws1, ws2, ws3):
                ws.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 4, "card_id": c4}})
            _wait_phase(ws1, "awaiting_roll", min_round=4)
            ws1.send_json({"type": "scenario.roll.request", "payload": {"round_number": 4}})
            r5_st = _finish_reading(5, ws1, ws2, ws3)
            assert r5_st["round_number"] == 5
            assert r5_st["turns_played"] == 2
            assert [c["id"] for c in r5_st["revealed_clues"]] == ["seal_order"]

            # Turn 3 (round 5): simulate process crash/restart after voting expires before master decides/resolves.
            ws1.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 5, "text": "Идти в Восточную крипту"}})
            ws2.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 5, "text": "Стоять на месте"}})
            ws3.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 5, "text": "Осмотреть пол"}})
            v5 = _wait_phase(ws1, "voting", min_round=5)
            crypt_card = next(card for card in v5["cards"] if card["text"] == "Идти в Восточную крипту")
            ws1.send_json({
                "type": "scenario.vote.cast",
                "payload": {"round_number": 5, "card_id": crypt_card["card_id"]},
            })
            while _wait_phase(ws1, "voting", min_round=5)["voted_count"] < 1:
                pass

            r5_id = client.portal.call(expire_deadline)
            # Duplicate recovery calls must only resolve round 5 once.
            assert _tick_due(client, cid) == "deciding"
            assert _tick_due(client, cid) is None

            async def check_round5_db():
                async with client.app.state.sessionmaker() as db:
                    r5_row = await db.get(ScenarioRound, r5_id)
                    msgs = (await db.scalars(select(Message).where(Message.campaign_id == cid, Message.kind == "narration"))).all()
                    sc = await db.scalar(select(ScenarioSession).where(ScenarioSession.campaign_id == cid))
                    roll_rounds = sorted(
                        msg.data["round_number"] for msg in msgs
                        if any(block.get("action") == "roll" for block in msg.data["journal"])
                    )
                    return r5_row.phase, r5_row.selected_card_id, r5_row.turn_consumed, sc.turns_played, len(msgs), roll_rounds

            round5 = client.portal.call(check_round5_db)
            r5_phase, selected_card_id, turn_consumed, turns_played_after, narration_count, roll_rounds = round5
            assert r5_phase == "completed"
            assert selected_card_id is not None
            assert turn_consumed is True
            assert turns_played_after == 3
            assert narration_count == 7  # opening, intro, three outcomes, two invitations to roll
            assert len(set(roll_rounds)) == len(roll_rounds) == 2
            r6_st = _finish_reading(6, ws1, ws2, ws3)
            assert r6_st["round_number"] == 6
            assert r6_st["location"]["id"] == "crypt"

            # Turn 4 (round 6): take_signet in crypt -> returns to hall with family_signet.
            ws1.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 6, "text": "Открыть саркофаг и взять знак"}})
            ws2.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 6, "text": "Посветить"}})
            ws3.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 6, "text": "Охранять вход"}})
            v6 = _wait_phase(ws1, "voting", min_round=6)
            c6 = next(c["card_id"] for c in v6["cards"] if "знак" in c["text"])
            for ws in (ws1, ws2, ws3):
                ws.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 6, "card_id": c6}})
            r7_st = _finish_reading(7, ws1, ws2, ws3)
            assert r7_st["round_number"] == 7
            assert r7_st["location"]["id"] == "hall"
            assert any(item["id"] == "family_signet" for items in r7_st["inventories"].values() for item in items)

            # Turn 5 (round 7): use_signet -> open_passage(family_tomb_gate) -> ending tomb_opened!
            ws1.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 7, "text": "Вставить семейный знак в печать"}})
            ws2.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 7, "text": "Подготовить факелы"}})
            ws3.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 7, "text": "Следить за дверью"}})
            v7 = _wait_phase(ws1, "voting", min_round=7)
            c7 = next(c["card_id"] for c in v7["cards"] if "знак" in c["text"])
            for ws in (ws1, ws2, ws3):
                ws.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 7, "card_id": c7}})

            end_st, saw_session_ended = _wait_finished(ws1, min_round=7)
            assert end_st["ending_id"] == "tomb_opened"
            assert end_st["ending_kind"] == "normal"
            assert end_st["turns_played"] == 5
            assert saw_session_ended is True


def test_keeper_route_and_turn_limit_ending(settings, monkeypatch):
    # First complete via Keeper trust route; second game hits turn_limit=1 and resolves limit ending.
    monkeypatch.setattr(Dice, "d20", lambda self: 18)
    llm = ScriptedLLM(
        [
            # Keeper game intro
            {"tool_calls": [("submit_scenario_intro", {"npc_lines": [{"speaker": "Сторож Илар", "text": "Хранители Склепа, ясно."}], "intro_text": "Хранители Склепа осматриваются у двери.", "next_prompt": "Что делаете?"})]},
            {"tool_calls": [("submit_scenario_decision", {
                "kind": "check", "approach_id": "earn_trust", "action_summary": "Убедить сторожа",
                "trait": "cha", "difficulty": 10, "risk": "Сторож насторожится",
            })]},
            {"tool_calls": [("submit_scenario_resolution", {"effects": [{"kind": "change_npc_attitude", "target_id": "keeper", "delta": 1}], "npc_lines": [{"speaker": "Сторож Илар", "text": "Хорошо, я вам верю."}], "outcome_text": "Илар смягчается.", "next_prompt": "Попросить?"})]},
            # Keeper game turn 2: ask_keeper -> open_passage -> tomb_opened
            {"tool_calls": [("submit_scenario_decision", {"kind": "obvious", "approach_id": "ask_keeper", "action_summary": "Попросить открыть дверь"})]},
            {"tool_calls": [("submit_scenario_resolution", {"effects": [{"kind": "open_passage", "target_id": "family_tomb_gate"}], "npc_lines": [], "outcome_text": "Сторож открывает печать.", "next_prompt": None})]},
            # Limit game intro + turn 1 (turn_limit=1): intro doesn't consume turn_limit!
            {"tool_calls": [("submit_scenario_intro", {"npc_lines": [], "intro_text": "Ночные Тени спускаются в Зал Мёртвых.", "next_prompt": "Время ограничено."})]},
            {"tool_calls": [("submit_scenario_decision", {"kind": "obvious", "approach_id": None, "action_summary": "Осмотреться"})]},
            {"tool_calls": [("submit_scenario_resolution", {"effects": [], "npc_lines": [], "outcome_text": "Время на исходе.", "next_prompt": None})]},
        ]
    )

    with TestClient(create_app(settings, llm=llm)) as client:
        root = login(client, "root", "rootpass")
        _, players, cid_keeper = _setup_three_player_game(client, root, turn_limit=5)
        (_, h1), (_, h2), (_, h3) = players

        with connect(client, h1, cid_keeper) as (ws1, _), connect(client, h2, cid_keeper) as (ws2, _), connect(client, h3, cid_keeper) as (ws3, _):
            _finish_reading(1, ws1, ws2, ws3)
            # Intro round 1
            ws1.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 1, "text": "Хранители Склепа"}})
            ws2.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 1, "text": "Свет"}})
            ws3.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 1, "text": "Путь"}})
            iv = _wait_phase(ws1, "voting", min_round=1)
            icard = next(c["card_id"] for c in iv["cards"] if c["text"] == "Хранители Склепа")
            for ws in (ws1, ws2, ws3):
                ws.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 1, "card_id": icard}})
            ir2 = _finish_reading(2, ws1, ws2, ws3)
            assert ir2["party_name"] == "Хранители Склепа"
            assert ir2["turns_played"] == 0

            for r in (2, 3):
                ws1.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": r, "text": "Поговорить со сторожем" if r == 2 else "Попросить Илара открыть усыпальницу"}})
                ws2.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": r, "text": "Кивнуть"}})
                ws3.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": r, "text": "Ждать"}})
                v = _wait_phase(ws1, "voting", min_round=r)
                cid_card = next(c["card_id"] for c in v["cards"] if "По" in c["text"])
                for ws in (ws1, ws2, ws3):
                    ws.send_json({"type": "scenario.vote.cast", "payload": {"round_number": r, "card_id": cid_card}})
                if r == 2:
                    _wait_phase(ws1, "awaiting_roll", min_round=2)
                    ws1.send_json({"type": "scenario.roll.request", "payload": {"round_number": 2}})
                    r3 = _finish_reading(3, ws1, ws2, ws3)
                    assert any(n["id"] == "keeper" and n["attitude"] == 1 for n in r3["npcs"])
                else:
                    ended, saw_end = _wait_finished(ws1, min_round=3)
                    assert ended["ending_id"] == "tomb_opened"
                    assert saw_end is True

        # Second scenario session with turn_limit=1 -> tomb_sealed after intro + 1 turn
        admin = login(client, "root", "rootpass")
        draft_id = str(uuid4())
        assert client.put(f"/api/author/adventure-drafts/{draft_id}", json={"expected_revision": 0, "document": _example()}, headers=admin).status_code == 200
        proj = client.post(f"/api/author/adventure-drafts/{draft_id}/project", json={"expected_revision": 1}, headers=admin)
        project_id = proj.json()["project_id"]
        created = client.post(
            f"/api/author/projects/{project_id}/scenario-games",
            json={"request_key": f"lim-{uuid4()}", "turn_limit": 1, "collect_duration_sec": 60, "voting_duration_sec": 60, "roll_duration_sec": 60, "players": 3, "owner_plays": False},
            headers=admin,
        )
        cid_limit = created.json()["campaign_id"]
        inv = client.post(f"/api/campaigns/{cid_limit}/invites", json={"max_uses": 3}, headers=admin)
        tok = inv.json()["token"]
        for _, hdrs in players:
            assert client.post(f"/api/invites/{tok}/accept", headers=hdrs).status_code == 200

        async def seed_limit_heroes():
            async with client.app.state.sessionmaker() as db:
                for name, _ in players:
                    u = await db.scalar(select(User).where(User.name == name))
                    seat = await db.scalar(select(Seat).where(Seat.campaign_id == cid_limit, Seat.user_id == u.id))
                    db.add(Character(campaign_id=cid_limit, seat_id=seat.id, owner_user_id=u.id, name=f"Искатель {name}", status="approved", creation_method="builder", sheet={"schema_version": 1, "rules_version": "universal.v1", "level": 1, "xp": 0, "abilities": {"str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10}}))
                await db.commit()

        client.portal.call(seed_limit_heroes)
        assert client.post(f"/api/campaigns/{cid_limit}/session/start", headers=admin).status_code == 200

        with connect(client, h1, cid_limit) as (ws1, _), connect(client, h2, cid_limit) as (ws2, _), connect(client, h3, cid_limit) as (ws3, _):
            _finish_reading(1, ws1, ws2, ws3)
            for ws in (ws1, ws2, ws3):
                ws.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 1, "text": "Ночные Тени"}})
            iv_lim = _wait_phase(ws1, "voting", min_round=1)
            for ws in (ws1, ws2, ws3):
                ws.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 1, "card_id": iv_lim["cards"][0]["card_id"]}})
            r2_lim = _finish_reading(2, ws1, ws2, ws3)
            assert r2_lim["turns_played"] == 0
            assert r2_lim["party_name"] == "Ночные Тени"

            for ws in (ws1, ws2, ws3):
                ws.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 2, "text": "Осмотреться"}})
            v = _wait_phase(ws1, "voting", min_round=2)
            for ws in (ws1, ws2, ws3):
                ws.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 2, "card_id": v["cards"][0]["card_id"]}})
            ended, saw_end = _wait_finished(ws1, min_round=2)
            assert ended["ending_id"] == "tomb_sealed"
            assert ended["ending_kind"] == "limit"
            assert ended["turns_played"] == 1
            assert saw_end is True


def test_legacy_loop_disabled_and_old_history_readable(settings):
    llm = ScriptedLLM([])
    with TestClient(create_app(settings, llm=llm)) as client:
        root = login(client, "root", "rootpass")
        res = client.post("/api/admin/users", json={"name": "OldPlayer", "password": "secret1", "platform_role": "player"}, headers=root)
        assert res.status_code == 201
        hdrs = login(client, "OldPlayer", "secret1")

        # Seed a saved legacy campaign with historical chat messages.
        async def seed_legacy():
            async with client.app.state.sessionmaker() as db:
                u = await db.scalar(select(User).where(User.name == "OldPlayer"))
                c = Campaign(
                    owner_id=u.id,
                    name="Старая хроника",
                    ruleset_id="universal",
                    ruleset_version="v1",
                    status="active",
                    last_seq=2,
                )
                db.add(c)
                await db.flush()
                db.add(
                    Seat(
                        campaign_id=c.id,
                        position=0,
                        role="master",
                        occupant_type="agent",
                    )
                )
                seat = Seat(campaign_id=c.id, user_id=u.id, position=1, role="player", occupant_type="human")
                db.add(seat)
                await db.flush()
                ch = Character(
                    campaign_id=c.id,
                    seat_id=seat.id,
                    owner_user_id=u.id,
                    name="Старый герой",
                    status="approved",
                    creation_method="builder",
                    sheet={"schema_version": 1, "rules_version": "universal.v1", "level": 1, "xp": 0, "abilities": {"str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10}},
                )
                db.add(ch)
                db.add(Message(campaign_id=c.id, seq=1, kind="narration", content="Давняя сцена у костра."))
                db.add(Message(campaign_id=c.id, seq=2, kind="action", seat_id=seat.id, author_user_id=u.id, content="Грею руки."))
                await db.commit()
                return c.id, seat.id, ch.id

        legacy_cid, legacy_seat_id, legacy_ch_id = client.portal.call(seed_legacy)

        # Old creation & loop endpoints return 409 without creating sessions or invoking master.
        assert client.post("/api/campaigns", json={"name": "New", "adventure": "x", "players": 2}, headers=hdrs).status_code == 409
        assert client.post("/api/adventures/missing-v/games", json={"request_key": "rk1"}, headers=hdrs).status_code == 409
        assert client.post(f"/api/campaigns/{legacy_cid}/session/start", headers=hdrs).status_code == 409
        assert client.post(f"/api/campaigns/{legacy_cid}/characters/{legacy_ch_id}/universal-actions", json={"kind": "guard", "request_key": "rk2"}, headers=hdrs).status_code == 409
        assert client.post(f"/api/campaigns/{legacy_cid}/investments/m1", json={"accept": True}, headers=hdrs).status_code == 409
        assert client.post(f"/api/campaigns/{legacy_cid}/seats/{legacy_seat_id}/agent", json={"model": "deepseek/deepseek-flash"}, headers=hdrs).status_code == 409
        assert client.get(f"/api/campaigns/{legacy_cid}/master-panel", headers=hdrs).status_code == 409

        # Legacy campaign history remains readable via HTTP and WS campaign.join!
        got = client.get(f"/api/campaigns/{legacy_cid}", headers=hdrs)
        assert got.status_code == 200
        with connect(client, hdrs, legacy_cid) as (ws, snap):
            msgs = snap["payload"]["messages"]
            assert [m["content"] for m in msgs] == ["Давняя сцена у костра.", "Грею руки."]
            assert snap["payload"]["actions"] == []

            for payload, expected_code in [
                ({"type": "message.send", "payload": {"kind": "action", "text": "Иду вперёд"}}, "legacy_loop_disabled"),
                ({"type": "message.retry", "payload": {"message_id": "old"}}, "legacy_loop_disabled"),
                ({"type": "turn.pass", "payload": {}}, "legacy_loop_disabled"),
                ({"type": "master.tool", "payload": {"tool": "get_character", "args": {}}}, "legacy_loop_disabled"),
                ({"type": "map.get", "payload": {}}, "map_disabled"),
                ({"type": "map.step", "payload": {"cell": [1, 1]}}, "map_disabled"),
                ({"type": "map.traverse", "payload": {"passage_ref": "p1"}}, "map_disabled"),
            ]:
                ws.send_json(payload)
                err = next_of(ws, "error")["payload"]
                assert err["code"] == expected_code

        assert len(llm.requests) == 0



def test_v2_original_adventure_two_playthroughs_with_edit_retry_and_reconnect(settings, monkeypatch):
    import copy

    from app.core.scenario_game.session import opening_narration

    v2_path = Path(__file__).resolve().parents[1] / "web/src/author/adventure/adventure-v2.example.json"
    v2_doc = json.loads(v2_path.read_text(encoding="utf-8"))
    opening_text = opening_narration(v2_doc)

    # Scripted responses for both playthroughs (opening, intro, decide, resolve for short + long routes)
    llm = ScriptedLLM([
        # --- Game 1 (short path: Turn 0 -> Turn 1 -> Turn 2 -> Turn 3 ending) ---
        {"tool_calls": [("submit_scenario_opening", {"blocks": [{"role": "narration", "text": opening_text}]})]},
        {"tool_calls": [("submit_scenario_intro", {"intro_text": "Отряд «Маячные» подходит к пристани."})]},
        {"tool_calls": [("submit_scenario_decision_v2", {"approach_id": "convince_kornel", "action_summary": "Убедить Корнеля"})]},
        {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Корнель отпирает решётку к колоколу."})]},
        {"tool_calls": [("submit_scenario_decision_v2", {"approach_id": "align_ratchet", "action_summary": "Выровнять храповик"})]},
        {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Колокол гремит, путь к фонарю открыт."})]},
        # --- Game 2 (failure + retry + branch switch + reconnect: Turn 0 -> Turn 1 -> Turn 2 -> Turn 3 -> Turn 4 ending) ---
        {"tool_calls": [("submit_scenario_opening", {"blocks": [{"role": "narration", "text": opening_text}]})]},
        {"tool_calls": [("submit_scenario_intro", {"intro_text": "Отряд «Шторм» подходит к пристани."})]},
        {"tool_calls": [("submit_scenario_decision_v2", {"approach_id": "convince_kornel", "action_summary": "Убедить Корнеля"})]},
        {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Корнель захлопывает замок и зовёт Миру."})]},
        {"tool_calls": [("submit_scenario_decision_v2", {"approach_id": "press_kornel_again", "action_summary": "Дожать Корнеля"})]},
        {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Корнель упрямится, вы пробираетесь наверх через люк."})]},
        {"tool_calls": [("submit_scenario_decision_v2", {"approach_id": "$improvised", "action_summary": "Счистить смолу"})]},
        {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Шестерня встаёт на место, фонарь вспыхивает!"})]},
    ])

    release_resolution = asyncio.Event()
    complete = llm.complete

    async def complete_with_reconnect(messages, **kwargs):
        calls = llm.replies[0].get("tool_calls", []) if llm.replies else []
        if calls and calls[0][1].get("outcome_text") == "Шестерня встаёт на место, фонарь вспыхивает!":
            await asyncio.wait_for(release_resolution.wait(), timeout=15)
        return await complete(messages, **kwargs)

    monkeypatch.setattr(llm, "complete", complete_with_reconnect)
    app = create_app(settings, llm=llm)
    with TestClient(app) as client:
        root = login(client, "root", "rootpass")
        assert client.post("/api/admin/users", json={"name": "Author", "password": "secret1"}, headers=root).status_code == 201
        author = login(client, "Author", "secret1")
        assert client.post("/api/admin/users", json={"name": "P2", "password": "secret1", "platform_role": "player"}, headers=root).status_code == 201
        p2 = login(client, "P2", "secret1")

        # 1. Import original JSON v2, promote to project, edit one scene & one arrow in Studio, save rev 2
        draft_id = str(uuid4())
        assert client.put(
            f"/api/author/adventure-drafts/{draft_id}",
            json={"expected_revision": 0, "document": v2_doc},
            headers=author,
        ).status_code == 200
        proj = client.post(
            f"/api/author/adventure-drafts/{draft_id}/project",
            json={"expected_revision": 1},
            headers=author,
        )
        assert proj.status_code == 200
        project_id = proj.json()["project_id"]

        edited = copy.deepcopy(v2_doc)
        edited["adventure"]["turns"][1]["nodes"][0]["objective"] = "Добейтесь ключа от башни или вскройте накладные"
        for tr in edited["adventure"]["transitions"]:
            if tr["id"] == "tr_1_improv_ok":
                tr["to_node_id"] = "n2_archive_detour"
        saved = client.put(
            f"/api/author/projects/{project_id}/adventure-document",
            json={"expected_revision": 1, "document": edited},
            headers=author,
        )
        assert saved.status_code == 200 and saved.json()["revision"] == 2

        def launch_and_join():
            created = client.post(
                f"/api/author/projects/{project_id}/scenario-games",
                json={"request_key": f"g-{uuid4()}", "players": 2, "owner_plays": True},
                headers=author,
            )
            assert created.status_code == 201, created.text
            assert created.json()["draft_revision"] == 2
            assert created.json()["turn_limit"] is None
            cid = created.json()["campaign_id"]
            inv = client.post(f"/api/campaigns/{cid}/invites", json={"max_uses": 1}, headers=author).json()["token"]
            assert client.post(f"/api/invites/{inv}/accept", headers=p2).status_code == 200

            async def add_heroes():
                async with client.app.state.sessionmaker() as db:
                    for uname in ("Author", "P2"):
                        u = await db.scalar(select(User).where(User.name == uname))
                        seat = await db.scalar(select(Seat).where(Seat.campaign_id == cid, Seat.user_id == u.id))
                        db.add(Character(
                            campaign_id=cid, seat_id=seat.id, owner_user_id=u.id,
                            name=f"Герой {uname}", status="approved", creation_method="builder",
                            sheet={
                                "schema_version": 1, "rules_version": "universal.v1", "level": 1, "xp": 0,
                                "abilities": {"str": 10, "dex": 12, "con": 10, "int": 12, "wis": 12, "cha": 12},
                                "description": {"name": f"Герой {uname}", "identity": "Матрос"},
                            },
                            resources={"hp": "20", "energies": {}},
                        ))
                    await db.commit()

            _run(add_heroes())
            assert client.post(f"/api/campaigns/{cid}/session/start", headers=author).status_code == 200
            return cid

        def next_state(ws):
            while True:
                msg = ws.portal.call(_receive_json_with_deadline, ws, 8)
                if msg["type"] == "error":
                    raise AssertionError(msg["payload"])
                if msg["type"] == "scenario.state":
                    return msg["payload"]

        def wait_state(ws, *, phase=None, min_round=1, node_id=None, status=None, count=None):
            for _ in range(25):
                ev = next_state(ws)
                if ev["round_number"] < min_round:
                    continue
                if phase is not None and ev["phase"] != phase:
                    continue
                if node_id is not None and ev.get("node_id") != node_id:
                    continue
                if status is not None and ev["status"] != status:
                    continue
                if count is not None and ev[count[0]] < count[1]:
                    continue
                return ev
            raise AssertionError(f"Timed out waiting for phase={phase} min_round={min_round} node={node_id} status={status}")

        def ready_propose_vote(ws1, ws2, round_num, prop1, prop2):
            ws1.send_json({"type": "scenario.scene.ready", "payload": {"round_number": round_num}})
            ws2.send_json({"type": "scenario.scene.ready", "payload": {"round_number": round_num}})
            wait_state(ws1, phase="collecting", min_round=round_num)
            wait_state(ws2, phase="collecting", min_round=round_num)
            ws1.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": round_num, "text": prop1}})
            wait_state(ws1, phase="collecting", min_round=round_num, count=("submitted_count", 1))
            ws2.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": round_num, "text": prop2}})
            st = wait_state(ws1, phase="voting", min_round=round_num)
            card_id = st["cards"][0]["card_id"]
            ws1.send_json({"type": "scenario.vote.cast", "payload": {"round_number": round_num, "card_id": card_id}})
            wait_state(ws1, phase="voting", min_round=round_num, count=("voted_count", 1))
            ws2.send_json({"type": "scenario.vote.cast", "payload": {"round_number": round_num, "card_id": card_id}})
            for _ in range(25):
                ev = next_state(ws1)
                if (
                    ev["round_number"] > round_num
                    or ev["phase"] in ("awaiting_roll", "resolving", "completed")
                    or ev["status"] == "finished"
                ):
                    return ev
            raise AssertionError("Timed out after voting")

        # === PLAYTHROUGH 1: Short branch to Turn 3 ending ===
        monkeypatch.setattr(Dice, "d20", lambda self: 18)
        cid1 = launch_and_join()
        with connect(client, author, cid1) as (ws1, snap1), connect(client, p2, cid1) as (ws2, _):
            assert snap1["payload"]["scenario"]["turn_number"] == 0
            # Intro -> Turn 1
            st = ready_propose_vote(ws1, ws2, 1, "Маячные", "Шторм")
            if st.get("node_id") != "n1_tower_foot":
                st = wait_state(ws1, node_id="n1_tower_foot", min_round=2)
            assert st["turns_played"] == 0
            assert "Добейтесь ключа от башни или вскройте накладные" in (st["objective"] or "")

            # Turn 1 -> convince_kornel (diff 11, d20=18 succeeds) -> n2_bell_short
            st = ready_propose_vote(ws1, ws2, 2, "Уговорить Корнеля открыть решётку", "Осмотреть ящик")
            assert st["phase"] == "awaiting_roll"
            assert st["decision"]["difficulty"] == 11
            ws1.send_json({"type": "scenario.roll.request", "payload": {"round_number": 2}})
            st = wait_state(ws1, node_id="n2_bell_short", min_round=3)
            assert st["branch_id"] == "main_signal"
            assert st["turn_number"] == 2

            # Turn 2 -> align_ratchet (diff 12, d20=18 succeeds) -> n3_ending_beacon (Turn 3)
            st = ready_propose_vote(ws1, ws2, 3, "Выровнять храповик колокола", "Позвать Миру")
            assert st["decision"]["difficulty"] == 12
            ws1.send_json({"type": "scenario.roll.request", "payload": {"round_number": 3}})
            st = wait_state(ws1, status="finished", min_round=3)
            assert st["ending_id"] == "n3_ending_beacon"
            assert st["turn_number"] == 3
            assert st["turns_played"] == 2

            # No new rounds allowed after epilogue
            ws1.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 4, "text": "После финала"}})
            assert next_of(ws1, "error")["payload"]["code"] == "scenario_rejected"

        # === PLAYTHROUGH 2: Failure + higher-diff retry + branch switch + reconnect ===
        cid2 = launch_and_join()
        with connect(client, author, cid2) as (ws1, _), connect(client, p2, cid2) as (ws2, _):
            # Intro -> Turn 1
            st = ready_propose_vote(ws1, ws2, 1, "Шторм", "Маячные")
            if st.get("node_id") != "n1_tower_foot":
                st = wait_state(ws1, node_id="n1_tower_foot", min_round=2)

            # Turn 1: fail convince_kornel (d20=2 vs 11) -> switches to n2_archive_detour
            monkeypatch.setattr(Dice, "d20", lambda self: 2)
            st = ready_propose_vote(ws1, ws2, 2, "Уговорить Корнеля", "Ждать")
            assert st["decision"]["difficulty"] == 11
            ws1.send_json({"type": "scenario.roll.request", "payload": {"round_number": 2}})
            st = wait_state(ws1, node_id="n2_archive_detour", min_round=3)
            assert st["branch_id"] == "archive_detour"
            assert st["turn_number"] == 2

            # Turn 2: retry press_kornel_again (server enforces higher difficulty 14!), fail -> n3_detour_repair
            st = ready_propose_vote(ws1, ws2, 3, "Повторно надавить на Корнеля", "Искать ключ")
            assert st["decision"]["difficulty"] == 14
            ws1.send_json({"type": "scenario.roll.request", "payload": {"round_number": 3}})
            st = wait_state(ws1, node_id="n3_detour_repair", min_round=4)
            assert st["turn_number"] == 3

            # Turn 3: the detour improvisation succeeds and the roll is saved before narration.
            monkeypatch.setattr(Dice, "d20", lambda self: 18)
            st = ready_propose_vote(ws1, ws2, 4, "Счистить смолу", "Осмотреть затвор")
            assert st["decision"]["difficulty"] == 14
            ws1.send_json({"type": "scenario.roll.request", "payload": {"round_number": 4}})
            st = wait_state(ws1, phase="resolving", min_round=4)
            assert st["roll_result"]["natural"] == 18

        with connect(client, author, cid2) as (ws_re, snap_re):
            sc_re = snap_re["payload"]["scenario"]
            try:
                assert sc_re["phase"] == "resolving"
                assert sc_re["roll_result"] == st["roll_result"]
                assert sc_re["turns_played"] == 2
            finally:
                client.portal.call(release_resolution.set)
            sc_re = wait_state(ws_re, status="finished", min_round=4)
            assert sc_re["status"] == "finished"
            assert sc_re["ending_id"] == "n4_ending_dawn"
            assert sc_re["turn_number"] == 4
            assert sc_re["turns_played"] == 3
            ws_re.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 5, "text": "Ещё ход"}})
            assert next_of(ws_re, "error")["payload"]["code"] == "scenario_rejected"
