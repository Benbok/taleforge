"""Синтетическая фикстура «Условия Корвуса» для анализа связей графа v2."""

from __future__ import annotations

import copy
import json

from tests.test_adventure_drafts import technical_v2_graph

SELECTED_SCENE_ID = "scene_corvus_contract"
MIRROR_SCENE_ID = "scene_corvus_mirror"
CLUE_ID = "clue_corvus_agenda"
OLD_ACCEPT_ID = "app_t00_accept_clean"
OLD_PROBE_ID = "app_t00_probe_corvus"
NEW_HELP_ID = "app_t00_help_corvus"
NEW_REFUSE_ID = "app_t00_refuse_help"


def corvus_document() -> dict:
    doc = technical_v2_graph()
    adventure = doc["adventure"]

    fact = adventure["facts"][0]
    fact["id"] = "fact_corvus_agenda"
    fact["title"] = "Просьба Корвуса"
    fact["description"] = "Корвус просит помочь по совести, а не подписать договор."

    clue = adventure["clues"][0]
    clue["id"] = CLUE_ID
    clue["title"] = "Условия Корвуса"
    clue["description"] = "Что на самом деле скрывает договор."
    clue["fact_id"] = "fact_corvus_agenda"
    clue["sources"] = [{"node_id": SELECTED_SCENE_ID, "approach_id": OLD_PROBE_ID}]
    adventure["initial_state"]["existing_fact_ids"] = ["fact_corvus_agenda"]

    adventure["tasks"][0]["routes"][0]["steps"] = [
        {"node_id": SELECTED_SCENE_ID, "approach_id": OLD_ACCEPT_ID}
    ]

    scene = adventure["turns"][1]["nodes"][0]
    scene["id"] = SELECTED_SCENE_ID
    scene["title"] = "Условия Корвуса"
    scene["description"] = "Корвус предлагает обсудить условия."
    scene["objective"] = "Понять условия Корвуса"
    scene["clue_ids"] = [CLUE_ID]
    scene["npc_lines"] = [{"npc_id": "npc_1", "text": "Выслушайте условия Корвуса."}]
    scene["approaches"] = [
        {
            "id": OLD_ACCEPT_ID,
            "title": "Подписать договор",
            "description": "Принять условия Корвуса.",
            "location_ids": ["loc_a"],
            "requires": {"mode": "all", "predicates": []},
            "check": {"trait": "int", "difficulty": 11},
            "on_success": [{"kind": "give_item", "target_id": "item_1"}],
            "on_failure": [
                {"kind": "change_npc_attitude", "target_id": "npc_1", "delta": -1}
            ],
        },
        {
            "id": OLD_PROBE_ID,
            "title": "Выяснить скрытые условия",
            "description": "Задать Корвусу точный вопрос об условиях.",
            "location_ids": ["loc_a"],
            "requires": {"mode": "all", "predicates": []},
            "check": {"trait": "wis", "difficulty": 12},
            "on_success": [{"kind": "reveal_clue", "target_id": CLUE_ID}],
            "on_failure": [
                {"kind": "change_npc_attitude", "target_id": "npc_1", "delta": -1}
            ],
        },
    ]
    scene["fallback"] = {
        "description": "Импровизировать в разговоре с Корвусом.",
        "check": {"trait": "dex", "difficulty": 13},
        "on_success": [{"kind": "give_item", "target_id": "item_1"}],
        "on_failure": [],
    }
    scene["unmatched"] = {"description": "Не подходит к разговору.", "on_failure": []}

    mirror = adventure["turns"][2]["nodes"][1]
    mirror["id"] = MIRROR_SCENE_ID
    mirror["title"] = "Условия Корвуса"
    mirror["description"] = "Независимая сцена с тем же названием."
    mirror["objective"] = "Проверить независимость одноимённой сцены"
    mirror["npc_lines"] = []
    mirror["approaches"] = [
        {
            "id": "ap_retry",
            "title": "Повторить разговор",
            "description": "Снова обратиться к Корвусу после провала.",
            "location_ids": ["loc_a"],
            "requires": {"mode": "all", "predicates": []},
            "check": {"trait": "int", "difficulty": 14},
            "retry_of": {"node_id": SELECTED_SCENE_ID, "approach_id": OLD_ACCEPT_ID},
            "on_success": [{"kind": "give_item", "target_id": "item_1"}],
            "on_failure": [],
        }
    ]
    mirror["unmatched"] = {"description": "Провал разговора.", "on_failure": []}

    adventure["transitions"] = [
        {"id": "t0", "from_node_id": "n0", "to_node_id": SELECTED_SCENE_ID,
         "trigger": {"kind": "ready"}},
        {"id": "t1_accept_ok", "from_node_id": SELECTED_SCENE_ID, "to_node_id": "n2_end",
         "trigger": {"kind": "approach", "approach_id": OLD_ACCEPT_ID, "outcome": "success"}},
        {"id": "t1_accept_fail", "from_node_id": SELECTED_SCENE_ID, "to_node_id": MIRROR_SCENE_ID,
         "trigger": {"kind": "approach", "approach_id": OLD_ACCEPT_ID, "outcome": "failure"}},
        {"id": "t1_probe_ok", "from_node_id": SELECTED_SCENE_ID, "to_node_id": "n2_end",
         "trigger": {"kind": "approach", "approach_id": OLD_PROBE_ID, "outcome": "success"}},
        {"id": "t1_probe_fail", "from_node_id": SELECTED_SCENE_ID, "to_node_id": MIRROR_SCENE_ID,
         "trigger": {"kind": "approach", "approach_id": OLD_PROBE_ID, "outcome": "failure"}},
        {"id": "t1_fb_ok", "from_node_id": SELECTED_SCENE_ID, "to_node_id": "n2_end",
         "trigger": {"kind": "approach", "approach_id": "$improvised", "outcome": "success"}},
        {"id": "t1_fb_fail", "from_node_id": SELECTED_SCENE_ID, "to_node_id": MIRROR_SCENE_ID,
         "trigger": {"kind": "approach", "approach_id": "$improvised", "outcome": "failure"}},
        {"id": "t1_unm", "from_node_id": SELECTED_SCENE_ID, "to_node_id": MIRROR_SCENE_ID,
         "trigger": {"kind": "approach", "approach_id": "$unmatched", "outcome": "failure"}},
        {"id": "t2_ok", "from_node_id": MIRROR_SCENE_ID, "to_node_id": "n3_end",
         "trigger": {"kind": "approach", "approach_id": "ap_retry", "outcome": "success"}},
        {"id": "t2_fail", "from_node_id": MIRROR_SCENE_ID, "to_node_id": "n3_end",
         "trigger": {"kind": "approach", "approach_id": "ap_retry", "outcome": "failure"}},
        {"id": "t2_unm", "from_node_id": MIRROR_SCENE_ID, "to_node_id": "n3_end",
         "trigger": {"kind": "approach", "approach_id": "$unmatched", "outcome": "failure"}},
    ]
    return doc


def selected_node(document: dict | None = None) -> dict:
    doc = document if document is not None else corvus_document()
    for turn in doc["adventure"]["turns"]:
        for node in turn["nodes"]:
            if node.get("id") == SELECTED_SCENE_ID:
                return node
    raise AssertionError("selected Corvus scene is missing")


def corvus_author_node(document: dict | None = None) -> dict:
    node = copy.deepcopy(selected_node(document))
    node["approaches"] = [
        {
            "id": NEW_HELP_ID,
            "title": "Помочь Корвусу по совести",
            "description": "Согласиться помочь без подписания договора.",
            "location_ids": ["loc_a"],
            "requires": {"mode": "all", "predicates": []},
            "check": {"trait": "wis", "difficulty": 12},
            "on_success": [],
            "on_failure": [],
        },
        {
            "id": NEW_REFUSE_ID,
            "title": "Отказаться помогать",
            "description": "Твёрдо отказаться от предложения.",
            "location_ids": ["loc_a"],
            "requires": {"mode": "all", "predicates": []},
            "check": None,
            "on_success": [],
            "on_failure": [],
        },
    ]
    node.pop("fallback", None)
    return node


def corvus_author_text(document: dict | None = None, *, indent: int | None = 2) -> str:
    return json.dumps(corvus_author_node(document), ensure_ascii=False, indent=indent)
