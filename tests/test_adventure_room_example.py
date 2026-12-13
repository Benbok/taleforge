"""Комната с четырьмя авторскими выходами: ключ из стола, смотритель, тайный лаз и сила.

Пример фиксирует контуры сцены, а свободные формулировки игроков мастер сопоставляет
с одним из способов: именованные подходы дают разные последствия, fallback покрывает
правдоподобную импровизацию, unmatched ведёт к мягкому осложнению.
"""

import copy
import json
from pathlib import Path

import pytest

from app.core.authoring.adventure_document import validate_adventure
from app.core.scenario_game.quest import quest_progress_view
from app.core.scenario_game.resolution import (
    ResolutionError,
    apply_intro_transition_v2,
    apply_resolution_v2,
    party_owned_items,
)
from app.core.scenario_game.session import build_initial_state


def room_v2_example():
    path = Path(__file__).resolve().parent / "fixtures/room-v2.example.json"
    return json.loads(path.read_text(encoding="utf-8"))


def room_node(document):
    return next(
        node
        for turn in document["adventure"]["turns"]
        for node in turn["nodes"]
        if node["id"] == "n1_sealed_room"
    )


def room_state(document=None):
    document = document or room_v2_example()
    state, meta = apply_intro_transition_v2(
        document, build_initial_state(document), team_name="Искатели", round_number=1
    )
    assert meta["transitioned_to"] == "n1_sealed_room"
    assert state["location_id"] == "room"
    return document, state


def test_room_v2_example_is_valid():
    assert validate_adventure(room_v2_example()) == []


def test_room_v2_example_has_four_authored_routes():
    document, _ = room_state()
    node = room_node(document)
    assert [approach["id"] for approach in node["approaches"]] == [
        "search_desk",
        "ask_keeper",
        "inspect_walls",
        "break_door",
    ]


def test_room_v2_example_resolves_routes_and_failures():
    document, base = room_state()

    quiet, quiet_meta = apply_resolution_v2(document, base, approach_id="search_desk", success=True)
    assert quiet_meta["transitioned_to"] == "n2_ending_quiet"
    assert quiet_meta["ending_id"] == "n2_ending_quiet"
    assert quiet["passages"]["door"]["open"] is True
    assert "door_key" in party_owned_items(quiet)

    secret, secret_meta = apply_resolution_v2(document, base, approach_id="inspect_walls", success=True)
    assert secret_meta["transitioned_to"] == "n2_ending_secret"
    assert secret["passages"]["secret_passage"]["open"] is True
    assert "secret_way_clue" in secret["revealed_clue_ids"]
    progress = quest_progress_view(document, secret)
    assert progress is not None and progress.tasks[0].completed is True

    force, force_meta = apply_resolution_v2(document, base, approach_id="break_door", success=True)
    assert force_meta["transitioned_to"] == "n2_ending_force"
    assert force["passages"]["door"]["open"] is True

    failed, failed_meta = apply_resolution_v2(document, base, approach_id="ask_keeper", success=False)
    assert failed_meta["transitioned_to"] == "n2_ending_caught"
    assert failed_meta["ending_id"] == "n2_ending_caught"
    assert failed["npcs"]["keeper"]["attitude"] == -1
    assert failed["passages"]["door"]["open"] is False

    improvised, improvised_meta = apply_resolution_v2(document, base, approach_id="$improvised", success=True)
    assert improvised_meta["transitioned_to"] == "n2_ending_quiet"
    assert improvised["passages"]["door"]["open"] is True

    unmatched, unmatched_meta = apply_resolution_v2(document, base, approach_id="$unmatched", success=False)
    assert unmatched_meta["transitioned_to"] == "n2_ending_caught"
    assert unmatched["npcs"]["keeper"]["attitude"] == -1


@pytest.mark.parametrize(
    ("approach_id", "success", "expected"),
    [
        ("search_desk", True, "n2_ending_quiet"),
        ("search_desk", False, "n2_ending_caught"),
        ("ask_keeper", True, "n2_ending_quiet"),
        ("ask_keeper", False, "n2_ending_caught"),
        ("inspect_walls", True, "n2_ending_secret"),
        ("inspect_walls", False, "n2_ending_caught"),
        ("break_door", True, "n2_ending_force"),
        ("break_door", False, "n2_ending_caught"),
        ("$improvised", True, "n2_ending_quiet"),
        ("$improvised", False, "n2_ending_caught"),
        ("$unmatched", False, "n2_ending_caught"),
    ],
)
def test_room_v2_example_transition_table(approach_id, success, expected):
    document, base = room_state()
    _, meta = apply_resolution_v2(document, base, approach_id=approach_id, success=success)
    assert meta["transitioned_to"] == expected


def without_break_door(document):
    trimmed = copy.deepcopy(document)
    node = room_node(trimmed)
    node["approaches"] = [approach for approach in node["approaches"] if approach["id"] != "break_door"]
    trimmed["adventure"]["transitions"] = [
        transition
        for transition in trimmed["adventure"]["transitions"]
        if transition["trigger"].get("approach_id") != "break_door"
    ]
    task = trimmed["adventure"]["tasks"][0]
    task["routes"] = [route for route in task["routes"] if route["id"] != "route_force"]
    ending_turn = next(turn for turn in trimmed["adventure"]["turns"] if turn["number"] == 2)
    ending_turn["nodes"] = [node for node in ending_turn["nodes"] if node["id"] != "n2_ending_force"]
    trimmed["adventure"]["branches"] = [
        branch for branch in trimmed["adventure"]["branches"] if branch["id"] != "force_way"
    ]
    return trimmed


def test_unscripted_action_is_covered_by_fallback_or_unmatched():
    document = without_break_door(room_v2_example())
    assert validate_adventure(document) == []

    _, base = room_state(document)
    improvised, improvised_meta = apply_resolution_v2(
        document, base, approach_id="$improvised", success=True
    )
    assert improvised_meta["transitioned_to"] == "n2_ending_quiet"
    assert improvised["passages"]["door"]["open"] is True

    unmatched, unmatched_meta = apply_resolution_v2(
        document, base, approach_id="$unmatched", success=False
    )
    assert unmatched_meta["transitioned_to"] == "n2_ending_caught"
    assert unmatched["passages"]["door"]["open"] is False

    strict = copy.deepcopy(document)
    room_node(strict).pop("fallback")
    strict["adventure"]["transitions"] = [
        transition
        for transition in strict["adventure"]["transitions"]
        if transition["trigger"].get("approach_id") != "$improvised"
    ]
    assert validate_adventure(strict) == []

    _, strict_state = room_state(strict)
    with pytest.raises(ResolutionError):
        apply_resolution_v2(strict, strict_state, approach_id="$improvised", success=True)
    _, strict_meta = apply_resolution_v2(strict, strict_state, approach_id="$unmatched", success=False)
    assert strict_meta["transitioned_to"] == "n2_ending_caught"
