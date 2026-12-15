"""Tests for master agent narrative adaptation, scene slots, and safe narration (Task 10)."""

from __future__ import annotations

from app.tools.narrative.sources import bind_scene_sources
from app.tools.registry import execute
from tests.game import import_base, party
from tests.test_tools import play


def test_bind_scene_sources_stable_slots(settings, client, admin):
    import_base(settings)
    c, _heads, hero = party(client, admin)
    cid = c["id"]

    async def scenario(ctx):
        slots1 = await bind_scene_sources(ctx)
        assert len(slots1) == 3
        assert [s.stable_part for s in slots1] == [0, 1, 2]

        # Calling again returns identical slots
        slots2 = await bind_scene_sources(ctx)
        assert slots1 == slots2

    play(settings, cid, [], scenario)


def test_fake_slot_ref_rejected(settings, client, admin):
    import_base(settings)
    c, _heads, hero = party(client, admin)
    cid = c["id"]

    async def scenario(ctx):
        res = await execute(
            ctx,
            "adapt_story",
            {
                "slot_ref": 3,
                "grounds": [],
                "summary": "Fake slot",
                "operations": [],
            },
        )
        assert res["ok"] is False
        assert res["failure"]["code"] in ("invalid_arguments", "invalid_slot")

    play(settings, cid, [], scenario)
