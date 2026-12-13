import asyncio
import copy
import hashlib
import json
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select

from app.agents.llm import ScriptedLLM
from app.agents.master.service import MasterService
from app.core.chat import message_payload
from app.core.scenario_game.session import ScenarioGameCreateRequest
from app.core.scenario_game.slides import journal_audio_for, journal_slides, slide_voice_key
from app.core.scenario_game.turns import advance_due_round
from app.db.models import ImportedAdventureDraftRevision, Message, ScenarioRound, ScenarioSession
from tests.conftest import login
from tests.test_adventure_drafts import second_admin


def example():
    path = Path(__file__).resolve().parents[1] / "web/src/author/adventure/adventure-v2.example.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_quest_progress_groups_discoveries_and_advances_by_authored_conditions():
    from app.core.scenario_game.journal import scene_goal_prompt
    from app.core.scenario_game.resolution import apply_intro_transition_v2
    from app.core.scenario_game.session import build_initial_state, public_scenario_view
    from app.db.models import ScenarioSession

    document = example()
    adventure = document["adventure"]
    adventure["tasks"].append({
        **copy.deepcopy(adventure["tasks"][0]),
        "id": "find_key",
        "title": "Забрать ключ фонарщика",
        "routes": [],
        "completion": {"mode": "all", "predicates": [{"kind": "party_has_item", "target_id": "lantern_key"}]},
    })
    adventure["quests"][0]["task_ids"].append("find_key")
    state = build_initial_state(document)
    state, _ = apply_intro_transition_v2(document, state, team_name="Вахта", round_number=1)
    previous_state = copy.deepcopy(state)
    state["revealed_clue_ids"] = ["oil_ledger_clue"]
    scenario = ScenarioSession(
        state=state, status="active", turns_played=0,
        id="s", campaign_id="c", project_id="p", draft_id="d", draft_revision=1,
        settings_locked=True, collect_duration_sec=60, voting_duration_sec=60, roll_duration_sec=60,
    )

    progress = public_scenario_view(scenario, document).quest_progress
    assert progress.active_task_id == "restore_signal" and progress.active_task_number == 1
    assert progress.total_tasks == 2
    assert [task.id for task in progress.tasks] == ["restore_signal"]
    assert [(entry.kind, entry.id) for entry in progress.tasks[0].evidence] == [("clue", "oil_ledger_clue")]
    scene = [{"role": "narration", "text": "Вы заметили расхождение в накладной."}]
    objective = {
        "quest_task_id": "restore_signal",
        "evidence": "Вы заметили расхождение в накладной.",
        "text": "Добейтесь доступа за решётку на лестницу.",
    }
    authored_objective = adventure["turns"][1]["nodes"][0]["objective"]
    assert scene_goal_prompt(document, state, scene, objective)["text"].startswith(authored_objective)
    fallback = scene_goal_prompt(document, state, scene, None, previous_state=previous_state)["text"]
    assert "Добейтесь доступа за решётку" in fallback

    state["passages"]["lantern_stairs"]["open"] = True
    progress = public_scenario_view(scenario, document).quest_progress
    assert progress.active_task_id == "find_key" and progress.active_task_number == 2
    assert progress.tasks[0].completed
    prompt = scene_goal_prompt(document, state, scene, objective)["text"]
    assert prompt.startswith(authored_objective)

    state["party_item_ids"].append("lantern_key")
    progress = public_scenario_view(scenario, document).quest_progress
    assert progress.active_task_id is None
    assert all(task.completed for task in progress.tasks)
    assert any(entry.kind == "item" and entry.id == "lantern_key" for entry in progress.tasks[1].evidence)


def test_opening_keeps_the_eastern_corridor_in_the_same_sentence():
    arrival = (
        "На сырых плитах Зала Мёртвых потрескивает факел. "
        "У дальней стены виднеется неглубокая ниша и узкий проём, ведущий в Восточный коридор. "
        "За решёткой слышен звон старых цепей."
    )
    passage = arrival[arrival.index("У дальней стены"):arrival.index("Восточный коридор.") + len("Восточный коридор.")]
    previous_voice = {"voice": {"id": "complete"}}
    data = {
        "journal": [{"role": "narration", "text": arrival}],
        "journal_audio": {"0": previous_voice, "1": {"voice": {"id": "cut"}}},
    }
    slides = journal_slides(data)
    pages = [slide["text"] for slide in slides]
    assert any(passage in page for page in pages)
    assert " ".join(" ".join(pages).split()) == " ".join(arrival.split())
    assert journal_audio_for(data, slides) == {"0": previous_voice}

    new_voice = {"voice": {"id": "corrected"}}
    index = next(i for i, page in enumerate(pages) if passage in page)
    data["journal_audio"][slide_voice_key(pages[index])] = new_voice
    assert journal_audio_for(data, slides)[str(index)] == new_voice


def test_pagination_keeps_a_sentence_longer_than_any_typical_slide_intact():
    long_sentence = "Господин И. Петров " + "видит то, что раньше было скрыто, " * 23 + "и останавливается."
    next_paragraph = "За дверью слышен шёпот."
    data = {"journal": [{"role": "narration", "text": f"{long_sentence}\n\n{next_paragraph}"}]}
    assert [slide["text"] for slide in journal_slides(data)] == [long_sentence, next_paragraph]


def test_opening_an_earlier_slide_extends_the_running_audio_queue():
    requested = {3: None}
    played = []

    async def get_message(*_args):
        blocks = [{"role": "narration", "text": str(index)} for index in range(5)]
        return SimpleNamespace(data={"journal": blocks})

    @asynccontextmanager
    async def maker():
        yield SimpleNamespace(get=get_message)

    async def synthesize(_message_id, index):
        played.append(index)
        if index == 3:
            requested[0] = None

    service = SimpleNamespace(_slide_requests={"message": requested}, maker=maker, voice_message=synthesize)
    asyncio.run(MasterService._voice_slide_queue(service, "message", 3))
    assert played == [3, 0, 1, 2, 4]


def _promote_example(client, admin, document=None):
    doc = document or example()
    draft_id = str(uuid4())
    draft_url = f"/api/author/adventure-drafts/{draft_id}"
    put = client.put(draft_url, json={"expected_revision": 0, "document": doc}, headers=admin)
    assert put.status_code == 200, put.text
    promoted = client.post(f"{draft_url}/project", json={"expected_revision": 1}, headers=admin)
    assert promoted.status_code == 200, promoted.text
    return promoted.json()["project_id"], draft_id, 1


def _run_db(client, fn):
    async def runner():
        async with client.app.state.sessionmaker() as db:
            return await fn(db)

    return asyncio.run(runner())


def test_opening_validation_and_initial_intro_state(client, admin):
    # Missing opening turn is rejected by schema/validation.
    missing_opening = copy.deepcopy(example())
    missing_opening["adventure"]["turns"] = missing_opening["adventure"]["turns"][1:]
    r_missing = client.put(
        f"/api/author/adventure-drafts/{uuid4()}",
        json={"expected_revision": 0, "document": missing_opening},
        headers=admin,
    )
    assert r_missing.status_code == 422

    # Invalid guide_npc_id is rejected by reference check.
    bad_npc = copy.deepcopy(example())
    bad_npc["adventure"]["turns"][0]["nodes"][0]["guide_npc_id"] = "ghost_npc"
    r_npc = client.put(
        f"/api/author/adventure-drafts/{uuid4()}",
        json={"expected_revision": 0, "document": bad_npc},
        headers=admin,
    )
    assert r_npc.status_code == 422
    assert r_npc.json()["detail"]["issues"][0]["path"] == "adventure.turns[0].nodes[0].guide_npc_id"

    # Nullable guide_npc_id (narrator-led intro) is accepted cleanly.
    narrator_doc = copy.deepcopy(example())
    narrator_doc["adventure"]["turns"][0]["nodes"][0]["guide_npc_id"] = None
    draft_id = str(uuid4())
    assert client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        json={"expected_revision": 0, "document": narrator_doc},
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
            "request_key": "no-npc-intro", "collect_duration_sec": 30,
            "voting_duration_sec": 30, "roll_duration_sec": 30, "players": 1,
        },
        headers=admin,
    )
    assert created.status_code == 201

    async def check_opening(db):
        from app.core.scenario_game.session import get_scenario_session, load_scenario_document, opening_narration

        scenario = await get_scenario_session(db, created.json()["campaign_id"])
        assert scenario.state["intro_completed"] is False
        assert scenario.state["party_name"] is None
        text = opening_narration(await load_scenario_document(db, scenario))
        opening = narrator_doc["adventure"]["turns"][0]["nodes"][0]
        assert opening["hook"] in text
        assert opening["description"] in text
        assert opening["team_prompt"] in text

    _run_db(client, check_opening)


def test_create_scenario_game_binds_revision_access_and_idempotency(client, admin, root):
    doc = example()
    project_id, draft_id, draft_rev = _promote_example(client, admin, doc)
    url = f"/api/author/projects/{project_id}/scenario-games"
    payload = {
        "request_key": "launch-1",
        "collect_duration_sec": 45,
        "voting_duration_sec": 30,
        "roll_duration_sec": 25,
        "players": 3,
    }

    # Outsider admin and regular player cannot launch the private project.
    other = second_admin(client, root)
    assert client.post(url, json=payload, headers=other).status_code == 404
    player_res = client.post(
        "/api/admin/users",
        json={"name": "PlayerOne", "password": "secret1", "platform_role": "player"},
        headers=root,
    )
    assert player_res.status_code == 201
    player_headers = login(client, "PlayerOne", "secret1")
    assert client.post(url, json=payload, headers=player_headers).status_code == 404

    created = client.post(url, json=payload, headers=admin)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["project_id"] == project_id
    assert body["draft_id"] == draft_id
    assert body["draft_revision"] == draft_rev
    assert body["status"] == "lobby"
    assert body["settings_locked"] is False
    assert body["schema_version"] == 2
    assert body["collect_duration_sec"] == 45
    assert body["voting_duration_sec"] == 30
    assert body["roll_duration_sec"] == 25
    assert body["turns_played"] == 0
    assert body["url"] == f"/c/{body['campaign_id']}"

    # Retrying with the same request_key returns the exact same session.
    retry = client.post(url, json=payload, headers=admin)
    assert retry.status_code == 201
    assert retry.json() == body

    # Same request_key with different settings is rejected.
    conflict = client.post(url, json={**payload, "collect_duration_sec": 10}, headers=admin)
    assert conflict.status_code == 409

    # Verify DB state uses author IDs and hides author-only facts in public view.
    async def check_db(db):
        row = await db.get(ScenarioSession, body["session_id"])
        assert row is not None
        assert (row.draft_id, row.draft_revision) == (draft_id, draft_rev)
        legacy_payload = ScenarioGameCreateRequest.model_validate(payload).model_dump(
            mode="json", exclude={"request_key"},
        )
        legacy_payload.update(project_id=project_id, draft_id=draft_id, draft_revision=draft_rev, turn_limit=None)
        legacy_digest = hashlib.sha256(
            json.dumps(legacy_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        assert row.input_digest == legacy_digest
        assert row.turns_played == 0
        st = row.state
        assert st["node_id"] == "n0_arrival"
        assert st["location_id"] == "pier"
        assert st["passages"]["bell_stairs"]["open"] is False
        assert st["passages"]["lantern_stairs"]["open"] is False
        assert st["existing_fact_ids"] == ["storm_warning", "oil_substitution"]
        assert st["revealed_clue_ids"] == []
        assert st["npcs"]["harbor_master"]["attitude"] == 0
        assert st["inventories"] == {}

    _run_db(client, check_db)

    pub = client.get(f"/api/campaigns/{body['campaign_id']}/scenario", headers=admin)
    assert pub.status_code == 200, pub.text
    pub_json = pub.json()
    assert pub_json["node_id"] == "n0_arrival"
    assert pub_json["location"]["id"] == "pier"
    assert pub_json["revealed_clues"] == []
    assert pub_json["turns_played"] == 0
    assert "oil_substitution" not in pub.text


def test_game_ignores_old_location_population_settings_and_jobs(client, admin):
    from app.config import REMOVED_LOCATION_FLAGS, _flags
    from app.core.world_tx import world_write
    from app.db.models import Campaign, Entity, WorldGenerationState, now

    project_id, _, _ = _promote_example(client, admin, example())
    launched = client.post(
        f"/api/author/projects/{project_id}/scenario-games",
        headers=admin,
        json={"request_key": "no-world-population"},
    )
    assert launched.status_code == 201, launched.text
    campaign_id = launched.json()["campaign_id"]
    campaign_url = f"/api/campaigns/{campaign_id}"
    old_flags = dict.fromkeys(REMOVED_LOCATION_FLAGS, True)
    assert _flags("audio_enabled,scene_generation,location_layouts_llm") == ("audio_enabled",)

    async def seed(db):
        campaign = await db.get(Campaign, campaign_id)
        campaign.settings = {**campaign.settings, **old_flags}
        await world_write(db, campaign_id)
        target = Entity(campaign_id=campaign_id, kind="location", name="Сохранённое место", state={})
        db.add(target)
        await db.flush()
        job = WorldGenerationState(
            campaign_id=campaign_id,
            target_entity_id=target.id,
            phase="location_initial",
            generator_version="scene-policy-v1",
            requested_at=now(),
        )
        db.add(job)
        await db.commit()
        return target.id, job.id

    target_id, job_id = _run_db(client, seed)
    assert REMOVED_LOCATION_FLAGS.isdisjoint(client.get(campaign_url, headers=admin).json()["settings"])
    patched = client.patch(campaign_url, headers=admin, json=old_flags)
    assert patched.status_code == 200
    assert REMOVED_LOCATION_FLAGS.isdisjoint(patched.json()["settings"])

    status = client.portal.call(
        client.app.state.master.preparer.prepare, client.app.state.sessionmaker, campaign_id, job_id
    )
    assert status == "blocked"

    async def verify(db):
        assert (await db.get(Entity, target_id)).name == "Сохранённое место"
        job = await db.get(WorldGenerationState, job_id)
        assert job.last_error == "retired"
        assert job.result_manifest["blocked"] == "retired"
        assert job.llm_attempt_count == 0

    _run_db(client, verify)


def test_settings_update_allowed_in_lobby_and_locked_after_start(client, admin):
    document = example()
    opening = document["adventure"]["turns"][0]["nodes"][0]
    player_instruction = "Предложите название команды."
    model = ScriptedLLM([{"tool_calls": [("submit_scenario_opening", {"blocks": [
        {"role": "narration", "text": opening["hook"]},
        {"role": "narration", "text": opening["description"]},
        {"role": "narration", "text": opening["team_prompt"]},
        {"role": "master", "text": player_instruction},
    ]})]}])
    client.app.state.master.llm = model
    project_id, _, _ = _promote_example(client, admin, document)
    created = client.post(
        f"/api/author/projects/{project_id}/scenario-games",
        json={
            "request_key": "launch-lock",
            "voting_duration_sec": 60,
            "roll_duration_sec": 60,
            "players": 2,
            "owner_plays": True,
        },
        headers=admin,
    )
    assert created.status_code == 201
    assert created.json()["collect_duration_sec"] == 120
    campaign_id = created.json()["campaign_id"]

    launch_url = f"/api/author/projects/{project_id}/scenario-games"
    old_request = {"request_key": "launch-old-default", "players": 2}
    old = client.post(launch_url, json={**old_request, "collect_duration_sec": 60}, headers=admin)
    assert old.status_code == 201
    assert client.post(launch_url, json=old_request, headers=admin).json() == old.json()

    # Before start: owner can adjust settings.
    patched = client.patch(
        f"/api/campaigns/{campaign_id}",
        json={"collect_duration_sec": 20, "spend_limit_usd": 0},
        headers=admin,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["scenario"]["collect_duration_sec"] == 20
    assert patched.json()["scenario"]["settings_locked"] is False
    assert "spend_limit_usd" not in patched.json()["settings"]

    # An occupied seat without a ready hero cannot start the game or generate the opening.
    blocked = client.post(f"/api/campaigns/{campaign_id}/session/start", headers=admin)
    assert blocked.status_code == 409, blocked.text
    assert "геро" in blocked.json()["detail"]
    assert model.requests == []

    from tests.test_scenario_master import _create_hero

    _create_hero(client, admin, campaign_id, "Arty")
    # Start session: publishes master opening narration and freezes settings.
    started = client.post(f"/api/campaigns/{campaign_id}/session/start", headers=admin)
    assert started.status_code == 200, started.text
    started_json = started.json()
    assert started_json["status"] == "active"
    assert started_json["scenario"]["status"] == "active"
    assert started_json["scenario"]["settings_locked"] is True
    assert started_json["scenario"]["turns_played"] == 0
    assert len(model.requests) == 1

    async def check_opening_msg(db):
        msgs = list(
            (
                await db.scalars(
                    select(Message).where(Message.campaign_id == campaign_id).order_by(Message.seq)
                )
            ).all()
        )
        opening_msg = next(m for m in msgs if m.kind == "narration" and "Стеклянной бухтой" in m.content)
        assert {block["role"] for block in opening_msg.data["journal"]} >= {"narration", "npc", "master"}
        assert opening_msg.data["journal"][0]["text"].startswith(opening["hook"])
        assert opening_msg.data["journal"][-1]["action"] == "name"
        slides = journal_slides(opening_msg.data)
        assert len(slides) > len(opening_msg.data["journal"])
        npc_index = next(index for index, block in enumerate(slides) if block["role"] == "npc")
        return opening_msg.id, npc_index, [slide["text"] for slide in slides[npc_index:]]

    opening_id, npc_index, prefetch_texts = _run_db(client, check_opening_msg)

    async def finish_reading(db):
        presentation_end = await db.scalar(
            select(ScenarioRound.deadline_at)
            .join(ScenarioSession, ScenarioSession.id == ScenarioRound.session_id)
            .where(ScenarioSession.campaign_id == campaign_id, ScenarioRound.round_number == 1)
        )
        from app.db.models import as_utc

        row = await advance_due_round(db, campaign_id, now_fn=lambda: as_utc(presentation_end))
        assert row.phase == "collecting"
        assert row.deadline_at == as_utc(presentation_end) + timedelta(seconds=20)
        await db.commit()

    _run_db(client, finish_reading)

    # The collection timer and TTS remain editable after start, while voting/roll timers stay locked.
    assert patched.status_code == 200

    async def deadline(db):
        return await db.scalar(
            select(ScenarioRound.deadline_at)
            .join(ScenarioSession, ScenarioSession.id == ScenarioRound.session_id)
            .where(ScenarioSession.campaign_id == campaign_id, ScenarioRound.round_number == 1)
        )

    original_deadline = _run_db(client, deadline)
    for path, duration, extra in (("", 45, 25), ("/scenario-settings", 60, 40)):
        timer_patch = client.patch(f"/api/campaigns/{campaign_id}{path}",
                                   json={"collect_duration_sec": duration}, headers=admin)
        assert timer_patch.status_code == 200, timer_patch.text
        assert timer_patch.json().get("scenario", timer_patch.json())["collect_duration_sec"] == duration
        assert _run_db(client, deadline) == original_deadline + timedelta(seconds=extra)

    tts_patch = client.patch(
        f"/api/campaigns/{campaign_id}",
        json={"tts_enabled": True, "tts_provider": "gemini", "tts_voice": "Kore"},
        headers=admin,
    )
    assert tts_patch.status_code == 200, tts_patch.text
    assert tts_patch.json()["settings"]["tts_enabled"] is True
    assert tts_patch.json()["settings"]["tts_voice"] == "Kore"

    class FakeTTS:
        enabled = True
        calls = []
        texts = []

        def get_engine(self, provider):
            return self

        async def voice_for_narration(self, media_dir, campaign_id, text, *, provider, voice_name):
            self.calls.append((provider, voice_name))
            self.texts.append(text)
            return {"id": f"clip{len(self.calls)}"}

    master = client.app.state.master
    master.tts = FakeTTS()
    voice_url = f"/api/campaigns/{campaign_id}/messages/{opening_id}/voice"
    slide_url = f"{voice_url}?slide={npc_index}"
    slide_voice = client.post(slide_url, headers=admin)
    assert slide_voice.status_code == 202
    assert client.post(slide_url, headers=admin).status_code in (200, 202)

    async def wait_for_voice():
        await asyncio.gather(*master._background)

    client.portal.call(wait_for_voice)
    async def check_slide_audio(db):
        message = await db.get(Message, opening_id)
        recordings = message_payload(message)["data"]["journal_audio"]
        assert len(recordings) == len(prefetch_texts)
        assert all(recordings[str(npc_index + offset)]["voice"]["id"] for offset in range(len(prefetch_texts)))

    _run_db(client, check_slide_audio)
    assert master.tts.texts == prefetch_texts
    assert client.post(slide_url, headers=admin).status_code == 200
    assert client.post(f"{voice_url}?slide=-1", headers=admin).status_code == 404
    voiced = client.post(voice_url, headers=admin)
    assert voiced.status_code == 202, voiced.text
    client.portal.call(wait_for_voice)
    assert master.tts.calls and set(master.tts.calls) == {("gemini", "Kore")}
    assert client.post(voice_url, headers=admin).status_code == 200
    player = client.post("/api/auth/signup", json={"name": "ИгрокГолос", "password": "pass123"}).json()
    player_headers = {"Authorization": f"Bearer {player['token']}"}
    invite = client.post(f"/api/campaigns/{campaign_id}/invites", json={}, headers=admin)
    assert invite.status_code == 201, invite.text
    join = client.post(f"/api/invites/{invite.json()['token']}/accept", headers=player_headers)
    assert join.status_code == 200, join.text
    assert client.post(f"{voice_url}?force=true", headers=player_headers).status_code == 403
    calls_before_revoice = len(master.tts.calls)
    revoiced = client.post(f"{voice_url}?force=true", headers=admin)
    assert revoiced.status_code == 202, revoiced.text
    client.portal.call(wait_for_voice)
    assert len(master.tts.calls) > calls_before_revoice
    async def check_revoiced(db):
        message = await db.get(Message, opening_id)
        payload = message_payload(message)["data"]
        assert payload["voice_parts"] >= 1
        assert len(payload["voices"]) == payload["voice_parts"]
        assert all(v["id"] != "clip1" for v in payload["voices"])

    _run_db(client, check_revoiced)
    from app.core.campaigns import master_seat
    from app.db.models import Campaign

    async def create_hero_turn_msg(db):
        campaign = await db.get(Campaign, campaign_id)
        hero_msg = Message(
            campaign_id=campaign_id,
            seq=999,
            seat_id=master_seat(campaign).id,
            kind="narration",
            content="Эрик: Секретная заявка игрока Эрика.\n\nПорыв ветра гасит факел.",
            data={
                "journal": [
                    {"role": "hero", "speaker": "Эрик", "text": "Секретная заявка игрока Эрика."},
                    {"role": "narration", "text": "Порыв ветра гасит факел."},
                ]
            },
        )
        db.add(hero_msg)
        await db.commit()
        return hero_msg.id

    hero_turn_msg_id = _run_db(client, create_hero_turn_msg)
    master.tts.texts.clear()
    hero_voiced = client.post(f"/api/campaigns/{campaign_id}/messages/{hero_turn_msg_id}/voice", headers=admin)
    assert hero_voiced.status_code == 202, hero_voiced.text
    client.portal.call(wait_for_voice)
    voiced_combined = "\n".join(master.tts.texts)
    assert "Порыв ветра гасит факел." in voiced_combined
    assert "Секретная заявка игрока Эрика" not in voiced_combined
    assert client.patch(f"/api/campaigns/{campaign_id}", json={"tts_enabled": False}, headers=admin).status_code == 200
    assert client.post(voice_url, headers=admin).status_code == 409

    blocked_scenario_patch = client.patch(
        f"/api/campaigns/{campaign_id}/scenario-settings",
        json={"voting_duration_sec": 90},
        headers=admin,
    )
    assert blocked_scenario_patch.status_code == 409


def test_unknown_trait_and_self_requiring_clue_rejected_before_start(client, admin):
    # 1. Unknown trait rejected at draft import and before launch.
    bad_trait_doc = copy.deepcopy(example())
    bad_trait_doc["adventure"]["turns"][1]["nodes"][0]["approaches"][0]["check"]["trait"] = "unknown_trait"
    r1 = client.put(
        f"/api/author/adventure-drafts/{uuid4()}",
        json={"expected_revision": 0, "document": bad_trait_doc},
        headers=admin,
    )
    assert r1.status_code == 422, r1.text
    assert r1.json()["detail"]["issues"][0]["path"].startswith("adventure.turns[1].nodes[0]")

    # 2. Out-of-range difficulty rejected.
    bad_dc_doc = copy.deepcopy(example())
    bad_dc_doc["adventure"]["turns"][1]["nodes"][0]["approaches"][0]["check"]["difficulty"] = 45
    r2 = client.put(
        f"/api/author/adventure-drafts/{uuid4()}",
        json={"expected_revision": 0, "document": bad_dc_doc},
        headers=admin,
    )
    assert r2.status_code == 422, r2.text
    assert r2.json()["detail"]["issues"][0]["path"].startswith("adventure.turns[1].nodes[0]")

    # 3. Clue requiring itself in its only source rejected.
    cycle_doc = copy.deepcopy(example())
    cycle_doc["adventure"]["turns"][1]["nodes"][0]["approaches"][1]["requires"] = {
        "mode": "all",
        "predicates": [{"kind": "clue_revealed", "target_id": "oil_ledger_clue"}],
    }
    r3 = client.put(
        f"/api/author/adventure-drafts/{uuid4()}",
        json={"expected_revision": 0, "document": cycle_doc},
        headers=admin,
    )
    assert r3.status_code == 422, r3.text
    assert r3.json()["detail"]["issues"][0]["path"] == "adventure.clues[0].sources"

    # 4. Even if an unvalidated revision existed in DB, scenario-games rejects it before start.
    project_id, draft_id, draft_rev = _promote_example(client, admin)

    async def corrupt_revision(db):
        rev = await db.get(ImportedAdventureDraftRevision, (draft_id, draft_rev))
        rev.document = bad_trait_doc
        await db.commit()

    _run_db(client, corrupt_revision)
    blocked = client.post(
        f"/api/author/projects/{project_id}/scenario-games",
        json={
            "request_key": "launch-corrupt",
            "collect_duration_sec": 30,
            "voting_duration_sec": 30,
            "roll_duration_sec": 30,
        },
        headers=admin,
    )
    assert blocked.status_code == 422, blocked.text


def test_imported_project_appears_in_worlds_catalog_and_launches(client, admin, root):
    project_id, draft_id, draft_rev = _promote_example(client, admin)
    other = second_admin(client, root)
    player_res = client.post(
        "/api/admin/users",
        json={"name": "CatalogPlayer", "password": "secret1", "platform_role": "player"},
        headers=root,
    )
    assert player_res.status_code == 201
    player_headers = login(client, "CatalogPlayer", "secret1")

    # Both other admins and players see the imported world in Worlds catalog ("Миры") without author spoilers.
    cat_other = client.get("/api/adventures/catalog", headers=other)
    assert cat_other.status_code == 200
    assert len(cat_other.json()) == 1
    entry = cat_other.json()[0]
    assert entry["project_id"] == project_id
    assert entry["version"] == draft_rev
    assert entry["imported_adventure"] is True
    assert entry["public_summary"]["title"] == "Колокол Стеклянной бухты"
    assert "oil_substitution" not in cat_other.text

    cat_player = client.get("/api/adventures/catalog", headers=player_headers)
    assert cat_player.status_code == 200
    assert len(cat_player.json()) == 1

    # Players cannot launch; other admins can launch from Worlds catalog with just request_key.
    launch_url = f"/api/adventures/catalog/{project_id}/games"
    assert client.post(launch_url, json={"request_key": "cat-1"}, headers=player_headers).status_code == 403

    launched = client.post(launch_url, json={"request_key": "cat-other-1"}, headers=other)
    assert launched.status_code == 201, launched.text
    body = launched.json()
    assert body["project_id"] == project_id
    assert body["draft_id"] == draft_id
    assert body["draft_revision"] == draft_rev
    assert body["url"] == f"/c/{body['campaign_id']}"

    # Idempotent retry for the launching admin; reusing another admin's request_key is rejected.
    assert client.post(launch_url, json={"request_key": "cat-other-1"}, headers=other).json() == body
    assert client.post(launch_url, json={"request_key": "cat-other-1"}, headers=admin).status_code == 409

    # Owner can view/start their launched campaign, and hiding from catalog removes visibility and launchability.
    assert client.get(f"/api/campaigns/{body['campaign_id']}", headers=other).status_code == 200
    assert client.put(
        f"/api/author/projects/{project_id}/catalog",
        json={"listed": False},
        headers=admin,
    ).status_code == 200
    assert client.get("/api/adventures/catalog", headers=other).json() == []
    assert client.post(launch_url, json={"request_key": "cat-other-2"}, headers=other).status_code == 404



def test_v2_launches_without_turn_limit(client, admin):
    v2_doc = example()
    draft_id = str(uuid4())
    assert client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        json={"expected_revision": 0, "document": v2_doc},
        headers=admin,
    ).status_code == 200
    proj = client.post(
        f"/api/author/adventure-drafts/{draft_id}/project",
        json={"expected_revision": 1},
        headers=admin,
    )
    assert proj.status_code == 200
    project_id = proj.json()["project_id"]

    launched = client.post(
        f"/api/author/projects/{project_id}/scenario-games",
        json={"request_key": f"v2-{uuid4()}", "players": 2, "owner_plays": True},
        headers=admin,
    )
    assert launched.status_code == 201, launched.text
    receipt = launched.json()
    assert "turn_limit" not in receipt
    assert receipt["schema_version"] == 2

    cid = receipt["campaign_id"]
    view = client.get(f"/api/campaigns/{cid}/scenario", headers=admin)
    assert view.status_code == 200
    body = view.json()
    assert "turn_limit" not in body
    assert body["schema_version"] == 2
    assert body["turn_number"] == 0
    assert body["node_id"] == "n0_arrival"
    assert "n3_ending_beacon" not in view.text
    assert "oil_substitution" not in view.text
