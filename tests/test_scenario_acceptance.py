import asyncio
import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.agents.llm import ScriptedLLM
from app.db.models import (
    Character,
    Seat,
    User,
)
from app.main import create_app
from app.rules.dice import Dice
from tests.conftest import login
from tests.test_ws import _receive_json_with_deadline, connect, next_of


def _run(coro):
    return asyncio.run(coro)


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
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "action", "action_quote": "Уговорить Корнеля",
            "approach_id": "convince_kornel", "action_summary": "Убедить Корнеля"})]},
        {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Корнель отпирает решётку к колоколу."})]},
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "action", "action_quote": "Выровнять храповик",
            "approach_id": "align_ratchet", "action_summary": "Выровнять храповик"})]},
        {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Колокол гремит, путь к фонарю открыт."})]},
        # --- Game 2 (failure + retry + branch switch + reconnect: Turn 0 -> Turn 1 -> Turn 2 -> Turn 3 -> Turn 4 ending) ---
        {"tool_calls": [("submit_scenario_opening", {"blocks": [{"role": "narration", "text": opening_text}]})]},
        {"tool_calls": [("submit_scenario_intro", {"intro_text": "Отряд «Шторм» подходит к пристани."})]},
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "action", "action_quote": "Уговорить Корнеля",
            "approach_id": "convince_kornel", "action_summary": "Убедить Корнеля"})]},
        {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Корнель захлопывает замок и зовёт Миру."})]},
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "action", "action_quote": "Повторно надавить на Корнеля",
            "approach_id": "press_kornel_again", "action_summary": "Дожать Корнеля"})]},
        {"tool_calls": [("submit_scenario_resolution_v2", {"outcome_text": "Корнель упрямится, вы пробираетесь наверх через люк."})]},
        {"tool_calls": [("submit_scenario_decision_v2", {
            "kind": "action", "action_quote": "Счистить смолу",
            "approach_id": "$improvised", "action_summary": "Счистить смолу"})]},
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
            assert "turn_limit" not in created.json()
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
