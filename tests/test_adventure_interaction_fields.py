import json

from app.core.authoring.adventure_document import validate_adventure
from tests.test_adventure_drafts import example_v2


def _scene(doc: dict, node_id: str) -> dict:
    for turn in doc["adventure"]["turns"]:
        for node in turn["nodes"]:
            if node["id"] == node_id:
                return node
    raise AssertionError(f"node {node_id} not found")


def test_shipped_example_uses_interaction_context_and_activation():
    doc = example_v2()
    scenes = [node for turn in doc["adventure"]["turns"] for node in turn["nodes"] if node["kind"] == "scene"]

    assert scenes
    assert all(scene.get("interaction_context", "").strip() for scene in scenes)
    assert any(ap.get("activation", "").strip() for scene in scenes for ap in scene["approaches"])


def test_optional_interaction_fields_validate_and_roundtrip():
    doc = example_v2()
    scene = _scene(doc, "n1_tower_foot")
    scene["interaction_context"] = "По запросу можно показать запертую решётку и накладные у стены."
    scene["approaches"][0]["activation"] = "Считается попытка уговорить смотрителя. Не считается осмотр ящика."

    assert validate_adventure(doc) == []

    restored = json.loads(json.dumps(doc, ensure_ascii=False))
    assert restored == doc
    assert restored["adventure"]["turns"][1]["nodes"][0]["interaction_context"].startswith("По запросу")
    assert restored["adventure"]["turns"][1]["nodes"][0]["approaches"][0]["activation"].startswith("Считается")
    assert validate_adventure(restored) == []


def test_blank_interaction_fields_are_rejected():
    doc = example_v2()
    scene = _scene(doc, "n1_tower_foot")
    scene["interaction_context"] = "   "
    scene["approaches"][0]["activation"] = "  "

    issues = validate_adventure(doc)

    assert any(issue["path"].endswith(".interaction_context") for issue in issues)
    assert any(issue["path"].endswith(".activation") for issue in issues)


def test_empty_interaction_fields_are_rejected_by_schema():
    doc = example_v2()
    scene = _scene(doc, "n1_tower_foot")
    scene["interaction_context"] = ""
    scene["approaches"][0]["activation"] = ""

    issues = validate_adventure(doc)

    assert any(issue["path"].endswith(".interaction_context") for issue in issues)
    assert any(issue["path"].endswith(".activation") for issue in issues)
