# ruff: noqa: F811
"""Разворот места каркаса в комплекс (спецификация 2026-10-12, §3.1, §3.2, §8, §9)."""

from app.core.campaigns import create_world
from app.db.models import CampaignSecret, Character, ContentPack, Entity, User, WorldGenerationState
from app.rules.universal.engine import UniversalEngine
from app.tools.registry import execute
from tests.game import BASE_VERSION, import_base, run
from tests.layout_plan_pilot import temple_plan
from tests.test_map import _ok, _play
from tests.test_master import rows
from tests.test_universal_resolution import sheet
from tests.test_world_generation import _fast_retry, _prepare, _row  # noqa: F401 — фикстура

WGS = WorldGenerationState


def _campaign(settings, plan=None, *, workspace=True):
    import_base(settings)

    async def go(s):
        owner = User(name="Layout owner", password_hash="unused", platform_role="admin")
        s.add(owner)
        await s.flush()
        pack = await s.get(ContentPack, ("dnd5e-srd", BASE_VERSION))
        campaign = await create_world(
            s, owner, name="Layout test", ruleset_version=UniversalEngine.version, pack=pack, difficulty="normal",
            players=1, master={"type": "owner"},
        )
        campaign.purpose = "author_workspace" if workspace else "game"
        secret = await s.get(CampaignSecret, campaign.id)
        secret.plot = plan or temple_plan()
        s.add(Character(
            campaign_id=campaign.id, owner_user_id=owner.id, name="Герой", status="active",
            sheet=sheet().model_dump(mode="json"),
        ))
        await s.commit()
        return campaign.id

    return run(settings, go)


def _develop(settings, cid, sketch_id="loc_port", here=False):
    return _play(settings, cid, lambda ctx: _ok(ctx, "develop", {"sketch_id": sketch_id, "details": "-", "here": here}))


def test_develop_reserves_layout_with_mandate(settings):
    cid = _campaign(settings)
    out = _develop(settings, cid)
    ref = out["layout"]["operation_ref"]
    row = _row(settings, ref)
    assert row.phase == "location_layout" and row.requested_at is not None and row.target_entity_id == out["entity_id"]
    mandate = row.reservation["mandate"]
    assert mandate["place"] == "Старый храм" and [p["ref"] for p in mandate["spatial"]["parts"]][0] == "road"
    assert [h["name"] for h in mandate["anchors"]] == ["Журнал смотрителя"]
    assert [h["key"] for h in mandate["residents"]] == ["npc:npc_warden"]
    assert "Смотритель порта в культе" not in str(mandate)  # секрет места в мандат не попадает
    assert _prepare(settings, cid, ref) == "ready"
    assert len(rows(settings, Entity, Entity.location_id == out["entity_id"])) == 6


def test_no_generated_layout_in_game(settings):
    cid = _campaign(settings, workspace=False)
    assert "layout" not in _develop(settings, cid)
    assert not rows(settings, WGS, WGS.phase == "location_layout")


def test_place_without_spatial_gets_template_plan(settings):
    plan = temple_plan()
    for loc in plan["locations"]:
        loc.pop("spatial", None)
    cid = _campaign(settings, plan=plan)
    out = _develop(settings, cid, sketch_id="loc_tavern")
    row = _row(settings, out["layout"]["operation_ref"])
    sp = row.reservation["mandate"]["spatial"]
    assert sp["environment"] == "indoor"
    assert [p["name"] for p in sp["parts"]] == ["Общий зал", "Гостевые комнаты", "Погреб"]
    assert sp["approaches"][0]["kind"] == "door"
    assert _prepare(settings, cid, row.id) == "ready"
    assert len(rows(settings, Entity, Entity.location_id == out["entity_id"])) == 3


def test_wild_place_without_spatial_is_outdoor(settings):
    plan = temple_plan()
    for loc in plan["locations"]:
        loc.pop("spatial", None)
    cid = _campaign(settings, plan=plan)
    out = _develop(settings, cid, sketch_id="loc_port")  # Старый храм на шаблоне руин: wild
    row = _row(settings, out["layout"]["operation_ref"])
    sp = row.reservation["mandate"]["spatial"]
    assert sp["environment"] == "mixed" and sp["parts"][0]["outdoor"] and sp["approaches"][0]["kind"] == "path"
    assert _prepare(settings, cid, row.id) == "ready"


def test_create_location_refuses_plot_sketch_and_points_to_develop(settings):
    cid = _campaign(settings)

    async def go(ctx):
        r = await execute(ctx, "create_location", {"name": "«Старый  ХРАМ»", "make_current": True})
        return r, [e.name for e in ctx.world.entities.values() if e.kind == "location"]

    r, places = _play(settings, cid, go)
    assert not r["ok"] and "develop" in r["error"] and "loc_port" in r["error"]
    assert "Старый храм" not in " ".join(places)  # двойник наброска не появился
    out = _develop(settings, cid)  # развёрнутый набросок больше не мешает create_location
    assert out["name"] == "Старый храм"


def test_entering_developed_place_closes_hero_move(settings):
    cid = _campaign(settings)

    async def go(ctx):
        await _ok(ctx, "develop", {"sketch_id": "loc_port", "details": "-", "here": True})
        heroes = {c.id for c in ctx.world.characters.values()}
        return heroes, set(ctx.closed)

    heroes, closed = _play(settings, cid, go)
    assert heroes and heroes <= closed  # вход со сценой — обработанный переход, не автоотмена
