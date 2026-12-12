"""Unit coverage of the retained intent parser and scene projection."""

import asyncio
from types import SimpleNamespace

import pytest

from app.agents import intent as intents
from app.agents.llm import LLMReply
from app.agents.master.parsing import ParsingMixin
from app.core.world import World
from app.db.models import Campaign, Character, Entity, Scene


@pytest.mark.parametrize("provider", ["gemini", "claude", "local"])
def test_parser_requires_structured_output_for_every_provider(provider):
    captured = {}

    async def complete(*args, **kwargs):
        captured.update(kwargs)
        return LLMReply(text="", model="test")

    service = ParsingMixin()
    service.llm = SimpleNamespace(complete=complete)
    asyncio.run(service._parse_call("test", "scene", "Осматриваюсь", {}, provider=provider))
    assert captured["tool_choice"] == {"type": "function", "function": {"name": "submit_intent"}}
    assert captured["max_tokens"] >= 1024


def test_parser_target_projection_matches_local_visible_objects():
    hero = Character(id="hero", name="Герой", status="active", location_id="local")
    objects = (
        Entity(id="local", kind="location", name="Пещера", state={}),
        Entity(id="visible", kind="object", name="Старое пепелище", location_id="local", state={}),
        Entity(id="hidden", kind="object", name="Тайник", location_id="local", state={"hidden": True}),
        Entity(id="remote", kind="object", name="Чужой костёр", location_id="remote-room", state={}),
    )
    world = World(Campaign(id="c"), None, Scene(location_id="local", mode="exploration"),
                  {hero.id: hero}, {entry.id: entry for entry in objects}, {}, [])
    _, values = intents.context_for(world, hero)
    assert {"visible", "local"} <= set(values["target_id"])
    assert not {"hidden", "remote"} & set(values["target_id"])


def test_valid_question_classification_is_preserved():
    hero = Character(id="hero", name="Герой")
    raw = {"kind": "question_to_master", "question": "Что я вижу?", "actions": []}
    assert intents.check(raw, None, hero).intent["kind"] == "question_to_master"
