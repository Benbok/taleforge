import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.agents.llm import ScriptedLLM
from app.db.models import Campaign, Character, Message, ScenarioRound, ScenarioSession, Seat, User
from app.gateway import ws as ws_mod
from app.main import create_app
from app.rules.dice import Dice
from tests.conftest import login
from tests.test_ws import connect, next_of


def example():
    path = Path(__file__).resolve().parents[1] / "web/src/author/adventure/adventure-v2.example.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _run(coro):
    return asyncio.run(coro)


def _setup_ws_game(settings, llm):
    app = create_app(settings, llm=llm)
    client_ctx = TestClient(app)
    return client_ctx


def _create_started_two_player_game(client, root):
    admin_res = client.post("/api/admin/users", json={"name": "Arty", "password": "secret1"}, headers=root)
    assert admin_res.status_code == 201
    admin = login(client, "Arty", "secret1")

    p2_res = client.post(
        "/api/admin/users",
        json={"name": "Bob", "password": "secret1", "platform_role": "player"},
        headers=root,
    )
    assert p2_res.status_code == 201
    p2 = login(client, "Bob", "secret1")

    doc = example()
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
    project_id = proj.json()["project_id"]

    created = client.post(
        f"/api/author/projects/{project_id}/scenario-games",
        json={
            "request_key": f"ws-{uuid4()}",
            "collect_duration_sec": 60,
            "voting_duration_sec": 60,
            "roll_duration_sec": 60,
            "players": 2,
            "owner_plays": True,
        },
        headers=admin,
    )
    assert created.status_code == 201
    cid = created.json()["campaign_id"]

    inv = client.post(f"/api/campaigns/{cid}/invites", json={"max_uses": 1}, headers=admin)
    assert inv.status_code == 201
    assert client.post(f"/api/invites/{inv.json()['token']}/accept", headers=p2).status_code == 200

    async def add_heroes():
        async with client.app.state.sessionmaker() as db:
            for uname in ("Arty", "Bob"):
                u = await db.scalar(select(User).where(User.name == uname))
                seat = await db.scalar(select(Seat).where(Seat.campaign_id == cid, Seat.user_id == u.id))
                db.add(
                    Character(
                        campaign_id=cid,
                        seat_id=seat.id,
                        owner_user_id=u.id,
                        name=f"Герой {uname}",
                        status="approved",
                        creation_method="builder",
                        sheet={
                            "schema_version": 1,
                            "rules_version": "universal.v1",
                            "level": 1,
                            "xp": 0,
                            "abilities": {"str": 10, "dex": 12, "con": 10, "int": 12, "wis": 14, "cha": 12},
                            "description": {"name": f"Герой {uname}", "identity": "Искатель"},
                        },
                        resources={"hp": "20", "energies": {}},
                    )
                )
            await db.commit()

    _run(add_heroes())
    assert client.post(f"/api/campaigns/{cid}/session/start", headers=admin).status_code == 200
    return admin, p2, cid


def test_scenario_ws_privacy_turns_reconnect_and_no_maps(settings, monkeypatch):
    monkeypatch.setattr(Dice, "d20", lambda self: 18)
    # Spy on legacy map handlers and map generation to prove they are never called.
    map_calls = []

    async def forbid_map(*args, **kwargs):
        map_calls.append("map_op")
        raise AssertionError("Map operation should never be called")

    assert not hasattr(ws_mod, "_map")
    assert not hasattr(ws_mod, "_step")
    assert not hasattr(ws_mod, "_traverse")
    assert not hasattr(ws_mod, "_route")

    from app.core.universal import orientation_generation

    async def forbid_gen(*args, **kwargs):
        map_calls.append("map_gen")
        raise AssertionError("Map generation should never be called")

    monkeypatch.setattr(orientation_generation, "prepare_party_maps", forbid_gen)
    monkeypatch.setattr(orientation_generation, "generate_for_viewer", forbid_map)

    llm = ScriptedLLM(
        [
            # Round 1 (intro): GM weaves winning team name and hero roster into opening.
            {
                "tool_calls": [
                    (
                        "submit_scenario_intro",
                        {
                            "npc_lines": [
                                {"speaker": "Смотритель Корнель", "text": "Записал «Искатели». Поднимайтесь наверх."},
                            ],
                            "intro_text": "Герой Arty и Герой Bob выходят к причалу перед башней маяка.",
                        },
                    )
                ]
            },
            {
                "tool_calls": [
                    (
                        "submit_scenario_decision_v2",
                        {
                            "kind": "action",
                            "action_quote": "Убедить Корнеля",
                            "approach_id": "convince_kornel",
                            "action_summary": "Убедить Корнеля открыть решётку",
                            "risk": "Потеря времени",
                        },
                    )
                ]
            },
            {
                "tool_calls": [
                    (
                        "submit_scenario_resolution_v2",
                        {
                            "outcome_text": "Корнель отпирает замок решётки.",
                            "outcome_npc_lines": [{"speaker": "Смотритель Корнель", "text": "Идите быстрее к колоколу."}],
                            "scene": [
                                {"role": "narration", "text": "Лестница выводит к туманному колоколу."},
                            ],
                        },
                    )
                ]
            },
        ]
    )

    with TestClient(create_app(settings, llm=llm)) as client:
        client.app.state.master.narrative_preparer = None
        client.app.state.master.signal_recovery = lambda: None
        if getattr(client.app.state.master, "_recovery", None):
            client.app.state.master._recovery.cancel()
        if getattr(client.app.state, "sfx_delivery", None) and client.app.state.sfx_delivery.task:
            client.app.state.sfx_delivery.task.cancel()

        root = login(client, "root", "rootpass")
        p1, p2, cid = _create_started_two_player_game(client, root)
        assert client.post(f"/api/campaigns/{cid}/orientation-map", headers=p1,
                           json={"location_id": "hall"}).status_code == 409
        assert client.post(f"/api/campaigns/{cid}/turns/old-turn/narration", headers=p1).status_code == 409

        with connect(client, p1, cid) as (ws1, snap1), connect(client, p2, cid) as (ws2, snap2):
            sc1 = snap1["payload"]["scenario"]
            sc2 = snap2["payload"]["scenario"]
            assert sc1["phase"] == "presenting"
            assert sc1["scene_message_id"]
            assert sc1["round_number"] == 1
            assert sc1["round_kind"] == "intro"
            assert sc1["party_name"] is None
            assert sc1["cards"] == []
            assert sc2["cards"] == []

            # Map operations are disabled on WS and do not invoke _map/_step/_traverse/_route.
            ws1.send_json({"type": "map.get", "payload": {}})
            assert next_of(ws1, "error")["payload"]["code"] == "map_disabled"
            ws1.send_json({"type": "map.step", "payload": {"cell": [1, 1]}})
            assert next_of(ws1, "error")["payload"]["code"] == "map_disabled"
            ws1.send_json({"type": "map.traverse", "payload": {"passage_ref": "east_corridor"}})
            assert next_of(ws1, "error")["payload"]["code"] == "map_disabled"
            assert map_calls == []

            # p1 saves a private draft: ONLY p1 gets scenario.state, p2 still has no cards/draft of p1.
            ws1.send_json({"type": "scenario.draft.save", "payload": {"round_number": 1, "text": "Тайный черновик P1"}})
            st1 = next_of(ws1, "scenario.state")["payload"]
            assert st1["my_entry"]["draft_text"] == "Тайный черновик P1"
            assert st1["cards"] == []

            def wait_phase(ws, target_phase, *, min_round=1):
                for _ in range(15):
                    ev = next_of(ws, "scenario.state")["payload"]
                    if ev["phase"] == target_phase and ev["round_number"] >= min_round:
                        return ev
                raise AssertionError(f"Did not reach {target_phase}")

            def start_collection(number):
                for ws in (ws1, ws2):
                    ws.send_json({"type": "scenario.scene.ready", "payload": {"round_number": number}})
                return wait_phase(ws1, "collecting", min_round=number), wait_phase(ws2, "collecting", min_round=number)

            start_collection(1)

            # Round 1 (intro): propose team names, vote -> GM integrates team name + heroes -> Round 2 (turn)!
            ws1.send_json({
                "type": "scenario.proposal.submit",
                "payload": {"round_number": 1, "text": "Искатели"},
            })
            next_of(ws1, "scenario.state")
            next_of(ws2, "scenario.state")
            ws2.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 1, "text": "Ночные Совы"}})
            intro_v1 = wait_phase(ws1, "voting", min_round=1)
            intro_v2 = wait_phase(ws2, "voting", min_round=1)
            assert intro_v1["round_kind"] == "intro"
            assert len(intro_v1["cards"]) == 2
            assert [c["votes"] for c in intro_v1["cards"]] == [0, 0]
            assert intro_v2["phase"] == "voting"

            team_card_id = next(c["card_id"] for c in intro_v1["cards"] if c["text"] == "Искатели")
            ws1.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 1, "card_id": team_card_id}})
            next_of(ws1, "scenario.state")
            next_of(ws2, "scenario.state")
            ws2.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 1, "card_id": team_card_id}})

            intro_msg = next_of(ws1, "message.new")["payload"]
            assert "Искатели" in intro_msg["content"]
            blocks = intro_msg["data"]["journal"]
            assert any(block["role"] == "npc" and block["speaker"] == "Смотритель Корнель" for block in blocks)
            assert blocks[-1]["role"] == "master" and blocks[-1]["action"] == "propose"
            assert "Добейтесь доступа за решётку на лестницу" in blocks[-1]["text"]
            presentation = wait_phase(ws1, "presenting", min_round=2)
            assert presentation["scene_message_id"] == intro_msg["id"]
            r2_st1, r2_st2 = start_collection(2)
            assert r2_st1["round_number"] == 2
            assert r2_st1["round_kind"] == "turn"
            assert r2_st1["party_name"] == "Искатели"
            assert r2_st1["turns_played"] == 0
            assert r2_st2["party_name"] == "Искатели"

            # Round 2 (turn 1): propose actions -> vote -> decide -> awaiting_roll -> roll -> resolve!
            ws2.send_json({
                "type": "scenario.proposal.submit",
                "payload": {"round_number": 2, "text": "Осмотреть вахтенный ящик"},
            })
            next_of(ws1, "scenario.state")
            next_of(ws2, "scenario.state")

            ws1.send_json({"type": "scenario.proposal.submit", "payload": {"round_number": 2, "text": "Убедить Корнеля"}})
            vote_st1 = wait_phase(ws1, "voting", min_round=2)
            vote_st2 = wait_phase(ws2, "voting", min_round=2)
            assert vote_st1["phase"] == "voting"
            assert len(vote_st1["cards"]) == 2
            assert [c["votes"] for c in vote_st1["cards"]] == [0, 0]
            assert vote_st2["phase"] == "voting"

            # Both vote for p1's card -> deciding -> AI master decides check -> awaiting_roll!
            p1_card_id = next(c["card_id"] for c in vote_st1["cards"] if c["text"] == "Убедить Корнеля")
            ws1.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 2, "card_id": p1_card_id}})
            for ws in (ws1, ws2):
                update = wait_phase(ws, "voting", min_round=2)
                assert update["voted_count"] == 1
                assert {c["card_id"]: c["votes"] for c in update["cards"]} == {
                    c["card_id"]: int(c["card_id"] == p1_card_id) for c in vote_st1["cards"]
                }
                assert update["my_entry"]["vote_card_id"] == (p1_card_id if ws is ws1 else None)

            ws2.send_json({"type": "scenario.vote.cast", "payload": {"round_number": 2, "card_id": p1_card_id}})

            check_msg = next_of(ws1, "message.new")["payload"]
            assert check_msg["data"]["journal"][0]["role"] == "hero"
            assert check_msg["data"]["journal"][-1]["action"] == "roll"
            roll_st1 = wait_phase(ws1, "awaiting_roll", min_round=2)
            roll_st2 = wait_phase(ws2, "awaiting_roll", min_round=2)
            assert roll_st1["can_roll"] is True
            assert roll_st2["can_roll"] is False

            # Non-winner p2 cannot roll.
            ws2.send_json({"type": "scenario.roll.request", "payload": {"round_number": 2}})
            assert next_of(ws2, "error")["payload"]["code"] == "scenario_rejected"

            # Winner p1 rolls -> master resolves -> new narration message in feed + round 3 collecting!
            class TurnTTS:
                enabled = True

                def __init__(self):
                    self.parts = []

                def get_engine(self, provider):
                    return self

                async def voice_for_narration(self, media_dir, campaign_id, text, **kwargs):
                    clip = {"id": f"turn-clip-{len(self.parts) + 1}"}
                    self.parts.append(clip)
                    return clip

            master = client.app.state.master
            master.tts = TurnTTS()

            async def enable_turn_voice():
                async with client.app.state.sessionmaker() as db:
                    campaign = await db.get(Campaign, cid)
                    campaign.settings = {**campaign.settings, "tts_enabled": True}
                    await db.commit()

            _run(enable_turn_voice())
            ws1.send_json({"type": "scenario.roll.request", "payload": {"round_number": 2}})
            feed_msg = next_of(ws1, "message.new")["payload"]
            assert "Корнель отпирает замок решётки." in feed_msg["content"]
            assert feed_msg["data"]["journal"][-1]["role"] == "master"
            assert feed_msg["data"]["journal"][-1]["action"] == "propose"
            assert "Освободите храповик туманного колокола" in feed_msg["data"]["journal"][-1]["text"]
            wait_phase(ws1, "presenting", min_round=3)

            async def recorded_turn():
                await asyncio.gather(*list(master._background))
                async with client.app.state.sessionmaker() as db:
                    return (await db.get(Message, feed_msg["id"])).data

            assert client.portal is not None
            voice_data = client.portal.call(recorded_turn)
            assert voice_data["voices"] == master.tts.parts
            assert voice_data["voice_parts"] == len(master.tts.parts) > 0
            next_round_st1, _ = start_collection(3)
            assert next_round_st1["round_number"] == 3
            assert next_round_st1["turns_played"] == 1
            assert next_round_st1["node_id"] == "n2_bell_short"
            quest = next_round_st1["quest_progress"]
            assert quest["active_task_id"] == "restore_signal"
            journal = client.get(f"/api/campaigns/{cid}/scenario-log", headers=p1)
            assert journal.status_code == 200
            assert [entry["round_number"] for entry in journal.json()] == [2, 1]
            assert journal.json()[0]["summary"] == "Корнель отпирает замок решётки."

        # Simulate expired collecting window in round 3 -> reconnect via campaign.join updates from server snapshot!
        async def expire_round_3():
            async with client.app.state.sessionmaker() as db:
                sc = await db.scalar(select(ScenarioSession).where(ScenarioSession.campaign_id == cid))
                r3 = await db.scalar(
                    select(ScenarioRound).where(ScenarioRound.session_id == sc.id, ScenarioRound.round_number == 3)
                )
                r3.deadline_at = datetime.now(UTC) - timedelta(seconds=5)
                await db.commit()

        _run(expire_round_3())

        with connect(client, p1, cid) as (ws1_re, snap_re):
            sc_re = snap_re["payload"]["scenario"]
            # Empty round 3 expired -> server snapshot immediately returns round 4 collecting!
            assert sc_re["round_number"] == 4
            assert sc_re["phase"] == "collecting"
            assert sc_re["turns_played"] == 1

        assert map_calls == []
