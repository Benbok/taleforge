import asyncio
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.campaigns import AccessDenied, Conflict
from app.core.scenario_game.recovery import ScenarioRunner
from app.core.scenario_game.turns import (
    PHASE_AWAITING_ROLL,
    PHASE_COLLECTING,
    PHASE_COMPLETED,
    PHASE_DECIDING,
    PHASE_RESOLVING,
    PHASE_VOTING,
    advance_due_round,
    apply_master_decision,
    cast_vote,
    current_round,
    finish_round_resolution,
    mark_scene_ready,
    roll_check,
    round_view_for_user,
    save_draft,
    submit_proposal,
)
from app.db.models import Campaign, Character, Message, ScenarioSession, Seat, User
from app.rules.dice import Dice
from tests.conftest import login


@pytest.fixture(autouse=True)
def _use_only_the_test_clock(client):
    # Эти тесты сами двигают таймеры. Серверный цикл использует реальные часы.
    client.portal.call(client.app.state.scenario_runner.stop)


def example():
    path = Path(__file__).resolve().parents[1] / "web/src/author/adventure/adventure-v2.example.json"
    return json.loads(path.read_text(encoding="utf-8"))


class FakeClock:
    def __init__(self, start: datetime | None = None):
        self.current = start or datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


def _run(coro):
    return asyncio.run(coro)


def _setup_three_player_game(client, admin, root, *, collect_sec=30, voting_sec=20, roll_sec=15):
    doc = example()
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
    project_id = proj.json()["project_id"]

    created = client.post(
        f"/api/author/projects/{project_id}/scenario-games",
        json={
            "request_key": f"req-{uuid4()}",
            "collect_duration_sec": collect_sec,
            "voting_duration_sec": voting_sec,
            "roll_duration_sec": roll_sec,
            "players": 3,
            "owner_plays": True,
        },
        headers=admin,
    )
    assert created.status_code == 201, created.text
    campaign_id = created.json()["campaign_id"]

    invite = client.post(
        f"/api/campaigns/{campaign_id}/invites",
        json={"max_uses": 3},
        headers=admin,
    )
    assert invite.status_code == 201, invite.text
    token = invite.json()["token"]

    users = []
    for name in ("P2", "P3"):
        u = client.post(
            "/api/admin/users",
            json={"name": name, "password": "secret1", "platform_role": "player"},
            headers=root,
        )
        assert u.status_code == 201, u.text
        h = login(client, name, "secret1")
        acc = client.post(f"/api/invites/{token}/accept", headers=h)
        assert acc.status_code == 200, acc.text
        users.append((u.json()["id"], h))

    async def seed_heroes():
        async with client.app.state.sessionmaker() as db:
            seats = await db.scalars(select(Seat).where(
                Seat.campaign_id == campaign_id, Seat.role == "player", Seat.user_id.is_not(None),
            ))
            for seat in seats:
                db.add(Character(
                    campaign_id=campaign_id, seat_id=seat.id, owner_user_id=seat.user_id,
                    name=f"Hero {seat.position}", status="approved", creation_method="builder",
                    sheet={"schema_version": 1, "rules_version": "universal.v1", "level": 1,
                           "abilities": dict.fromkeys(("str", "dex", "con", "int", "wis", "cha"), 10)},
                ))
            await db.commit()

    client.portal.call(seed_heroes)
    started = client.post(f"/api/campaigns/{campaign_id}/session/start", headers=admin)
    assert started.status_code == 200, started.text

    async def load_ids():
        async with client.app.state.sessionmaker() as db:
            owner = await db.scalar(select(User).where(User.name == "Arty"))
            scenario = await db.scalar(select(ScenarioSession).where(ScenarioSession.campaign_id == campaign_id))
            for user_id in (owner.id, users[0][0], users[1][0]):
                await mark_scene_ready(db, campaign_id, user_id, 1)
            await db.commit()
            return owner.id, scenario.id

    owner_id, scenario_id = _run(load_ids())
    return campaign_id, scenario_id, [owner_id, users[0][0], users[1][0]], token


def test_full_turn_cycle_and_shortened_transitions(client, admin, root):
    campaign_id, scenario_id, (u1, u2, u3), _ = _setup_three_player_game(
        client, admin, root, collect_sec=30, voting_sec=20, roll_sec=15
    )
    clock = FakeClock()

    async def step_empty_collection_and_clear_draft():
        maker = client.app.state.sessionmaker
        # Reset round 1 deadline relative to FakeClock for deterministic testing.
        async with maker() as db:
            r1 = await current_round(db, scenario_id, 1)
            r1.deadline_at = clock() + timedelta(seconds=30)
            await db.commit()

        # u1 saves text then clears it before deadline; u2 saves whitespace only.
        async with maker() as db:
            await save_draft(db, campaign_id, u1, 1, "Осмотреть стену", now_fn=clock)
            await save_draft(db, campaign_id, u1, 1, "   ", now_fn=clock)
            await save_draft(db, campaign_id, u2, 1, "  \n ", now_fn=clock)
            await db.commit()

        # Drafts remain hidden from others during collecting.
        async with maker() as db:
            sc = await db.get(ScenarioSession, scenario_id)
            view_u3 = await round_view_for_user(db, sc, u3, now_fn=clock)
            assert view_u3["phase"] == PHASE_COLLECTING
            assert view_u3["cards"] == []
            assert view_u3["my_entry"]["draft_text"] == ""

        # Advance past deadline -> empty collection repeats collecting with round_number=2, turns_played=0.
        clock.advance(31)
        async with maker() as db:
            r2 = await advance_due_round(db, campaign_id, now_fn=clock)
            await db.commit()
            assert r2 is not None
            assert r2.round_number == 2
            assert r2.phase == PHASE_COLLECTING
            sc = await db.get(ScenarioSession, scenario_id)
            assert sc.turns_played == 0

    _run(step_empty_collection_and_clear_draft())

    async def step_collecting_voting_check_and_roll():
        maker = client.app.state.sessionmaker
        # In round 2: u1 submits, u2 leaves non-empty draft, u3 leaves empty -> deadline yields 2 cards -> voting.
        async with maker() as db:
            await submit_proposal(db, campaign_id, u1, 2, "Прочесть герб на стене", now_fn=clock)
            await save_draft(db, campaign_id, u2, 2, "Поговорить со сторожем Иларом", now_fn=clock)
            await db.commit()

        # Delayed command for round 1 is rejected.
        async with maker() as db:
            with pytest.raises(Conflict):
                await submit_proposal(db, campaign_id, u3, 1, "Опоздавшая заявка", now_fn=clock)
            await db.rollback()

        clock.advance(31)
        async with maker() as db:
            r2 = await advance_due_round(db, campaign_id, now_fn=clock)
            await db.commit()
            assert r2.phase == PHASE_VOTING
            assert [c["text"] for c in r2.cards] == [
                "Прочесть герб на стене",
                "Поговорить со сторожем Иларом",
            ]

            # Every card starts with zero votes.
            sc = await db.get(ScenarioSession, scenario_id)
            view_u3 = await round_view_for_user(db, sc, u3, now_fn=clock)
            assert [c["votes"] for c in view_u3["cards"]] == [0, 0]

        # All 3 vote (u3 didn't submit a card, still votes!). u1 wins 2:1, voting closes early.
        async with maker() as db:
            await cast_vote(db, campaign_id, u1, 2, f"c_{u1}", now_fn=clock)
            sc = await db.get(ScenarioSession, scenario_id)
            view_u3 = await round_view_for_user(db, sc, u3, now_fn=clock)
            assert {c["card_id"]: c["votes"] for c in view_u3["cards"]} == {f"c_{u1}": 1, f"c_{u2}": 0}
            assert view_u3["my_entry"]["vote_card_id"] is None
            with pytest.raises(Conflict):
                await cast_vote(db, campaign_id, u1, 2, f"c_{u2}", now_fn=clock)
            await cast_vote(db, campaign_id, u2, 2, f"c_{u2}", now_fn=clock)
            r2 = await cast_vote(db, campaign_id, u3, 2, f"c_{u1}", now_fn=clock)
            await db.commit()
            assert r2.phase == PHASE_DECIDING
            assert r2.selected_user_id == u1

            sc = await db.get(ScenarioSession, scenario_id)
            view_u1 = await round_view_for_user(db, sc, u1, now_fn=clock)
            assert {c["card_id"]: c["votes"] for c in view_u1["cards"]} == {f"c_{u1}": 2, f"c_{u2}": 1}

        # Master decides check -> awaiting_roll; only winner u1 can roll manually.
        async with maker() as db:
            r2, _ = await apply_master_decision(
                db,
                campaign_id,
                2,
                {"kind": "check", "trait": "wis", "difficulty": 10, "action_summary": "Расшифровать герб"},
                now_fn=clock,
            )
            await db.commit()
            assert r2.phase == PHASE_AWAITING_ROLL

        async with maker() as db:
            sc = await db.get(ScenarioSession, scenario_id)
            assert (await round_view_for_user(db, sc, u2, now_fn=clock))["can_roll"] is False
            assert (await round_view_for_user(db, sc, u1, now_fn=clock))["can_roll"] is True
            with pytest.raises(AccessDenied):
                await roll_check(db, campaign_id, u2, 2, now_fn=clock, dice=Dice(seed=1))
            await db.rollback()

            r2 = await roll_check(db, campaign_id, u1, 2, now_fn=clock, dice=Dice(seed=7))
            await db.commit()
            assert r2.phase == PHASE_RESOLVING
            assert r2.roll_result["auto_rolled"] is False
            assert 1 <= r2.roll_result["natural"] <= 20

        # Resolve round 2 -> turns_played becomes 1, opens round 3.
        async with maker() as db:
            sc, r3, msgs = await finish_round_resolution(
                db,
                campaign_id,
                2,
                narration_text="Вы разбираете узор печати.",
                now_fn=clock,
            )
            await db.commit()
            assert sc.turns_played == 1
            assert r3.round_number == 3
            assert r3.phase == PHASE_COLLECTING
            assert len(msgs) == 1

    _run(step_collecting_voting_check_and_roll())

    async def step_single_card_obvious_and_graph_finish():
        maker = client.app.state.sessionmaker
        # Single non-empty draft -> skips voting, straight to deciding.
        async with maker() as db:
            await save_draft(db, campaign_id, u2, 3, "Обойти в Восточную крипту", now_fn=clock)
            await db.commit()
        clock.advance(31)
        async with maker() as db:
            r3 = await advance_due_round(db, campaign_id, now_fn=clock)
            await db.commit()
            assert r3.phase == PHASE_DECIDING
            assert r3.selected_user_id == u2

        # A clarification keeps the current node and opens a new collection after narration.
        async with maker() as db:
            r3, _ = await apply_master_decision(
                db, campaign_id, 3, {"kind": "clarification"}, now_fn=clock,
            )
            assert r3.phase == PHASE_RESOLVING
            _, r4, msgs = await finish_round_resolution(
                db, campaign_id, 3, narration_text="The wall is solid.", consume_turn=False,
                now_fn=clock,
            )
            await db.commit()
            assert r4.round_number == 4
            assert r4.phase == PHASE_COLLECTING
            assert len(msgs) == 1
            sc = await db.get(ScenarioSession, scenario_id)
            assert sc.turns_played == 1

        # A resolved graph ending closes the session.
        async with maker() as db:
            await save_draft(db, campaign_id, u3, 4, "Осмотреть саркофаг", now_fn=clock)
            await db.commit()
        clock.advance(31)
        async with maker() as db:
            r4 = await advance_due_round(db, campaign_id, now_fn=clock)
            assert r4.phase == PHASE_DECIDING
            r4, _ = await apply_master_decision(
                db,
                campaign_id,
                4,
                {"kind": "obvious", "action_summary": "Осмотреть саркофаг"},
                now_fn=clock,
            )
            assert r4.phase == PHASE_RESOLVING
            sc, next_r, _ = await finish_round_resolution(
                db,
                campaign_id,
                4,
                narration_text="Время на исследование вышло.",
                ending_id="n3_ending_beacon",
                now_fn=clock,
            )
            await db.commit()
            assert next_r is None
            assert sc.turns_played == 2
            assert sc.status == "finished"
            assert sc.ending_id == "n3_ending_beacon"
            camp = await db.get(Campaign, campaign_id)
            assert camp.status == "ended"

    _run(step_single_card_obvious_and_graph_finish())


def test_tie_break_zero_votes_auto_roll_mid_round_join_and_reconnect(client, admin, root):
    campaign_id, scenario_id, (u1, u2, u3), token = _setup_three_player_game(
        client, admin, root, collect_sec=30, voting_sec=20, roll_sec=15
    )
    clock = FakeClock()

    # Add a 4th seat and invite player 4 DURING round 1!
    invite2 = client.post(f"/api/campaigns/{campaign_id}/invites", json={"max_uses": 1}, headers=admin)
    assert invite2.status_code == 201
    seat_add = client.post(f"/api/campaigns/{campaign_id}/seats", headers=admin)
    assert seat_add.status_code == 201
    p4_res = client.post(
        "/api/admin/users",
        json={"name": "P4", "password": "secret1", "platform_role": "player"},
        headers=root,
    )
    assert p4_res.status_code == 201
    u4 = p4_res.json()["id"]
    p4_headers = login(client, "P4", "secret1")
    assert client.post(f"/api/invites/{invite2.json()['token']}/accept", headers=p4_headers).status_code == 200

    async def run_scenario():
        maker = client.app.state.sessionmaker
        async with maker() as db:
            r1 = await current_round(db, scenario_id, 1)
            r1.deadline_at = clock() + timedelta(seconds=30)
            await db.commit()

        # Mid-round joiner u4 cannot submit in round 1.
        async with maker() as db:
            with pytest.raises(AccessDenied):
                await save_draft(db, campaign_id, u4, 1, "Врываюсь посреди хода", now_fn=clock)
            await db.rollback()

        # Early close when all 3 frozen participants (u1, u2, u3) submit before deadline!
        async with maker() as db:
            await submit_proposal(db, campaign_id, u1, 1, "Идея 1", now_fn=clock)
            await submit_proposal(db, campaign_id, u2, 1, "Идея 2", now_fn=clock)
            r1 = await submit_proposal(db, campaign_id, u3, 1, "Идея 3", now_fn=clock)
            await db.commit()
            assert r1.phase == PHASE_VOTING

        # Zero votes -> deadline triggers tie-break among all 3 cards with fixed RNG.
        clock.advance(21)
        expected_rng = random.Random(42)
        expected_winner = expected_rng.choice([f"c_{u1}", f"c_{u2}", f"c_{u3}"])
        async with maker() as db:
            r1 = await advance_due_round(db, campaign_id, now_fn=clock, rng=random.Random(42))
            await db.commit()
            assert r1.phase == PHASE_DECIDING
            assert r1.selected_card_id == expected_winner

        # Check -> awaiting_roll -> deadline expires -> auto_rolled=True!
        async with maker() as db:
            r1, _ = await apply_master_decision(
                db,
                campaign_id,
                1,
                {"kind": "check", "trait": "cha", "difficulty": 12},
                now_fn=clock,
            )
            await db.commit()
            assert r1.phase == PHASE_AWAITING_ROLL

        # Reconnect projection shows awaiting_roll and can_roll for winner only.
        async with maker() as db:
            sc = await db.get(ScenarioSession, scenario_id)
            v = await round_view_for_user(db, sc, r1.selected_user_id, now_fn=clock)
            assert v["phase"] == PHASE_AWAITING_ROLL
            assert v["can_roll"] is True

        clock.advance(16)
        async with maker() as db:
            r1 = await advance_due_round(db, campaign_id, now_fn=clock, dice=Dice(seed=99))
            await db.commit()
            assert r1.phase == PHASE_RESOLVING
            assert r1.roll_result["auto_rolled"] is True

        # Finish round 1 -> round 2 now includes u4!
        async with maker() as db:
            _, r2, _ = await finish_round_resolution(db, campaign_id, 1, narration_text="Итог хода 1.", now_fn=clock)
            await db.commit()
            assert r2.round_number == 2
            await save_draft(db, campaign_id, u4, 2, "Теперь я в игре!", now_fn=clock)
            await db.commit()

    _run(run_scenario())


def test_recovery_and_concurrent_workers_single_roll(client, admin, root):
    campaign_id, scenario_id, (u1, u2, _), _ = _setup_three_player_game(
        client, admin, root, collect_sec=30, voting_sec=20, roll_sec=15
    )
    clock = FakeClock()

    async def setup_due_roll():
        maker = client.app.state.sessionmaker
        async with maker() as db:
            r1 = await current_round(db, scenario_id, 1)
            r1.deadline_at = clock() + timedelta(seconds=30)
            await save_draft(db, campaign_id, u1, 1, "Прочесть герб", now_fn=clock)
            await db.commit()
        clock.advance(31)
        async with maker() as db:
            r1 = await advance_due_round(db, campaign_id, now_fn=clock)
            assert r1.phase == PHASE_DECIDING
            await apply_master_decision(
                db,
                campaign_id,
                1,
                {"kind": "check", "trait": "wis", "difficulty": 11},
                now_fn=clock,
            )
            await db.commit()
        clock.advance(16)

    _run(setup_due_roll())

    # Race two concurrent workers on the due roll + verify recovery runner calls master_driver on resolving!
    driven = []

    async def fake_master_driver(cid: str):
        driven.append(cid)
        async with client.app.state.sessionmaker() as db:
            await finish_round_resolution(db, cid, 1, narration_text="Восстановленный итог.", now_fn=clock)
            await db.commit()

    async def race_workers():
        maker = client.app.state.sessionmaker

        async def worker():
            async with maker() as db:
                res = await advance_due_round(db, campaign_id, now_fn=clock, dice=Dice(seed=11))
                await db.commit()
                return res

        r_a, r_b = await asyncio.gather(worker(), worker())
        assert (r_a is not None) != (r_b is not None) or (
            # In SQLite, concurrent transactions may serialize; at most one produces a transition.
            (r_a is not None and r_b is None) or (r_a is None and r_b is not None)
        )

        # Now round 1 is in PHASE_RESOLVING; recovery runner picks up interrupted resolution!
        runner = ScenarioRunner(maker, dice_factory=lambda: Dice(seed=11), master_driver=fake_master_driver)
        processed = await runner.recover_once(now_fn=clock)
        assert processed == [campaign_id]
        assert driven == [campaign_id]

        async with maker() as db:
            r1 = await current_round(db, scenario_id, 1)
            r2 = await current_round(db, scenario_id, 2)
            assert r1.phase == PHASE_COMPLETED
            assert r1.roll_result is not None
            assert r2.phase == PHASE_COLLECTING
            msgs = list((await db.scalars(select(Message).where(Message.campaign_id == campaign_id))).all())
            assert any("Восстановленный итог." in m.content for m in msgs)

    _run(race_workers())
