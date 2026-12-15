import asyncio
import copy
import json
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.agents.llm import ScriptedLLM
from app.core.authoring.adventure_document import validate_adventure
from app.core.authoring.graph_edit.analyze import analyze_graph_edit
from app.core.authoring.graph_edit.changes import (
    ABSENT,
    author_change_violations,
    compare_scene_content,
    diff_documents,
    format_path,
    parse_path,
)
from app.core.authoring.graph_edit.dependencies import GraphIndex, find_unhandled_action_references
from app.core.authoring.graph_edit.json_text import parse_node_text
from app.db.models import (
    AuthorProject,
    Campaign,
    ImportedAdventureDraftRevision,
    LlmCall,
)
from tests.corvus_fixture import (
    CLUE_ID,
    MIRROR_SCENE_ID,
    NEW_HELP_ID,
    NEW_REFUSE_ID,
    OLD_ACCEPT_ID,
    OLD_PROBE_ID,
    SELECTED_SCENE_ID,
    corvus_author_node,
    corvus_author_text,
    corvus_document,
    selected_node,
)


def _kinds(changes):
    return {(change.path, change.kind): change for change in changes}


def _nested(value, depth):
    for _ in range(depth):
        value = {"n": value}
    return value


def test_diff_documents_compares_lists_by_index_and_reports_kinds():
    baseline = {"a": [1, 2, 3], "obj": {"x": 1, "gone": True}, "same_null": None}
    author = {"a": [1, 9, 3, 4], "obj": {"x": 2, "new": "n"}, "same_null": None, "new_null": None}

    changes = _kinds(diff_documents(baseline, author))

    assert set(changes) == {
        ("a[1]", "changed"),
        ("a[3]", "added"),
        ("obj.x", "changed"),
        ("obj.gone", "removed"),
        ("obj.new", "added"),
        ("new_null", "added"),
    }
    assert changes[("a[1]", "changed")].baseline_value == 2
    assert changes[("a[1]", "changed")].author_value == 9
    assert changes[("a[3]", "added")].baseline_value is ABSENT
    assert changes[("a[3]", "added")].author_value == 4
    assert changes[("obj.gone", "removed")].baseline_value is True
    assert changes[("obj.gone", "removed")].author_value is ABSENT
    assert changes[("obj.new", "added")].baseline_value is ABSENT
    assert changes[("obj.new", "added")].author_value == "n"


def test_diff_documents_does_not_confuse_explicit_null_with_absence():
    removed = _kinds(diff_documents({"x": None}, {}))
    assert removed[("x", "removed")].baseline_value is None
    assert removed[("x", "removed")].author_value is ABSENT

    added = _kinds(diff_documents({}, {"x": None}))
    assert added[("x", "added")].baseline_value is ABSENT
    assert added[("x", "added")].author_value is None

    removed_list = _kinds(diff_documents({"a": [None]}, {"a": []}))
    assert removed_list[("a[0]", "removed")].baseline_value is None
    assert removed_list[("a[0]", "removed")].author_value is ABSENT


def test_diff_documents_distinguishes_bool_from_int_but_not_int_from_float():
    assert _kinds(diff_documents({"v": True}, {"v": 1}))[("v", "changed")].kind == "changed"
    assert diff_documents({"v": 1}, {"v": 1.0}) == []
    assert diff_documents({"v": False}, {"v": 0}) != []


def test_diff_documents_compares_lists_by_index_without_deduplication():
    baseline = {"items": [{"id": "a"}, {"id": "b"}]}
    with_exact_duplicate = {"items": [{"id": "a"}, {"id": "b"}, {"id": "b"}]}

    changes = _kinds(diff_documents(baseline, with_exact_duplicate))
    assert set(changes) == {("items[2]", "added")}
    assert changes[("items[2]", "added")].author_value == {"id": "b"}

    reduced = _kinds(diff_documents(with_exact_duplicate, baseline))
    assert set(reduced) == {("items[2]", "removed")}

    different = {"items": [{"id": "a"}, {"id": "b"}, {"id": "c"}]}
    changes = _kinds(diff_documents(baseline, different))
    assert set(changes) == {("items[2]", "added")}


def test_diff_documents_never_raises_on_unexpected_or_broken_equality():
    class Broken:
        def __eq__(self, other):
            raise RuntimeError("cannot compare")

    changes = diff_documents({"v": Broken(), "w": [1]}, {"v": Broken(), "w": {"a": 1}})
    paths = {(change.path, change.kind) for change in changes}
    assert ("v", "changed") in paths
    assert ("w", "changed") in paths


def test_diff_documents_handles_deep_nesting_without_recursion_error():
    baseline = _nested(0, 300)
    author = _nested(1, 300)
    changes = diff_documents(baseline, author)
    assert changes and changes[-1].kind == "changed"
    assert diff_documents({"a": baseline}, {"a": baseline}) == []


def test_format_and_parse_path_round_trip():
    path = "adventure.transitions[1].trigger.approach_id"
    tokens = parse_path(path)
    assert tokens == ("adventure", "transitions", 1, "trigger", "approach_id")
    assert format_path(tokens) == path


def test_author_change_violations_requires_exact_author_state_at_changed_path():
    baseline = {"x": 1, "other": 1}
    author = {"x": 2, "other": 1}

    assert author_change_violations(baseline, author, {"x": 2, "other": 1}) == []

    rolled_back = author_change_violations(baseline, author, {"x": 1, "other": 1})
    assert rolled_back and "x" in rolled_back[0]
    assert "изменённое автором" in rolled_back[0]

    third_value = author_change_violations(baseline, author, {"x": 3, "other": 1})
    assert third_value and "x" in third_value[0]

    removed = author_change_violations(baseline, author, {"other": 1})
    assert removed and "x" in removed[0]


def test_author_change_violations_added_and_removed_paths():
    added_baseline = {"keep": 1}
    added_author = {"keep": 1, "new": {"a": 1}}
    assert author_change_violations(added_baseline, added_author, added_author) == []

    deleted_added = author_change_violations(added_baseline, added_author, {"keep": 1})
    assert deleted_added and "new" in deleted_added[0]
    assert "добавленное автором" in deleted_added[0]

    altered_added = author_change_violations(
        added_baseline, added_author, {"keep": 1, "new": {"a": 2}}
    )
    assert altered_added and "new" in altered_added[0]
    assert "добавленное автором" in altered_added[0]

    removed_baseline = {"keep": 1, "gone": {"a": 1}}
    removed_author = {"keep": 1}
    assert author_change_violations(removed_baseline, removed_author, {"keep": 1}) == []

    restored = author_change_violations(
        removed_baseline, removed_author, {"keep": 1, "gone": {"a": 1}}
    )
    assert restored and "gone" in restored[0]
    assert "восстанавливает удалённое автором" in restored[0]

    restored_cosmetically = author_change_violations(
        removed_baseline, removed_author, {"keep": 1, "gone": {"a": 999}}
    )
    assert restored_cosmetically and "gone" in restored_cosmetically[0]
    assert "восстанавливает удалённое автором" in restored_cosmetically[0]


def test_author_change_violations_distinguishes_absence_from_null():
    baseline = {"x": None, "keep": 1}
    author = {"keep": 1}
    assert author_change_violations(baseline, author, {"keep": 1}) == []
    assert author_change_violations(baseline, author, {"keep": 1, "x": None})

    added_baseline = {"keep": 1}
    added_author = {"keep": 1, "x": None}
    assert author_change_violations(added_baseline, added_author, {"keep": 1, "x": None}) == []
    assert author_change_violations(added_baseline, added_author, {"keep": 1})


def test_author_change_violations_exempt_paths_skip_editor_owned_fields():
    baseline = {"node": {"id": "n1", "kind": "scene", "title": "a"}}
    author = {"node": {"id": "n_typo", "kind": "scene", "title": "b"}}
    exempt = (("node", "id"), ("node", "kind"))

    fixed_id = {"node": {"id": "n1", "kind": "scene", "title": "b"}}
    assert author_change_violations(baseline, author, fixed_id, exempt_paths=exempt) == []

    reverted_title = {"node": {"id": "n1", "kind": "scene", "title": "a"}}
    reasons = author_change_violations(baseline, author, reverted_title, exempt_paths=exempt)
    assert reasons and "node.title" in reasons[0]

    without_exempt = author_change_violations(baseline, author, fixed_id)
    assert without_exempt and "node.id" in without_exempt[0]


def test_author_change_violations_exempt_paths_match_exactly_not_subtree():
    baseline = {"node": {"meta": {"a": 1, "b": 1}}}
    author = {"node": {"meta": {"a": 2, "b": 2}}}
    candidate = {"node": {"meta": {"a": 1, "b": 1}}}
    reasons = author_change_violations(
        baseline, author, candidate, exempt_paths=(("node", "meta"),)
    )
    assert reasons
    assert any("node.meta.a" in reason for reason in reasons)
    assert any("node.meta.b" in reason for reason in reasons)

    exact = author_change_violations(
        baseline,
        author,
        {"node": {"meta": {"a": 1, "b": 2}}},
        exempt_paths=(("node", "meta", "a"),),
    )
    assert exact == []


def test_author_change_violations_refuses_removing_author_inserted_exact_duplicate():
    baseline = {"items": [{"id": "a"}, {"id": "b"}]}
    author = {"items": [{"id": "a"}, {"id": "b"}, {"id": "b"}]}
    candidate = {"items": [{"id": "a"}, {"id": "b"}]}

    reasons = author_change_violations(baseline, author, candidate)
    assert reasons
    assert any("items[2]" in reason and "добавленное автором" in reason for reason in reasons)


def test_author_change_violations_refuses_appending_removed_transition_at_end():
    baseline = {"t": ["t0", "t1_ok", "t1_fail"]}
    author = {"t": ["t0", "t1_fail"]}
    candidate = {"t": ["t0", "t1_fail", "t1_ok"]}

    reasons = author_change_violations(baseline, author, candidate)
    assert reasons
    assert any("t[2]" in reason for reason in reasons)


def test_author_change_violations_refuses_restoring_removed_entity_at_another_index():
    saved = {
        "approaches": [{"id": "ap_old", "title": "old"}, {"id": "ap_keep", "title": "keep"}],
        "transitions": [{"id": "t_old", "to_node_id": "n2"}, {"id": "t_keep", "to_node_id": "n2"}],
    }
    author = {
        "approaches": [{"id": "ap_new", "title": "new"}, {"id": "ap_keep", "title": "keep"}],
        "transitions": [{"id": "t_new", "to_node_id": "n2"}, {"id": "t_keep", "to_node_id": "n2"}],
    }
    candidate = {
        "approaches": [*author["approaches"], saved["approaches"][0]],
        "transitions": [*author["transitions"], saved["transitions"][0]],
    }

    reasons = author_change_violations(saved, author, candidate)
    assert reasons
    assert any("ap_old" in reason for reason in reasons)
    assert any("t_old" in reason for reason in reasons)
    assert author_change_violations(saved, author, author) == []


def test_author_change_violations_handles_deep_values_without_crashing():
    baseline = _nested(0, 300)
    author = _nested(1, 300)
    same = author_change_violations(baseline, author, author)
    assert same == []
    changed = author_change_violations(baseline, author, _nested(2, 300))
    assert changed


def test_author_change_violations_rejects_list_element_swap_preserving_index_value():
    baseline = {"transitions": [
        {"id": "t1_fb_ok", "to_node_id": "n2_end"},
        {"id": "t1_fb_fail", "to_node_id": "n2_retry"},
    ]}
    author = {"transitions": [
        {"id": "t1_fb_ok", "to_node_id": "n2_end"},
        {"id": "t1_fb_fail", "to_node_id": "n2_end"},
    ]}
    swapped = {"transitions": [
        {"id": "t1_fb_fail", "to_node_id": "n2_end"},
        {"id": "t1_fb_ok", "to_node_id": "n2_end"},
    ]}
    reasons = author_change_violations(baseline, author, swapped)
    assert reasons
    assert any(
        "подмена элемента списка" in reason and "transitions[1].id" in reason and "t1_fb_fail" in reason
        for reason in reasons
    )

    assert author_change_violations(baseline, author, author) == []


def test_author_change_violations_rejects_swapping_whole_transitions_array():
    baseline = {"adventure": {"transitions": [
        {"id": "a", "to_node_id": "x"},
        {"id": "b", "to_node_id": "y"},
        {"id": "c", "to_node_id": "z"},
    ]}}
    author = {"adventure": {"transitions": [
        {"id": "a", "to_node_id": "x"},
        {"id": "b", "to_node_id": "y"},
        {"id": "c", "to_node_id": "w"},
    ]}}
    swapped = {"adventure": {"transitions": [
        {"id": "a", "to_node_id": "x"},
        {"id": "c", "to_node_id": "w"},
        {"id": "b", "to_node_id": "y"},
    ]}}
    reasons = author_change_violations(baseline, author, swapped)
    assert reasons
    assert any("adventure.transitions[2].id" in reason for reason in reasons)


def test_author_change_violations_allows_exempt_node_id_restored_from_baseline():
    baseline = {"nodes": [{"id": "n1", "title": "a"}]}
    author = {"nodes": [{"id": "n_typo", "title": "b"}]}
    exempt = (("nodes", 0, "id"), ("nodes", 0, "kind"))

    fixed = {"nodes": [{"id": "n1", "title": "b"}]}
    assert author_change_violations(baseline, author, fixed, exempt_paths=exempt) == []

    third_id = {"nodes": [{"id": "n_other", "title": "b"}]}
    reasons = author_change_violations(baseline, author, third_id, exempt_paths=exempt)
    assert reasons
    assert any("nodes[0].id" in reason for reason in reasons)

    unfixed_title = {"nodes": [{"id": "n1", "title": "a"}]}
    title_reasons = author_change_violations(baseline, author, unfixed_title, exempt_paths=exempt)
    assert title_reasons and any("nodes[0].title" in reason for reason in title_reasons)


def test_author_change_violations_protects_union_of_transitions_against_final_author():
    saved = {"description": "A", "title": "T"}
    snapshot = {"description": "B", "title": "T"}
    author = {"description": "A", "title": "T"}

    # Ручной возврат к сохранённому значению не снимает защиту: затронут путь description.
    assert author_change_violations(saved, author, {"description": "C", "title": "T"}, through_docs=(snapshot,))
    assert author_change_violations(saved, author, {"description": "B", "title": "T"}, through_docs=(snapshot,))
    # Конечное значение автора и правка соседнего незатронутого пути разрешены.
    final_ok = {"description": "A", "title": "Новый"}
    assert author_change_violations(saved, author, final_ok, through_docs=(snapshot,)) == []

    # Промежуточное значение не становится целью проверки, цель — итоговый author.
    saved2 = {"description": "A", "title": "T"}
    snapshot2 = {"description": "B", "title": "T"}
    author2 = {"description": "C", "title": "T"}
    assert author_change_violations(saved2, author2, {"description": "A", "title": "T"}, through_docs=(snapshot2,))
    assert author_change_violations(saved2, author2, {"description": "B", "title": "T"}, through_docs=(snapshot2,))
    final2 = {"description": "C", "title": "T"}
    assert author_change_violations(saved2, author2, final2, through_docs=(snapshot2,)) == []


def test_author_change_violations_layered_final_absence_and_null():
    saved = {"x": "A", "keep": 1}
    snapshot = {"x": "B", "keep": 1}
    author = {"keep": 1}

    assert author_change_violations(saved, author, {"keep": 1}, through_docs=(snapshot,)) == []
    assert author_change_violations(saved, author, {"keep": 1, "x": "A"}, through_docs=(snapshot,))
    assert author_change_violations(saved, author, {"keep": 1, "x": None}, through_docs=(snapshot,))

    saved_null = {"x": None, "keep": 1}
    snapshot_null = {"keep": 1}
    author_null = {"x": None, "keep": 1}
    null_final = {"x": None, "keep": 1}
    assert author_change_violations(
        saved_null, author_null, null_final, through_docs=(snapshot_null,)
    ) == []
    assert author_change_violations(saved_null, author_null, {"keep": 1}, through_docs=(snapshot_null,))


def test_author_change_violations_layered_uses_final_author_id_not_intermediate():
    saved = {"id": "n_saved", "title": "T"}
    snapshot = {"id": "n_mid", "title": "T"}
    author = {"id": "n_final", "title": "T"}

    intermediate = author_change_violations(
        saved, author, {"id": "n_mid", "title": "T"}, through_docs=(snapshot,)
    )
    assert intermediate
    assert any("n_final" in reason and "n_mid" in reason for reason in intermediate)
    assert author_change_violations(
        saved, author, {"id": "n_final", "title": "Новый"}, through_docs=(snapshot,)
    ) == []


def test_author_change_violations_added_entity_protected_as_whole_with_exempt_identity():
    author = {"id": "n_new", "kind": "scene", "title": "Автор", "description": "Текст"}
    exempt = (("id",), ("kind",))
    same = {"id": "n_new", "kind": "scene", "title": "Автор", "description": "Текст"}

    assert author_change_violations(
        ABSENT, author, same, exempt_paths=exempt, through_docs=(author,),
    ) == []
    # Возврат ошибочного id автора к identity снапшота разрешён (как и в _check_candidate).
    typo_author = {**author, "id": "n_typo"}
    assert author_change_violations(
        ABSENT, typo_author, same, exempt_paths=exempt, through_docs=(same,),
    ) == []
    changed = author_change_violations(
        ABSENT, author, {"id": "n_new", "kind": "scene", "title": "Другой", "description": "Текст"},
        exempt_paths=exempt, through_docs=(author,), display_prefix=("nodes", 1),
    )
    assert changed and any("nodes[1].title" in reason for reason in changed)


def test_author_change_violations_layered_list_element_substitution():
    saved = {"t": [{"id": "a", "v": 1}, {"id": "b", "v": 2}]}
    snapshot = {"t": [{"id": "a", "v": 3}, {"id": "b", "v": 2}]}
    author = {"t": [{"id": "a", "v": 1}, {"id": "b", "v": 2}]}
    swapped = {"t": [{"id": "b", "v": 2}, {"id": "a", "v": 1}]}

    reasons = author_change_violations(saved, author, swapped, through_docs=(snapshot,))
    assert reasons
    assert any("подмена элемента списка" in reason and "t[0].id" in reason for reason in reasons)


def test_author_change_violations_protects_working_removed_and_moved_scoped_entities():
    # 1) saved -> working -> text: entity added in working and replaced in text cannot return elsewhere.
    saved = {
        "adventure": {
            "turns": [{"number": 1, "nodes": [
                {"id": "s1", "kind": "scene", "approaches": [{"id": "ap_keep", "title": "Keep"}]},
            ]}],
            "transitions": [],
        }
    }
    working = {
        "adventure": {
            "turns": [{"number": 1, "nodes": [
                {"id": "s1", "kind": "scene", "approaches": [
                    {"id": "ap_keep", "title": "Keep"},
                    {"id": "ap_working", "title": "Working"},
                ]},
            ]}],
            "transitions": [],
        }
    }
    text = {
        "adventure": {
            "turns": [{"number": 1, "nodes": [
                {"id": "s1", "kind": "scene", "approaches": [
                    {"id": "ap_keep", "title": "Keep"},
                    {"id": "ap_new", "title": "New"},
                ]},
            ]}],
            "transitions": [],
        }
    }
    restored_from_working = {
        "adventure": {
            "turns": [{"number": 1, "nodes": [
                {"id": "s1", "kind": "scene", "approaches": [
                    {"id": "ap_keep", "title": "Keep"},
                    {"id": "ap_new", "title": "New"},
                    {"id": "ap_working", "title": "Working"},
                ]},
            ]}],
            "transitions": [],
        }
    }
    reasons_working = author_change_violations(
        saved, text, restored_from_working, through_docs=(working,),
    )
    assert reasons_working and any("ap_working" in reason for reason in reasons_working)

    # 2) Moved/reordered scene: removed approach in s1 cannot be restored into s1 at its new index.
    saved_scenes = {
        "adventure": {
            "turns": [{"number": 1, "nodes": [
                {"id": "s1", "kind": "scene", "approaches": [
                    {"id": "ap_old", "title": "Old"},
                    {"id": "ap_keep", "title": "Keep"},
                ]},
                {"id": "s2", "kind": "scene", "approaches": []},
            ]}],
            "transitions": [],
        }
    }
    author_moved = {
        "adventure": {
            "turns": [{"number": 1, "nodes": [
                {"id": "s2", "kind": "scene", "approaches": []},
                {"id": "s1", "kind": "scene", "approaches": [{"id": "ap_keep", "title": "Keep"}]},
            ]}],
            "transitions": [],
        }
    }
    candidate_restored_in_moved = {
        "adventure": {
            "turns": [{"number": 1, "nodes": [
                {"id": "s2", "kind": "scene", "approaches": []},
                {"id": "s1", "kind": "scene", "approaches": [
                    {"id": "ap_keep", "title": "Keep"},
                    {"id": "ap_old", "title": "Old"},
                ]},
            ]}],
            "transitions": [],
        }
    }
    reasons_moved = author_change_violations(saved_scenes, author_moved, candidate_restored_in_moved)
    assert reasons_moved and any("ap_old" in reason for reason in reasons_moved)

    # 3) Permitted: author removes in working and reintroduces in text.
    reintroduced_text = copy.deepcopy(working)
    assert author_change_violations(
        saved, reintroduced_text, reintroduced_text, through_docs=(saved, working)[:1],
    ) == []
    assert author_change_violations(
        working, reintroduced_text, reintroduced_text, through_docs=(saved,),
    ) == []

    # 4) Permitted: equal local approach ID in s1 and s2; removed only in s1, kept in s2.
    shared_saved = {
        "adventure": {
            "turns": [{"number": 1, "nodes": [
                {"id": "s1", "kind": "scene", "approaches": [{"id": "ap_local", "title": "S1"}]},
                {"id": "s2", "kind": "scene", "title": "T2", "approaches": [{"id": "ap_local", "title": "S2"}]},
            ]}],
            "transitions": [],
        }
    }
    shared_author = {
        "adventure": {
            "turns": [{"number": 1, "nodes": [
                {"id": "s1", "kind": "scene", "approaches": []},
                {"id": "s2", "kind": "scene", "title": "T2", "approaches": [{"id": "ap_local", "title": "S2"}]},
            ]}],
            "transitions": [],
        }
    }
    shared_candidate_ok = copy.deepcopy(shared_author)
    shared_candidate_ok["adventure"]["turns"][0]["nodes"][1]["title"] = "T2 fixed"
    assert author_change_violations(shared_saved, shared_author, shared_candidate_ok) == []

    shared_candidate_bad = copy.deepcopy(shared_author)
    shared_candidate_bad["adventure"]["turns"][0]["nodes"][0]["approaches"].append(
        {"id": "ap_local", "title": "S1"}
    )
    reasons_scoped = author_change_violations(shared_saved, shared_author, shared_candidate_bad)
    assert reasons_scoped and any("ap_local" in reason for reason in reasons_scoped)


def test_parse_path_rejects_non_ascii_digits():
    with pytest.raises(ValueError):
        parse_path("location_ids[٠]")
    assert parse_path("location_ids[0]") == ("location_ids", 0)


# ---------------------------------------------------------------------------
# PR 2: детерминированный анализ связей (без ИИ) и фикстура Корвуса
# ---------------------------------------------------------------------------

GRAPH_EDIT_URL = "/api/author/adventure-assistant/messages"


def _text(node):
    return json.dumps(node, ensure_ascii=False, indent=2)


def _analyze(doc, text=None, *, node_id=SELECTED_SCENE_ID, request_id="req-1", **kwargs):
    return analyze_graph_edit(
        doc,
        node_id=node_id,
        text=text if text is not None else corvus_author_text(doc),
        request_id=request_id,
        base_revision=kwargs.pop("base_revision", 0),
        source_scope=kwargs.pop("source_scope", "preview"),
        source_ref=kwargs.pop("source_ref", "preview"),
    )


def _conflicts_by_key(result):
    return {(item["code"], item["key"]): item for item in result["conflicts"]}


def _deps_by_key(result):
    return {item["key"]: item for item in result["dependencies"]}


def _options_for(result, conflict):
    """Возвращает (actions, outcomes, targets) с учётом общей группы вариантов."""
    inline = conflict.get("allowed") or {}
    group_id = conflict.get("option_group")
    if group_id:
        group = result["option_groups"][group_id]
    else:
        group = inline
    return group.get("actions", []), inline.get("outcomes", []), group.get("targets", [])


def test_corvus_fixture_base_graph_is_strictly_valid():
    doc = corvus_document()

    assert validate_adventure(doc) == []

    node = selected_node(doc)
    turn = doc["adventure"]["turns"][1]["nodes"][0]
    assert turn is node
    assert node["id"] == SELECTED_SCENE_ID and node["kind"] == "scene"
    assert node["fallback"] is not None
    assert [ap["id"] for ap in node["approaches"]] == [OLD_ACCEPT_ID, OLD_PROBE_ID]

    mirror = next(
        node
        for turn in doc["adventure"]["turns"]
        for node in turn["nodes"]
        if node["id"] == MIRROR_SCENE_ID
    )
    assert mirror["id"] != node["id"]
    assert mirror["title"] == node["title"] == "Условия Корвуса"

    clue = doc["adventure"]["clues"][0]
    assert clue["id"] == CLUE_ID
    assert clue["sources"] == [{"node_id": SELECTED_SCENE_ID, "approach_id": OLD_PROBE_ID}]
    assert doc["adventure"]["tasks"][0]["routes"][0]["steps"] == [
        {"node_id": SELECTED_SCENE_ID, "approach_id": OLD_ACCEPT_ID}
    ]
    assert {branch["id"] for branch in doc["adventure"]["branches"]} == {"br_a", "br_b"}
    incoming = [
        tr
        for tr in doc["adventure"]["transitions"]
        if tr["to_node_id"] == SELECTED_SCENE_ID
    ]
    assert [tr["id"] for tr in incoming] == ["t0"]
    assert any(
        ap.get("retry_of")
        == {"node_id": SELECTED_SCENE_ID, "approach_id": OLD_ACCEPT_ID}
        for node in doc["adventure"]["turns"][2]["nodes"]
        for ap in node.get("approaches", [])
    )


def test_compare_scene_content_distinguishes_approach_identity_changes_and_fallback():
    baseline = {
        "id": "scene",
        "kind": "scene",
        "title": "T",
        "approaches": [
            {"id": "a", "title": "A"},
            {"id": "b", "title": "B"},
            {"id": "c", "title": "C"},
        ],
        "fallback": {"description": "old", "check": None},
        "unmatched": {"description": "same", "on_failure": []},
    }
    author = {
        "id": "scene",
        "kind": "scene",
        "title": "T",
        "approaches": [
            {"id": "d", "title": "D"},
            {"id": "c", "title": "C2"},
            {"id": "a", "title": "A"},
        ],
        "unmatched": {"description": "same", "on_failure": []},
    }
    baseline_copy = copy.deepcopy(baseline)
    author_copy = copy.deepcopy(author)

    changes = compare_scene_content("scene", baseline, author)
    by = {(change["kind"], change["approach_id"]): change for change in changes}

    assert ("approach_removed", "b") in by
    assert ("approach_added", "d") in by
    assert ("approach_changed", "c") in by
    assert ("approach_moved", "a") in by
    assert by[("approach_changed", "c")]["fields"] == ["title"]
    assert by[("approach_removed", "b")]["key"] == "scene:scene:approach:b"
    assert ("fallback_removed", None) in by
    assert ("fallback_added", None) not in by
    assert ("fallback_changed", None) not in by
    # unmatched не путается с fallback
    assert not any(change["kind"].startswith("unmatched") for change in changes)
    assert baseline == baseline_copy
    assert author == author_copy


def test_analyze_corvus_replacement_reports_removed_added_fallback_and_all_dependencies():
    doc = corvus_document()
    doc_before = copy.deepcopy(doc)
    node = corvus_author_node(doc)
    node_before = copy.deepcopy(node)
    text = _text(node)

    result = _analyze(doc, text)

    assert doc == doc_before
    assert node == node_before
    assert result["request_id"] == "req-1"
    assert isinstance(result["snapshot"], str) and len(result["snapshot"]) >= 32
    assert result["status"] == "needs_clarification"
    assert result["node_id"] == SELECTED_SCENE_ID
    assert result["turn"] == 1
    assert result["operations"] == []
    assert result["candidate_document"] is None

    change_kinds = {(change["kind"], change["approach_id"]) for change in result["changes"]}
    assert ("approach_removed", OLD_ACCEPT_ID) in change_kinds
    assert ("approach_removed", OLD_PROBE_ID) in change_kinds
    assert ("approach_added", NEW_HELP_ID) in change_kinds
    assert ("approach_added", NEW_REFUSE_ID) in change_kinds
    assert ("fallback_removed", None) in change_kinds
    assert not any(change["kind"].startswith("unmatched") for change in result["changes"])

    conflicts = _conflicts_by_key(result)
    # Старые стрелки потеряли способы, включая fallback ($improvised), но не $unmatched.
    for tid, ap in (
        ("t1_accept_ok", OLD_ACCEPT_ID),
        ("t1_accept_fail", OLD_ACCEPT_ID),
        ("t1_probe_ok", OLD_PROBE_ID),
        ("t1_probe_fail", OLD_PROBE_ID),
        ("t1_fb_ok", "$improvised"),
        ("t1_fb_fail", "$improvised"),
    ):
        key = f"scene:{SELECTED_SCENE_ID}:transition:{tid}:{ap}"
        assert ("transition_missing_action", key) in conflicts
    assert not any("$unmatched" in key for (_, key) in conflicts)
    assert any(
        c["code"] == "transition_missing_action"
        and c["details"]["approach_id"] == "$improvised"
        and c["details"]["removed_fallback"] is True
        for c in result["conflicts"]
    )

    # Новые способы требуют переходов; цели только снимка A, ход 2.
    for ap in (NEW_HELP_ID, NEW_REFUSE_ID):
        outcomes = ["success", "failure"] if ap == NEW_HELP_ID else ["success"]
        for outcome in outcomes:
            key = f"scene:{SELECTED_SCENE_ID}:approach:{ap}:{outcome}"
            conflict = conflicts[("missing_transition", key)]
            _actions, _outcomes, targets = _options_for(result, conflict)
            assert {t["node_id"] for t in targets} == {
                "n2_end",
                MIRROR_SCENE_ID,
            }
            assert conflict["action"] == "add_transition"

    clue_conflict = conflicts[
        (
            "clue_source_missing_action",
            f"clue:{CLUE_ID}:source:{SELECTED_SCENE_ID}:{OLD_PROBE_ID}",
        )
    ]
    assert clue_conflict["action"] == "rebind_clue_source"
    clue_actions, _clue_outcomes, _clue_targets = _options_for(result, clue_conflict)
    allowed_actions = {
        (item["node_id"], item["approach_id"]): item["outcomes"]
        for item in clue_actions
    }
    assert allowed_actions[(SELECTED_SCENE_ID, NEW_HELP_ID)] == ["failure", "success"]
    assert allowed_actions[(SELECTED_SCENE_ID, NEW_REFUSE_ID)] == ["success"]
    assert (SELECTED_SCENE_ID, OLD_PROBE_ID) not in allowed_actions
    assert (SELECTED_SCENE_ID, "$improvised") not in allowed_actions

    route_conflict = conflicts[
        (
            "route_step_missing_action",
            f"task:t_1:route:r_1:step:{SELECTED_SCENE_ID}:{OLD_ACCEPT_ID}",
        )
    ]
    assert route_conflict["action"] == "rebind_route_step"
    route_actions, _route_outcomes, _route_targets = _options_for(result, route_conflict)
    assert any(
        item["approach_id"] == NEW_HELP_ID
        for item in route_actions
    )

    retry_conflict = conflicts[
        (
            "retry_reference_missing",
            f"retry:{MIRROR_SCENE_ID}:ap_retry->{SELECTED_SCENE_ID}:{OLD_ACCEPT_ID}",
        )
    ]
    assert retry_conflict["details"]["source_node_id"] == SELECTED_SCENE_ID
    assert retry_conflict["details"]["source_approach_id"] == OLD_ACCEPT_ID

    deps = _deps_by_key(result)
    assert deps["transition:t0"]["kind"] == "incoming_transition"
    assert deps["transition:t0"]["status"] == "unchanged"
    assert deps["transition:t1_accept_ok"]["status"] == "missing"
    assert deps["transition:t1_unm"]["status"] == "unchanged"
    assert (
        deps[f"clue:{CLUE_ID}:source:{SELECTED_SCENE_ID}:{OLD_PROBE_ID}"]["status"]
        == "missing"
    )
    assert (
        deps[
            f"clue:{CLUE_ID}:effect:{SELECTED_SCENE_ID}:{OLD_PROBE_ID}:success"
        ]["status"]
        == "missing"
    )
    assert (
        deps[
            f"task:t_1:route:r_1:step:{SELECTED_SCENE_ID}:{OLD_ACCEPT_ID}"
        ]["status"]
        == "missing"
    )
    retry_dep = deps[f"retry:{MIRROR_SCENE_ID}:ap_retry->{SELECTED_SCENE_ID}:{OLD_ACCEPT_ID}"]
    assert retry_dep["kind"] == "retry_reference"
    assert retry_dep["status"] == "missing"
    assert deps["reachability:ending:n2_end"]["details"]["structural"] is True
    assert deps["reachability:ending:n2_end"]["details"]["reachable_before"] is True
    assert deps["reachability:ending:n2_end"]["details"]["reachable_after"] is False

    # Публикация состояния остаётся 200-контрактом: никаких кандидатов и операций.
    assert "candidate_document" in result and result["candidate_document"] is None


def test_analyze_keys_are_stable_under_list_reordering_and_snapshot_is_deterministic():
    doc = corvus_document()
    text = corvus_author_text(doc)
    base = _analyze(doc, text, request_id="req-a")

    reordered = copy.deepcopy(doc)
    adventure = reordered["adventure"]
    adventure["transitions"] = list(reversed(adventure["transitions"]))
    adventure["clues"] = list(reversed(adventure["clues"]))
    adventure["tasks"][0]["routes"][0]["steps"] = list(
        reversed(adventure["tasks"][0]["routes"][0]["steps"])
    )
    turn2 = adventure["turns"][2]["nodes"]
    adventure["turns"][2]["nodes"] = list(reversed(turn2))
    node = corvus_author_node(doc)
    node["approaches"] = list(reversed(node["approaches"]))
    reordered_text = _text(node)
    assert validate_adventure(reordered) == []
    after = _analyze(reordered, reordered_text, request_id="req-b")

    assert base["snapshot"] != after["snapshot"]
    assert {c["key"] for c in base["conflicts"]} == {c["key"] for c in after["conflicts"]}
    assert {c["code"] for c in base["conflicts"]} == {c["code"] for c in after["conflicts"]}
    assert {d["key"] for d in base["dependencies"]} == {
        d["key"] for d in after["dependencies"]
    }
    assert {c["key"] for c in base["changes"]} == {c["key"] for c in after["changes"]}

    same_again = _analyze(doc, text, request_id="req-other")
    assert same_again["snapshot"] == base["snapshot"]
    assert same_again["conflicts"] == base["conflicts"]
    assert same_again["dependencies"] == base["dependencies"]

    changed_text = text.replace("Помочь Корвусу по совести", "Помочь Корвусу")
    assert _analyze(doc, changed_text, request_id="req-a")["snapshot"] != base["snapshot"]
    assert _analyze(doc, text, request_id="req-a", base_revision=1)["snapshot"] != base["snapshot"]
    draft_d1 = _analyze(
        doc, text, request_id="req-a", source_scope="draft", source_ref="d1"
    )["snapshot"]
    draft_d2 = _analyze(
        doc, text, request_id="req-a", source_scope="draft", source_ref="d2"
    )["snapshot"]
    assert draft_d1 != base["snapshot"]
    assert draft_d2 != draft_d1
    changed_b = copy.deepcopy(doc)
    changed_b["world"]["description"] = "Другое описание"
    assert _analyze(changed_b, text, request_id="req-a")["snapshot"] != base["snapshot"]


def test_analyze_effect_loss_and_outcome_change_are_reported_with_available_choices():
    doc = corvus_document()
    node = copy.deepcopy(selected_node(doc))
    probe = next(ap for ap in node["approaches"] if ap["id"] == OLD_PROBE_ID)
    probe["on_success"] = []

    lost = _analyze(doc, _text(node))
    assert lost["status"] == "needs_clarification"
    conflict = _conflicts_by_key(lost)[
        (
            "clue_source_not_revealed",
            f"clue:{CLUE_ID}:source:{SELECTED_SCENE_ID}:{OLD_PROBE_ID}",
        )
    ]
    assert conflict["action"] == "rebind_clue_source"
    assert conflict["details"]["previous_outcomes_with_reveal"] == ["success"]
    assert conflict["details"]["current_outcomes_with_reveal"] == []
    action_options, outcome_options, _targets = _options_for(lost, conflict)
    actions = {
        (item["node_id"], item["approach_id"]): item["outcomes"]
        for item in action_options
    }
    assert actions[(SELECTED_SCENE_ID, OLD_PROBE_ID)] == ["failure", "success"]
    assert outcome_options == ["failure", "success"]
    assert any(
        issue["related"] and issue["path"].startswith("adventure.clues[0].sources")
        for issue in lost["issues"]
    )

    moved = copy.deepcopy(selected_node(doc))
    probe = next(ap for ap in moved["approaches"] if ap["id"] == OLD_PROBE_ID)
    reveal = next(e for e in probe["on_success"] if e["kind"] == "reveal_clue")
    probe["on_success"].remove(reveal)
    probe["on_failure"].append(reveal)
    changed = _analyze(doc, _text(moved))
    conflict = _conflicts_by_key(changed)[
        (
            "clue_effect_outcome_changed",
            f"clue:{CLUE_ID}:source:{SELECTED_SCENE_ID}:{OLD_PROBE_ID}",
        )
    ]
    assert conflict["details"]["previous_outcomes_with_reveal"] == ["success"]
    assert conflict["details"]["current_outcomes_with_reveal"] == ["failure"]
    assert conflict["allowed"]["outcomes"] == ["failure", "success"]


def test_analyze_check_change_blocks_invalid_outcome_and_retry_threshold():
    doc = corvus_document()
    node = copy.deepcopy(selected_node(doc))
    probe = next(ap for ap in node["approaches"] if ap["id"] == OLD_PROBE_ID)
    probe["check"] = None
    probe["on_failure"] = []

    result = _analyze(doc, _text(node))
    conflict = _conflicts_by_key(result)[
        (
            "transition_outcome_invalid",
            f"scene:{SELECTED_SCENE_ID}:transition:t1_probe_fail:{OLD_PROBE_ID}:failure",
        )
    ]
    assert conflict["allowed"]["outcomes"] == ["success"]
    assert conflict["details"]["approach_id"] == OLD_PROBE_ID
    assert conflict["details"]["outcome"] == "failure"
    assert any(
        change["kind"] == "approach_changed" and change["approach_id"] == OLD_PROBE_ID
        for change in result["changes"]
    )

    threshold_node = copy.deepcopy(selected_node(doc))
    accept = next(
        ap for ap in threshold_node["approaches"] if ap["id"] == OLD_ACCEPT_ID
    )
    accept["check"]["difficulty"] = 15
    automatic = next(ap for ap in corvus_author_node(doc)["approaches"] if ap["id"] == NEW_REFUSE_ID)
    threshold_node["approaches"].append(automatic)
    threshold = _analyze(doc, _text(threshold_node))
    conflict = _conflicts_by_key(threshold)[
        (
            "retry_threshold",
            f"retry:{MIRROR_SCENE_ID}:ap_retry->{SELECTED_SCENE_ID}:{OLD_ACCEPT_ID}",
        )
    ]
    assert conflict["details"]["retry_difficulty"] == 14
    assert conflict["details"]["source_difficulty"] == 15
    assert conflict["details"]["minimum_difficulty"] == 16
    assert conflict["action"] == "manual_review"
    group = threshold["option_groups"][conflict["option_group"]]
    assert {action["approach_id"] for action in group["actions"]} >= {OLD_PROBE_ID}
    assert all(action["has_check"] and "failure" in action["outcomes"] for action in group["actions"])
    question = next(q for q in threshold["questions"] if q["key"] == conflict["key"])
    assert question["option_group"] == conflict["option_group"]
    assert question["allowed"]["outcomes"] == ["failure"]


def test_analyze_retry_failure_link_limits_options_to_eligible_source_and_retry_target():
    doc = corvus_document()
    transitions = doc["adventure"]["transitions"]
    next(t for t in transitions if t["id"] == "t1_probe_fail")["to_node_id"] = "n2_end"
    assert validate_adventure(doc) == []
    retry_scene = copy.deepcopy(doc["adventure"]["turns"][2]["nodes"][1])
    retry_scene["approaches"][0]["retry_of"]["approach_id"] = OLD_PROBE_ID

    result = _analyze(doc, _text(retry_scene), node_id=MIRROR_SCENE_ID)

    conflict = next(c for c in result["conflicts"] if c["code"] == "retry_failure_link")
    group = result["option_groups"][conflict["option_group"]]
    assert {a["approach_id"] for a in group["actions"]} == {OLD_ACCEPT_ID, OLD_PROBE_ID, "$improvised"}
    assert all(a["node_id"] == SELECTED_SCENE_ID and a["has_check"] for a in group["actions"])
    assert [t["node_id"] for t in group["targets"]] == [MIRROR_SCENE_ID]


def test_analyze_shares_retry_options_across_approaches_in_same_context(monkeypatch):
    import hashlib

    sha256 = hashlib.sha256
    hashed_groups: list[bytes] = []

    def track_groups(data=b"", **kwargs):
        if data.startswith(b'{"actions":'):
            hashed_groups.append(data)
        return sha256(data, **kwargs)

    monkeypatch.setattr(hashlib, "sha256", track_groups)
    doc = corvus_document()
    mirror = doc["adventure"]["turns"][2]["nodes"][1]
    for i in range(12):
        new_retry = copy.deepcopy(mirror["approaches"][0])
        new_retry["id"] = f"ap_retry_{i}"
        mirror["approaches"].append(new_retry)
        for outcome in ("success", "failure"):
            doc["adventure"]["transitions"].append({
                "id": f"tr_retry_{i}_{outcome}",
                "from_node_id": MIRROR_SCENE_ID,
                "to_node_id": "n3_end",
                "trigger": {"kind": "approach", "approach_id": new_retry["id"], "outcome": outcome},
            })
    assert validate_adventure(doc) == []
    node = copy.deepcopy(selected_node(doc))
    node["approaches"][0]["check"]["difficulty"] = 15

    result = _analyze(doc, _text(node))

    groups = [c["option_group"] for c in result["conflicts"] if c["code"] == "retry_threshold"]
    assert len(groups) == 13 and len(set(groups)) == 1
    assert sum(f"og:{sha256(data).hexdigest()[:12]}" == groups[0] for data in hashed_groups) == 1


def test_analyze_stops_before_dependency_traversal_on_bad_node_text_and_identity():
    doc = corvus_document()

    syntax = _analyze(doc, "{")
    assert syntax["status"] == "validation_failed"
    assert syntax["conflicts"] == [] and syntax["changes"] == []
    assert syntax["dependencies"] == [] and syntax["operations"] == []
    assert syntax["issues"][0]["code"] == "text_syntax"

    trailing_comma = _analyze(doc, '{"id": "scene_corvus_contract",}')
    assert trailing_comma["status"] == "validation_failed"
    assert trailing_comma["issues"][0]["code"] == "text_syntax"

    non_object = _analyze(doc, "[1, 2, 3]")
    assert non_object["status"] == "validation_failed"
    assert non_object["issues"][0]["code"] == "text_not_object"

    duplicate_keys = _analyze(
        doc,
        '{"id":"scene_corvus_contract","kind":"scene","id":"scene_corvus_contract"}',
    )
    assert duplicate_keys["status"] == "validation_failed"
    issue = next(i for i in duplicate_keys["issues"] if i["code"] == "text_duplicate_keys")
    assert issue["details"]["duplicate_keys"] == ["id"]
    assert duplicate_keys["conflicts"] == [] and duplicate_keys["dependencies"] == []

    deep = {"x": "v"}
    for _ in range(150):
        deep = {"x": deep}
    too_deep = _analyze(doc, _text(deep))
    assert too_deep["status"] == "validation_failed"
    assert too_deep["issues"][0]["code"] == "text_too_deep"

    unsafe_number = _analyze(doc, '{"id":"scene_corvus_contract","n":9007199254740992}')
    assert unsafe_number["status"] == "validation_failed"
    assert unsafe_number["issues"][0]["code"] == "text_unsafe_number"

    surrogate = _analyze(doc, '{"id":"scene_corvus_contract","title":"\\ud800"}')
    assert surrogate["status"] == "validation_failed"
    assert surrogate["issues"][0]["code"] == "text_lone_surrogate"

    assert parse_node_text("{}")[0] == {}
    parsed, problems = parse_node_text('{"a":1,"a":2}')
    assert parsed["a"] == 2 and problems[0]["code"] == "text_duplicate_keys"

    # Дубли ID способов останавливают анализ до обхода графа; ключ стабилен.
    duplicate_node = corvus_author_node(doc)
    duplicate_node["approaches"].append(copy.deepcopy(duplicate_node["approaches"][0]))
    duplicate = _analyze(doc, _text(duplicate_node))
    assert duplicate["status"] == "validation_failed"
    conflict = duplicate["conflicts"][0]
    assert conflict["code"] == "duplicate_approach_ids"
    assert conflict["key"] == f"scene:{SELECTED_SCENE_ID}:approaches:duplicate:{NEW_HELP_ID}"
    assert conflict["details"]["duplicate_ids"] == [NEW_HELP_ID]
    assert conflict["allowed"].get("actions", []) == []
    assert duplicate["dependencies"] == [] and duplicate["changes"] == []

    reordered_duplicate = copy.deepcopy(duplicate_node)
    reordered_duplicate["approaches"] = [
        reordered_duplicate["approaches"][1],  # refuse
        *reordered_duplicate["approaches"][:1],
        reordered_duplicate["approaches"][0],  # help
    ]
    again = _analyze(doc, _text(reordered_duplicate))
    assert again["conflicts"][0]["key"] == conflict["key"]

    # Чужой ID: оба значения и точное действие только для клика автора.
    wrong_id_node = copy.deepcopy(selected_node(doc))
    wrong_id_node["id"] = "scene_corvus_terms"
    wrong_id = _analyze(doc, _text(wrong_id_node))
    assert wrong_id["status"] == "validation_failed"
    conflict = wrong_id["conflicts"][0]
    assert conflict["code"] == "node_id_mismatch"
    assert conflict["action"] == "use_selected_node_id"
    assert conflict["entity"] == {
        "selected_node_id": SELECTED_SCENE_ID,
        "proposed_node_id": "scene_corvus_terms",
    }
    assert SELECTED_SCENE_ID in conflict["message"] and "scene_corvus_terms" in conflict["message"]
    assert wrong_id["dependencies"] == [] and wrong_id["changes"] == []
    assert wrong_id["status"] != "ready"

    # Тип узла неизменяем и другой kind неприменим.
    wrong_kind_node = copy.deepcopy(selected_node(doc))
    wrong_kind_node["kind"] = "ending"
    wrong_kind = _analyze(doc, _text(wrong_kind_node))
    assert wrong_kind["status"] == "scope_conflict"
    conflict = wrong_kind["conflicts"][0]
    assert conflict["code"] == "node_kind_mismatch"
    assert conflict["entity"]["expected_kind"] == "scene"
    assert conflict["entity"]["actual_kind"] == "ending"
    assert conflict["action"] == "edit_in_document"
    assert wrong_kind["dependencies"] == []

    opening = doc["adventure"]["turns"][0]["nodes"][0]
    non_scene = _analyze(doc, _text(opening), node_id=opening["id"])
    assert non_scene["status"] == "scope_conflict"
    assert non_scene["conflicts"][0]["code"] == "unsupported_node_kind"
    assert non_scene["conflicts"][0]["entity"]["kind"] == "opening"
    assert non_scene["dependencies"] == []

    duplicate_in_b = corvus_document()
    selected = selected_node(duplicate_in_b)
    selected["approaches"].append(copy.deepcopy(selected["approaches"][0]))
    ambiguous = _analyze(duplicate_in_b, corvus_author_text(duplicate_in_b))
    assert ambiguous["status"] == "scope_conflict"
    assert ambiguous["conflicts"][0]["code"] == "ambiguous_duplicate"
    assert ambiguous["conflicts"][0]["key"] == (
        f"scene:{SELECTED_SCENE_ID}:approaches:duplicate:{OLD_ACCEPT_ID}"
    )
    assert ambiguous["dependencies"] == []

    broken_source = corvus_document()
    broken_source["schema_version"] = 1
    unreliable = _analyze(broken_source, corvus_author_text(corvus_document()))
    assert unreliable["status"] == "scope_conflict"
    assert unreliable["conflicts"][0]["code"] == "source_unreliable"
    assert unreliable["dependencies"] == []


def test_analyze_no_changes_and_unrelated_issues_are_separated():
    doc = corvus_document()
    unchanged = _analyze(doc, _text(selected_node(doc)))
    assert unchanged["status"] == "no_changes"
    assert unchanged["changes"] == []
    assert unchanged["conflicts"] == []
    assert unchanged["operations"] == []
    assert unchanged["candidate_document"] is None

    with_foreign = corvus_document()
    with_foreign["adventure"]["tasks"].append(
        {
            "id": "t_unrelated",
            "title": "Посторонняя задача",
            "description": "Не связана с Корвусом.",
            "stakes": "Нет.",
            "completion": {
                "mode": "all",
                "predicates": [{"kind": "party_has_item", "target_id": "item_1"}],
            },
            "routes": [
                {
                    "id": "r_unrelated",
                    "title": "Посторонний маршрут",
                    "description": "Сломанная ссылка.",
                    "steps": [
                        {"node_id": "missing_node", "approach_id": "missing_approach"}
                    ],
                }
            ],
        }
    )
    assert validate_adventure(with_foreign)  # старая посторонняя ошибка
    result = _analyze(with_foreign, corvus_author_text(doc))
    assert result["status"] == "needs_clarification"
    foreign = [
        issue
        for issue in result["issues"]
        if issue["path"].startswith("adventure.tasks[1].routes[0].steps[0]")
    ]
    assert foreign and all(issue["related"] is False for issue in foreign)
    assert any(
        issue["related"] is True
        and issue["path"].startswith("adventure.clues[0].sources")
        for issue in result["issues"]
    )
    assert not any(
        issue["code"] == "validation"
        and issue["related"]
        and "tasks[1]" in (issue["path"] or "")
        for issue in result["issues"]
    )
    assert result["conflicts"]  # связанные блокеры остались отдельными конфликтами


def test_dependency_helper_exposes_unknown_affected_relations():
    document = {
        "adventure": {
            "transitions": [
                {"id": "tr", "trigger": {"approach_id": "old_ap"}}
            ],
            "clues": [
                {"id": "clue", "sources": [{"approach_id": "old_ap"}]}
            ],
            "tasks": [
                {
                    "id": "task",
                    "routes": [
                        {"id": "route", "steps": [{"approach_id": "old_ap"}]}
                    ],
                }
            ],
            "turns": [
                {
                    "number": 1,
                    "nodes": [
                        {
                            "id": "scene",
                            "approaches": [
                                {"id": "ap", "retry_of": {"approach_id": "old_ap"}}
                            ],
                        }
                    ],
                }
            ],
            "extra": {"nested": {"approach_id": "old_ap"}},
        }
    }
    assert find_unhandled_action_references(document, {"old_ap"}) == [
        "adventure.extra.nested.approach_id"
    ]


def _count(client, model):
    async def go():
        async with client.app.state.sessionmaker() as s:
            return await s.scalar(select(func.count()).select_from(model))

    return asyncio.run(go())


def _llm_calls(client):
    async def go():
        async with client.app.state.sessionmaker() as s:
            return list(await s.scalars(select(LlmCall).order_by(LlmCall.created_at)))

    return asyncio.run(go())


def _graph_edit_body(doc, text, *, source=None, request_id="req-api-1"):
    return {
        "source": source or {"kind": "preview", "document": doc},
        "node_id": SELECTED_SCENE_ID,
        "message": "Проверить связи",
        "graph_edit": {
            "mode": "analyze",
            "text": text,
            "request_id": request_id,
        },
    }


def test_graph_edit_analyze_api_is_llm_free_and_does_not_write(client, admin):
    doc = corvus_document()
    text = corvus_author_text(doc)
    llm = ScriptedLLM([])
    client.app.state.studio_llm = llm
    campaigns_before = _count(client, Campaign)
    projects_before = _count(client, AuthorProject)
    revisions_before = _count(client, ImportedAdventureDraftRevision)
    llm_before = len(_llm_calls(client))

    response = client.post(
        GRAPH_EDIT_URL,
        headers=admin,
        json=_graph_edit_body(doc, text, request_id="req-api-1"),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["node_id"] == SELECTED_SCENE_ID
    assert body["base_revision"] == 0
    assert "proposal" not in body
    assert "json_fix" not in body
    graph = body["graph_edit"]
    assert graph["request_id"] == "req-api-1"
    assert graph["status"] == "needs_clarification"
    assert graph["node_id"] == SELECTED_SCENE_ID
    assert graph["turn"] == 1
    assert graph["changes"] and graph["dependencies"] and graph["conflicts"]
    assert graph["questions"] is not None  # список вопросов контракта
    assert graph["issues"] is not None
    assert graph["operations"] == []
    assert graph["candidate_document"] is None

    assert llm.requests == []
    assert _llm_calls(client)[llm_before:] == []
    assert _count(client, Campaign) == campaigns_before
    assert _count(client, AuthorProject) == projects_before
    assert _count(client, ImportedAdventureDraftRevision) == revisions_before

    # Другой request_id не меняет отпечаток снимка; изменённый текст меняет.
    again = client.post(
        GRAPH_EDIT_URL,
        headers=admin,
        json=_graph_edit_body(doc, text, request_id="req-api-2"),
    )
    assert again.status_code == 200
    assert again.json()["graph_edit"]["snapshot"] == graph["snapshot"]
    changed = client.post(
        GRAPH_EDIT_URL,
        headers=admin,
        json=_graph_edit_body(
            doc,
            text.replace("Помочь Корвусу по совести", "Помочь Корвусу"),
            request_id="req-api-1",
        ),
    )
    assert changed.json()["graph_edit"]["snapshot"] != graph["snapshot"]


def test_graph_edit_request_shape_and_mutual_exclusion_are_422(client, admin):
    doc = corvus_document()
    text = corvus_author_text(doc)
    base = _graph_edit_body(doc, text)

    both = copy.deepcopy(base)
    both["json_fix"] = {"scope": "node", "text": _text(selected_node(doc))}
    assert client.post(GRAPH_EDIT_URL, headers=admin, json=both).status_code == 422

    missing_graph = copy.deepcopy(base)
    del missing_graph["graph_edit"]
    assert client.post(GRAPH_EDIT_URL, headers=admin, json=missing_graph).status_code == 422

    suggest = copy.deepcopy(base)
    suggest["graph_edit"]["mode"] = "suggest"
    assert client.post(GRAPH_EDIT_URL, headers=admin, json=suggest).status_code == 422

    manual = copy.deepcopy(base)
    manual["graph_edit"]["mode"] = "manual"
    assert client.post(GRAPH_EDIT_URL, headers=admin, json=manual).status_code == 422

    missing_request = copy.deepcopy(base)
    del missing_request["graph_edit"]["request_id"]
    assert client.post(GRAPH_EDIT_URL, headers=admin, json=missing_request).status_code == 422

    empty_text = copy.deepcopy(base)
    empty_text["graph_edit"]["text"] = ""
    assert client.post(GRAPH_EDIT_URL, headers=admin, json=empty_text).status_code == 422

    missing_message = copy.deepcopy(base)
    del missing_message["message"]
    assert client.post(GRAPH_EDIT_URL, headers=admin, json=missing_message).status_code == 422

    extra = copy.deepcopy(base)
    extra["graph_edit"]["unexpected"] = True
    assert client.post(GRAPH_EDIT_URL, headers=admin, json=extra).status_code == 422


def test_graph_edit_draft_and_project_sources_check_revision_and_do_not_write(client, admin):
    doc = corvus_document()
    text = corvus_author_text(doc)
    draft_id = str(uuid4())
    draft_url = f"/api/author/adventure-drafts/{draft_id}"
    saved = client.put(
        draft_url,
        headers=admin,
        json={"expected_revision": 0, "document": doc},
    )
    assert saved.status_code == 200, saved.text
    revisions_before = _count(client, ImportedAdventureDraftRevision)
    campaigns_before = _count(client, Campaign)

    # Черновик: устаревшая ревизия — 409; актуальная — 200 без новой ревизии.
    stale = client.post(
        GRAPH_EDIT_URL,
        headers=admin,
        json=_graph_edit_body(
            doc,
            text,
            source={"kind": "draft", "draft_id": draft_id, "base_revision": 2},
        ),
    )
    assert stale.status_code == 409
    ok = client.post(
        GRAPH_EDIT_URL,
        headers=admin,
        json=_graph_edit_body(
            doc,
            text,
            source={"kind": "draft", "draft_id": draft_id, "base_revision": 1},
        ),
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["base_revision"] == 1
    assert ok.json()["graph_edit"]["status"] == "needs_clarification"
    assert client.get(draft_url, headers=admin).json()["revision"] == 1
    assert _count(client, ImportedAdventureDraftRevision) == revisions_before

    # Проект: та же проверка ревизии и неизменность.
    promoted = client.post(
        f"{draft_url}/project",
        headers=admin,
        json={"expected_revision": 1},
    )
    assert promoted.status_code == 200, promoted.text
    project_id = promoted.json()["project_id"]
    campaigns_before = _count(client, Campaign)
    revisions_before = _count(client, ImportedAdventureDraftRevision)
    project_stale = client.post(
        GRAPH_EDIT_URL,
        headers=admin,
        json=_graph_edit_body(
            doc,
            text,
            source={"kind": "project", "project_id": project_id, "base_revision": 2},
        ),
    )
    assert project_stale.status_code == 409
    project_ok = client.post(
        GRAPH_EDIT_URL,
        headers=admin,
        json=_graph_edit_body(
            doc,
            text,
            source={"kind": "project", "project_id": project_id, "base_revision": 1},
        ),
    )
    assert project_ok.status_code == 200, project_ok.text
    assert project_ok.json()["graph_edit"]["status"] == "needs_clarification"
    assert client.get(draft_url, headers=admin).json()["revision"] == 1
    assert _count(client, ImportedAdventureDraftRevision) == revisions_before
    assert _count(client, Campaign) == campaigns_before
    assert _count(client, AuthorProject) == 1

    # Снимок учитывает область источника при одинаковых B/T/узле/ревизии.
    preview = client.post(GRAPH_EDIT_URL, headers=admin, json=_graph_edit_body(doc, text))
    assert preview.json()["graph_edit"]["snapshot"] != project_ok.json()["graph_edit"]["snapshot"]
    assert ok.json()["graph_edit"]["snapshot"] != preview.json()["graph_edit"]["snapshot"]


def test_analyze_conflicting_outcomes_and_duplicate_transition_keys_are_stable():
    doc = corvus_document()
    adventure = doc["adventure"]
    original = next(tr for tr in adventure["transitions"] if tr["id"] == "t1_accept_ok")
    duplicate = copy.deepcopy(original)
    duplicate["id"] = "t1_accept_ok_dup"
    duplicate["to_node_id"] = MIRROR_SCENE_ID
    adventure["transitions"].append(duplicate)
    text = corvus_author_text(doc)

    result = _analyze(doc, text)
    conflict = _conflicts_by_key(result)[
        (
            "conflicting_outcome",
            f"scene:{SELECTED_SCENE_ID}:trigger:{OLD_ACCEPT_ID}:success",
        )
    ]
    assert conflict["details"]["transition_ids"] == ["t1_accept_ok", "t1_accept_ok_dup"]
    assert conflict["details"]["target_node_ids"] == ["n2_end", MIRROR_SCENE_ID]
    assert conflict["action"] == "manual_review"
    assert conflict["allowed"]["outcomes"] == ["success"]

    reordered = copy.deepcopy(doc)
    reordered["adventure"]["transitions"] = list(
        reversed(reordered["adventure"]["transitions"])
    )
    again = _analyze(reordered, text)
    second = _conflicts_by_key(again)[
        (
            "conflicting_outcome",
            f"scene:{SELECTED_SCENE_ID}:trigger:{OLD_ACCEPT_ID}:success",
        )
    ]
    assert second["details"] == conflict["details"]
    assert {c["key"] for c in result["conflicts"]} == {c["key"] for c in again["conflicts"]}


def test_analyze_same_title_independent_scene_wrong_id_shows_both_ids_without_changes():
    doc = corvus_document()
    mirror_before = copy.deepcopy(
        next(
            node
            for turn in doc["adventure"]["turns"]
            for node in turn["nodes"]
            if node["id"] == MIRROR_SCENE_ID
        )
    )
    mirror = next(
        node
        for turn in doc["adventure"]["turns"]
        for node in turn["nodes"]
        if node["id"] == MIRROR_SCENE_ID
    )
    result = _analyze(doc, _text(mirror))
    assert result["status"] == "validation_failed"
    assert result["changes"] == [] and result["dependencies"] == []
    conflict = result["conflicts"][0]
    assert conflict["code"] == "node_id_mismatch"
    assert conflict["action"] == "use_selected_node_id"
    assert conflict["entity"] == {
        "selected_node_id": SELECTED_SCENE_ID,
        "proposed_node_id": MIRROR_SCENE_ID,
    }
    assert SELECTED_SCENE_ID in conflict["message"] and MIRROR_SCENE_ID in conflict["message"]
    assert (
        next(
            node
            for turn in doc["adventure"]["turns"]
            for node in turn["nodes"]
            if node["id"] == MIRROR_SCENE_ID
        )
        == mirror_before
    )


# ---------------------------------------------------------------------------
# PR 2: регрессии серверного ревью
# ---------------------------------------------------------------------------


def _mirror_node(doc):
    return next(
        node
        for turn in doc["adventure"]["turns"]
        for node in turn["nodes"]
        if node.get("id") == MIRROR_SCENE_ID
    )


def _duplicate_transition_id_doc(move_other_first):
    doc = corvus_document()
    transitions = doc["adventure"]["transitions"]
    true_incoming = next(
        tr
        for tr in transitions
        if tr["id"] == "t0"
        and tr["from_node_id"] == "n0"
        and tr["to_node_id"] == SELECTED_SCENE_ID
    )
    other = next(tr for tr in transitions if tr["id"] == "t2_unm")
    other["id"] = "t0"
    transitions.remove(true_incoming)
    transitions.remove(other)
    if move_other_first:
        transitions[0:0] = [other, true_incoming]
    else:
        transitions[0:0] = [true_incoming, other]
    return doc


def test_analyze_duplicate_transition_id_order_independent_and_keeps_incoming():
    results = []
    for other_first in (True, False):
        doc = _duplicate_transition_id_doc(other_first)
        result = _analyze(doc, corvus_author_text(doc))
        results.append(result)

        dup = _conflicts_by_key(result)[("ambiguous_duplicate", "transition:t0:duplicate")]
        assert dup["action"] == "manual_review"
        assert dup["details"]["category"] == "transition"
        assert dup["details"]["duplicate_ids"] == ["t0"]
        affected = dup["details"]["affected_records"]
        assert any(
            record["from_node_id"] == "n0"
            and record["to_node_id"] == SELECTED_SCENE_ID
            and record["direction"] == "incoming"
            for record in affected
        )
        assert len(dup["details"]["records"]) == 2

        incoming = [
            dep
            for dep in result["dependencies"]
            if dep["kind"] == "incoming_transition"
            and dep["details"].get("transition_id") == "t0"
            and dep["details"].get("from_node_id") == "n0"
        ]
        assert len(incoming) == 1
        assert incoming[0]["details"]["to_node_id"] == SELECTED_SCENE_ID
        assert incoming[0]["status"] == "unchanged"

        assert len({c["key"] for c in result["conflicts"]}) == len(result["conflicts"])
        assert len({d["key"] for d in result["dependencies"]}) == len(result["dependencies"])
        assert len({q["key"] for q in result["questions"]}) == len(result["questions"])
        assert len({i["key"] for i in result["issues"]}) == len(result["issues"])

    first, second = results
    assert {c["key"] for c in first["conflicts"]} == {c["key"] for c in second["conflicts"]}
    assert {d["key"] for d in first["dependencies"]} == {
        d["key"] for d in second["dependencies"]
    }
    assert {c["key"] for c in first["changes"]} == {c["key"] for c in second["changes"]}
    assert [
        dep["key"] for dep in first["dependencies"] if dep["kind"] == "incoming_transition"
    ] == [
        dep["key"] for dep in second["dependencies"] if dep["kind"] == "incoming_transition"
    ]


@pytest.mark.parametrize("reverse", [False, True])
def test_analyze_keeps_unrelated_transition_id_duplicates_as_baseline_issues(reverse):
    doc = corvus_document()
    transitions = doc["adventure"]["transitions"]
    next(t for t in transitions if t["id"] == "t2_unm")["id"] = "t2_ok"
    if reverse:
        transitions.reverse()
    node = copy.deepcopy(selected_node(doc))
    node["title"] = "Новый заголовок"
    result = _analyze(doc, _text(node))

    assert result["status"] == "analyzed"
    assert result["conflicts"] == [] and result["questions"] == []
    issues = [issue for issue in result["issues"] if "t2_ok" in issue["message"]]
    assert len(issues) == 1
    assert issues[0]["related"] is False and issues[0]["details"]["baseline"] is True


def test_analyze_same_title_distinct_scenes_keep_their_own_incoming_edges():
    doc = corvus_document()
    selected_result = _analyze(doc, corvus_author_text(doc))
    selected_incoming = [
        dep for dep in selected_result["dependencies"] if dep["kind"] == "incoming_transition"
    ]
    assert [
        (
            dep["details"]["transition_id"],
            dep["details"]["from_node_id"],
            dep["details"]["to_node_id"],
        )
        for dep in selected_incoming
    ] == [("t0", "n0", SELECTED_SCENE_ID)]

    mirror = copy.deepcopy(_mirror_node(doc))
    mirror["title"] = "Условия Корвуса (правка)"
    mirror_result = _analyze(doc, _text(mirror), node_id=MIRROR_SCENE_ID)
    mirror_incoming = [
        dep for dep in mirror_result["dependencies"] if dep["kind"] == "incoming_transition"
    ]
    assert {dep["details"]["transition_id"] for dep in mirror_incoming} == {
        "t1_accept_fail",
        "t1_probe_fail",
        "t1_fb_fail",
        "t1_unm",
    }
    assert all(dep["details"]["to_node_id"] == MIRROR_SCENE_ID for dep in mirror_incoming)
    assert "t0" not in {dep["details"]["transition_id"] for dep in mirror_incoming}


def test_analyze_validator_comparison_uses_stable_identity_false_positive_probe():
    doc = corvus_document()
    node_b = selected_node(doc)
    node_b["approaches"][0]["location_ids"] = ["missing"]
    assert validate_adventure(doc)

    swapped = copy.deepcopy(node_b)
    swapped["approaches"] = list(reversed(swapped["approaches"]))
    result = _analyze(doc, _text(swapped))

    assert not any(
        issue["code"] == "validation" and issue["related"] for issue in result["issues"]
    )
    assert result["status"] == "analyzed", result["issues"]
    baseline = [
        issue
        for issue in result["issues"]
        if issue["code"] == "validation" and issue["details"].get("baseline")
    ]
    assert baseline and baseline[0]["path"].endswith("approaches[0].location_ids[0]")


def test_analyze_validator_comparison_uses_stable_identity_false_negative_probe():
    doc = corvus_document()
    node_b = selected_node(doc)
    node_b["approaches"][0]["location_ids"] = ["missing"]
    assert node_b["approaches"][0]["id"] == OLD_ACCEPT_ID

    moved = copy.deepcopy(node_b)
    fixed_accept = moved["approaches"][0]
    fixed_accept["location_ids"] = ["loc_a"]
    moved["approaches"] = [copy.deepcopy(moved["approaches"][1]), fixed_accept]
    moved["approaches"][0]["location_ids"] = ["missing"]
    assert moved["approaches"][0]["id"] == OLD_PROBE_ID

    result = _analyze(doc, _text(moved))
    related = [
        issue
        for issue in result["issues"]
        if issue["code"] == "validation" and issue["related"]
    ]
    assert result["status"] == "validation_failed", result["issues"]
    assert len(related) == 1
    assert related[0]["path"] == "adventure.turns[1].nodes[0].approaches[0].location_ids[0]"
    assert "missing" in related[0]["message"]


def test_analyze_validator_effect_identity_is_stable_under_reordering():
    doc = corvus_document()
    node = selected_node(doc)
    accept = next(ap for ap in node["approaches"] if ap["id"] == OLD_ACCEPT_ID)
    accept["on_success"] = [
        {"kind": "give_item", "target_id": "item_1"},
        {"kind": "give_item", "target_id": "missing_item"},
    ]
    assert validate_adventure(doc)

    author_node = copy.deepcopy(node)
    author_accept = next(
        ap for ap in author_node["approaches"] if ap["id"] == OLD_ACCEPT_ID
    )
    author_accept["on_success"] = list(reversed(author_accept["on_success"]))
    result = _analyze(doc, _text(author_node))

    baseline = [
        issue
        for issue in result["issues"]
        if issue["code"] == "validation" and issue["details"].get("baseline")
    ]
    related = [
        issue
        for issue in result["issues"]
        if issue["code"] == "validation" and issue["related"]
    ]
    assert related == []
    assert result["status"] == "analyzed", result["issues"]
    assert len(baseline) == 1
    assert baseline[0]["path"].endswith("approaches[0].on_success[1].target_id")
    assert "missing_item" in baseline[0]["message"]


def test_analyze_validator_effect_identity_reports_changed_target_as_new():
    doc = corvus_document()
    node = selected_node(doc)
    accept = next(ap for ap in node["approaches"] if ap["id"] == OLD_ACCEPT_ID)
    accept["on_success"] = [
        {"kind": "give_item", "target_id": "item_1"},
        {"kind": "give_item", "target_id": "missing_item"},
    ]
    assert validate_adventure(doc)

    author_node = copy.deepcopy(node)
    author_accept = next(
        ap for ap in author_node["approaches"] if ap["id"] == OLD_ACCEPT_ID
    )
    author_accept["on_success"] = [
        {"kind": "give_item", "target_id": "item_1"},
        {"kind": "give_item", "target_id": "missing_item_new"},
    ]
    result = _analyze(doc, _text(author_node))

    baseline = [
        issue
        for issue in result["issues"]
        if issue["code"] == "validation" and issue["details"].get("baseline")
    ]
    related = [
        issue
        for issue in result["issues"]
        if issue["code"] == "validation" and issue["related"]
    ]
    assert result["status"] == "validation_failed", result["issues"]
    assert len(baseline) == 1 and "missing_item" in baseline[0]["message"]
    assert len(related) == 1
    assert related[0]["path"].endswith("approaches[0].on_success[1].target_id")
    assert "missing_item_new" in related[0]["message"]


def test_analyze_validator_effect_identity_preserves_multiset_and_distinct_defects():
    doc = corvus_document()
    node = selected_node(doc)
    accept = next(ap for ap in node["approaches"] if ap["id"] == OLD_ACCEPT_ID)
    accept["on_success"] = [
        {"kind": "give_item", "target_id": "missing_item"},
        {"kind": "give_item", "target_id": "missing_item"},
        {"kind": "change_npc_attitude", "target_id": "missing_npc", "delta": -1},
    ]
    baseline_issues = validate_adventure(doc)
    assert len(baseline_issues) == 3

    reordered_node = copy.deepcopy(node)
    reordered_accept = next(
        ap for ap in reordered_node["approaches"] if ap["id"] == OLD_ACCEPT_ID
    )
    reordered_accept["on_success"] = list(reversed(reordered_accept["on_success"]))
    reordered = _analyze(doc, _text(reordered_node))
    baseline = [
        issue
        for issue in reordered["issues"]
        if issue["code"] == "validation" and issue["details"].get("baseline")
    ]
    related = [
        issue
        for issue in reordered["issues"]
        if issue["code"] == "validation" and issue["related"]
    ]
    assert related == []
    assert reordered["status"] == "analyzed", reordered["issues"]
    assert {issue["path"] for issue in baseline} == {
        "adventure.turns[1].nodes[0].approaches[0].on_success[0].target_id",
        "adventure.turns[1].nodes[0].approaches[0].on_success[1].target_id",
        "adventure.turns[1].nodes[0].approaches[0].on_success[2].target_id",
    }

    duplicated_node = copy.deepcopy(node)
    duplicated_accept = next(
        ap for ap in duplicated_node["approaches"] if ap["id"] == OLD_ACCEPT_ID
    )
    duplicated_accept["on_success"].append(
        {"kind": "give_item", "target_id": "missing_item"}
    )
    duplicated = _analyze(doc, _text(duplicated_node))
    duplicated_baseline = [
        issue
        for issue in duplicated["issues"]
        if issue["code"] == "validation" and issue["details"].get("baseline")
    ]
    duplicated_related = [
        issue
        for issue in duplicated["issues"]
        if issue["code"] == "validation" and issue["related"]
    ]
    assert duplicated["status"] == "validation_failed", duplicated["issues"]
    assert len(duplicated_baseline) == 3
    assert len(duplicated_related) == 1
    assert duplicated_related[0]["path"].endswith(
        "approaches[0].on_success[3].target_id"
    )
    assert "missing_item" in duplicated_related[0]["message"]


def test_analyze_reports_removed_retry_of_from_surviving_approach():
    doc = corvus_document()
    mirror = copy.deepcopy(_mirror_node(doc))
    approach = next(ap for ap in mirror["approaches"] if ap["id"] == "ap_retry")
    approach.pop("retry_of")

    result = _analyze(doc, _text(mirror), node_id=MIRROR_SCENE_ID)

    key = f"retry:{MIRROR_SCENE_ID}:ap_retry->{SELECTED_SCENE_ID}:{OLD_ACCEPT_ID}"
    assert result["status"] == "needs_clarification"
    conflict = _conflicts_by_key(result)[("retry_reference_removed", key)]
    assert conflict["action"] == "manual_review"
    assert conflict["details"]["source_approach_id"] == OLD_ACCEPT_ID
    dep = _deps_by_key(result)[key]
    assert dep["kind"] == "retry_reference"
    assert dep["status"] == "missing"
    assert any(
        change["kind"] == "approach_changed"
        and change["approach_id"] == "ap_retry"
        and "retry_of" in change["fields"]
        for change in result["changes"]
    )


def test_analyze_reports_added_and_changed_retry_references():
    base = corvus_document()
    without_retry = copy.deepcopy(base)
    mirror_without = _mirror_node(without_retry)
    approach = next(ap for ap in mirror_without["approaches"] if ap["id"] == "ap_retry")
    approach.pop("retry_of")

    added = _analyze(without_retry, _text(_mirror_node(base)), node_id=MIRROR_SCENE_ID)
    added_key = f"retry:{MIRROR_SCENE_ID}:ap_retry->{SELECTED_SCENE_ID}:{OLD_ACCEPT_ID}"
    assert added_key in _deps_by_key(added)
    assert _deps_by_key(added)[added_key]["status"] == "added"
    assert not any(
        conflict["code"].startswith("retry_") for conflict in added["conflicts"]
    )

    changed_mirror = copy.deepcopy(_mirror_node(base))
    changed_approach = next(
        ap for ap in changed_mirror["approaches"] if ap["id"] == "ap_retry"
    )
    changed_approach["retry_of"] = {
        "node_id": SELECTED_SCENE_ID,
        "approach_id": OLD_PROBE_ID,
    }
    changed = _analyze(base, _text(changed_mirror), node_id=MIRROR_SCENE_ID)
    old_key = added_key
    new_key = f"retry:{MIRROR_SCENE_ID}:ap_retry->{SELECTED_SCENE_ID}:{OLD_PROBE_ID}"
    deps = _deps_by_key(changed)
    assert deps[old_key]["status"] == "missing"
    assert new_key in deps
    assert any(conflict["code"] == "retry_reference_changed" for conflict in changed["conflicts"])
    assert any(
        conflict["key"].startswith(f"retry:{MIRROR_SCENE_ID}:ap_retry")
        for conflict in changed["conflicts"]
        if conflict["code"] == "retry_reference_changed"
    )


def _reachability_document():
    return {
        "adventure": {
            "turns": [
                {"number": 0, "nodes": [{"id": "op", "kind": "opening"}]},
                {
                    "number": 1,
                    "nodes": [
                        {
                            "id": "s",
                            "kind": "scene",
                            "approaches": [
                                {
                                    "id": "a",
                                    "check": {"trait": "int", "difficulty": 10},
                                    "on_success": [],
                                    "on_failure": [],
                                }
                            ],
                            "fallback": {
                                "check": {"trait": "dex", "difficulty": 10},
                                "on_success": [],
                                "on_failure": [],
                            },
                            "unmatched": {"on_failure": []},
                        }
                    ],
                },
                {
                    "number": 2,
                    "nodes": [
                        {"id": "end_good", "kind": "ending"},
                        {"id": "end_fail", "kind": "ending"},
                        {"id": "end_fb", "kind": "ending"},
                        {"id": "end_unm", "kind": "ending"},
                    ],
                },
            ],
            "transitions": [
                {"id": "tr_ready", "from_node_id": "op", "to_node_id": "s", "trigger": {"kind": "ready"}},
                {
                    "id": "tr_good",
                    "from_node_id": "s",
                    "to_node_id": "end_good",
                    "trigger": {"kind": "approach", "approach_id": "a", "outcome": "success"},
                },
                {
                    "id": "tr_fail",
                    "from_node_id": "s",
                    "to_node_id": "end_fail",
                    "trigger": {"kind": "approach", "approach_id": "a", "outcome": "failure"},
                },
                {
                    "id": "tr_fb",
                    "from_node_id": "s",
                    "to_node_id": "end_fb",
                    "trigger": {"kind": "approach", "approach_id": "$improvised", "outcome": "success"},
                },
                {
                    "id": "tr_unm",
                    "from_node_id": "s",
                    "to_node_id": "end_unm",
                    "trigger": {"kind": "approach", "approach_id": "$unmatched", "outcome": "failure"},
                },
            ],
        }
    }


def test_structural_reachability_uses_resolvable_triggers_per_snapshot():
    doc = _reachability_document()
    assert GraphIndex(doc).structural_reachable_nodes() == {
        "op",
        "s",
        "end_good",
        "end_fail",
        "end_fb",
        "end_unm",
    }

    no_fallback = copy.deepcopy(doc)
    no_fallback["adventure"]["turns"][1]["nodes"][0].pop("fallback")
    reachable = GraphIndex(no_fallback).structural_reachable_nodes()
    assert "end_fb" not in reachable
    assert {"end_good", "end_fail", "end_unm"} <= reachable

    no_unmatched = copy.deepcopy(doc)
    no_unmatched["adventure"]["turns"][1]["nodes"][0].pop("unmatched")
    reachable = GraphIndex(no_unmatched).structural_reachable_nodes()
    assert "end_unm" not in reachable
    assert {"end_good", "end_fail", "end_fb"} <= reachable

    no_approach = copy.deepcopy(doc)
    no_approach["adventure"]["turns"][1]["nodes"][0]["approaches"] = []
    reachable = GraphIndex(no_approach).structural_reachable_nodes()
    assert {"end_good", "end_fail"} & reachable == set()
    assert "end_fb" in reachable and "end_unm" in reachable

    no_check = copy.deepcopy(doc)
    no_check["adventure"]["turns"][1]["nodes"][0]["approaches"][0]["check"] = None
    reachable = GraphIndex(no_check).structural_reachable_nodes()
    assert "end_good" in reachable
    assert "end_fail" not in reachable


@pytest.mark.parametrize("invalid_ready", [False, True])
def test_analyze_corvus_replacement_reports_lost_structural_path_to_n2_end(invalid_ready):
    doc = corvus_document()
    if invalid_ready:
        transition = next(t for t in doc["adventure"]["transitions"] if t["id"] == "t1_accept_ok")
        transition["trigger"] = {"kind": "ready"}
    result = _analyze(doc, corvus_author_text(doc))
    deps = _deps_by_key(result)
    ending_dep = deps["reachability:ending:n2_end"]
    assert ending_dep["status"] == "changed"
    assert ending_dep["details"]["reachable_before"] is True
    assert ending_dep["details"]["reachable_after"] is False
    assert ending_dep["details"]["structural"] is True
    conflict = _conflicts_by_key(result)[
        ("structural_reachability_lost", "reachability:ending:n2_end")
    ]
    assert conflict["action"] == "manual_review"
    assert conflict["details"]["reachable_before"] is True
    assert conflict["details"]["reachable_after"] is False
    assert deps["reachability:ending:n3_end"]["details"]["reachable_after"] is True
    assert deps["transition:t1_accept_ok"]["status"] == "missing"
    assert deps["transition:t1_probe_ok"]["status"] == "missing"
    assert deps["transition:t1_fb_ok"]["status"] == "missing"


def test_analyze_corvus_replacement_with_alternate_valid_path_keeps_n2_end_reachable():
    doc = corvus_document()
    node = copy.deepcopy(selected_node(doc))
    node["approaches"] = [
        ap for ap in node["approaches"] if ap["id"] == OLD_PROBE_ID
    ]
    result = _analyze(doc, _text(node))
    deps = _deps_by_key(result)
    assert deps["reachability:ending:n2_end"]["details"]["reachable_before"] is True
    assert deps["reachability:ending:n2_end"]["details"]["reachable_after"] is True
    assert (
        "structural_reachability_lost",
        "reachability:ending:n2_end",
    ) not in _conflicts_by_key(result)
    assert _conflicts_by_key(result)[
        (
            "transition_missing_action",
            f"scene:{SELECTED_SCENE_ID}:transition:t1_accept_ok:{OLD_ACCEPT_ID}",
        )
    ]


def _doc_with_duplicate_references():
    doc = corvus_document()
    adventure = doc["adventure"]
    source = adventure["clues"][0]["sources"][0]
    adventure["clues"][0]["sources"] = [source, copy.deepcopy(source)]
    step = adventure["tasks"][0]["routes"][0]["steps"][0]
    adventure["tasks"][0]["routes"][0]["steps"] = [step, copy.deepcopy(step)]
    return doc


def test_analyze_valid_untouched_duplicate_sources_and_steps_are_grouped_without_blocking():
    doc = _doc_with_duplicate_references()
    assert validate_adventure(doc) == []

    node = copy.deepcopy(selected_node(doc))
    node["title"] = "Новое название"
    result = _analyze(doc, _text(node))

    assert result["status"] == "analyzed", result["conflicts"]
    assert result["conflicts"] == []
    deps = _deps_by_key(result)
    clue_dep = deps[f"clue:{CLUE_ID}:source:{SELECTED_SCENE_ID}:{OLD_PROBE_ID}"]
    assert clue_dep["details"]["occurrences_before"] == 2
    assert clue_dep["details"]["occurrences_after"] == 2
    assert len(clue_dep["details"]["source_paths"]) == 2
    step_dep = deps[f"task:t_1:route:r_1:step:{SELECTED_SCENE_ID}:{OLD_ACCEPT_ID}"]
    assert step_dep["details"]["occurrences_before"] == 2
    assert step_dep["details"]["occurrences_after"] == 2
    assert len(step_dep["details"]["step_paths"]) == 2


def test_analyze_invalidated_duplicate_references_are_grouped_and_keys_unique():
    doc = _doc_with_duplicate_references()
    result = _analyze(doc, corvus_author_text(doc))

    assert result["status"] == "needs_clarification"
    codes = [conflict["code"] for conflict in result["conflicts"]]
    assert "duplicate_clue_source" not in codes
    assert "duplicate_route_step" not in codes
    clue_conflicts = [
        c for c in result["conflicts"] if c["code"] == "clue_source_missing_action"
    ]
    assert len(clue_conflicts) == 1
    clue_conflict = clue_conflicts[0]
    assert clue_conflict["key"] == (
        f"clue:{CLUE_ID}:source:{SELECTED_SCENE_ID}:{OLD_PROBE_ID}"
    )
    assert clue_conflict["details"]["occurrences"] == 2
    assert clue_conflict["details"]["grouped_scope"] is True
    assert len(clue_conflict["details"]["source_paths"]) == 2

    route_conflicts = [
        c for c in result["conflicts"] if c["code"] == "route_step_missing_action"
    ]
    assert len(route_conflicts) == 1
    route_conflict = route_conflicts[0]
    assert route_conflict["key"] == (
        f"task:t_1:route:r_1:step:{SELECTED_SCENE_ID}:{OLD_ACCEPT_ID}"
    )
    assert route_conflict["details"]["occurrences"] == 2
    assert route_conflict["details"]["grouped_scope"] is True
    assert len(route_conflict["details"]["step_paths"]) == 2

    conflict_keys = [c["key"] for c in result["conflicts"]]
    assert len(conflict_keys) == len(set(conflict_keys))
    question_keys = [q["key"] for q in result["questions"]]
    assert len(question_keys) == len(set(question_keys))
    assert set(question_keys) == set(conflict_keys)
    dep_keys = [d["key"] for d in result["dependencies"]]
    assert len(dep_keys) == len(set(dep_keys))
    issue_keys = [i["key"] for i in result["issues"]]
    assert len(issue_keys) == len(set(issue_keys))

    clue_dep = _deps_by_key(result)[clue_conflict["key"]]
    assert clue_dep["details"]["occurrences_after"] == 2
    assert clue_dep["details"]["occurrences_before"] == 2
    route_dep = _deps_by_key(result)[route_conflict["key"]]
    assert route_dep["details"]["occurrences_after"] == 2


def _probe_with_reveal(doc, copies=1):
    node = copy.deepcopy(selected_node(doc))
    probe = next(ap for ap in node["approaches"] if ap["id"] == OLD_PROBE_ID)
    reveal = copy.deepcopy(probe["on_success"][0])
    for _ in range(copies):
        probe["on_success"].append(copy.deepcopy(reveal))
    return node


def test_analyze_duplicate_reveal_effects_are_counted_between_b_and_a():
    base = corvus_document()
    duplicate_doc = copy.deepcopy(base)
    selected = selected_node(duplicate_doc)
    probe = next(ap for ap in selected["approaches"] if ap["id"] == OLD_PROBE_ID)
    probe["on_success"].append(copy.deepcopy(probe["on_success"][0]))

    text_node = copy.deepcopy(selected_node(duplicate_doc))
    text_node["title"] = "Новое название"
    result = _analyze(duplicate_doc, _text(text_node))
    deps = _deps_by_key(result)
    base_key = f"clue:{CLUE_ID}:effect:{SELECTED_SCENE_ID}:{OLD_PROBE_ID}:success"
    second_key = f"{base_key}:2"
    assert base_key in deps and second_key in deps
    assert deps[base_key]["details"]["occurrences_before"] == 2
    assert deps[base_key]["details"]["occurrences_after"] == 2
    assert deps[base_key]["details"]["occurrence"] == 1
    assert deps[second_key]["details"]["occurrence"] == 2
    assert result["status"] == "analyzed"

    added = _analyze(base, _text(_probe_with_reveal(base, copies=1)))
    added_deps = _deps_by_key(added)
    assert added_deps[base_key]["details"]["occurrences_before"] == 1
    assert added_deps[base_key]["details"]["occurrences_after"] == 2
    assert added_deps[second_key]["status"] == "added"
    assert added_deps[base_key]["key"] != added_deps[second_key]["key"]
    assert len({d["key"] for d in added["dependencies"]}) == len(added["dependencies"])

    removed = _analyze(duplicate_doc, _text(selected_node(base)))
    removed_deps = _deps_by_key(removed)
    assert removed_deps[base_key]["details"]["occurrences_before"] == 2
    assert removed_deps[base_key]["details"]["occurrences_after"] == 1
    assert removed_deps[second_key]["status"] == "missing"


def _post_graph_payload(client, admin, payload):
    body = json.dumps(payload, ensure_ascii=True).encode("ascii")
    return client.post(
        GRAPH_EDIT_URL,
        headers={**admin, "Content-Type": "application/json"},
        content=body,
    )


def test_graph_edit_api_rejects_surrogate_request_id_without_echo_or_500(client, admin):
    doc = corvus_document()
    text = corvus_author_text(doc)
    payload = _graph_edit_body(doc, text, request_id="\ud800")
    response = _post_graph_payload(client, admin, payload)

    assert response.status_code == 422, response.text
    assert "\ud800" not in response.text
    assert "ud800" not in response.text.lower()
    assert all(not (0xD800 <= ord(ch) <= 0xDFFF) for ch in response.text)


def _set_surrogate_approach_id(doc):
    selected_node(doc)["approaches"][0]["id"] = "\ud800"


def _set_surrogate_nested_value(doc):
    selected_node(doc)["approaches"][0]["title"] = "\ud800"


def _set_surrogate_nested_key(doc):
    doc["adventure"]["transitions"][0]["\ud800"] = "value"


@pytest.mark.parametrize(
    "mutate",
    [
        _set_surrogate_approach_id,
        _set_surrogate_nested_value,
        _set_surrogate_nested_key,
    ],
)
def test_analyze_rejects_lone_surrogates_in_working_document_before_identifiers(mutate):
    doc = corvus_document()
    mutate(doc)

    result = _analyze(doc, corvus_author_text(corvus_document()))

    encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
    assert b"ud800" not in encoded.lower()
    assert result["status"] == "scope_conflict"
    assert result["changes"] == [] and result["dependencies"] == []
    assert len(result["conflicts"]) == 1
    conflict = result["conflicts"][0]
    assert conflict["code"] == "source_unreliable"
    assert conflict["key"] == "source:unreliable"
    assert "\\ud800" not in conflict["message"].lower()
    assert all(not (0xD800 <= ord(char) <= 0xDFFF) for char in result["snapshot"])


def test_graph_edit_api_rejects_surrogate_in_working_document_without_echo_or_500(
    client, admin
):
    doc = corvus_document()
    _set_surrogate_approach_id(doc)
    payload = _graph_edit_body(doc, corvus_author_text(corvus_document()))
    response = _post_graph_payload(client, admin, payload)

    assert response.status_code in (200, 422), response.text
    assert response.status_code != 500
    assert all(not (0xD800 <= ord(char) <= 0xDFFF) for char in response.text)
    assert "ud800" not in response.text.lower()
    if response.status_code == 200:
        graph = response.json()["graph_edit"]
        assert graph["status"] == "scope_conflict"
        assert graph["conflicts"][0]["code"] == "source_unreliable"
        assert graph["changes"] == [] and graph["dependencies"] == []


def test_graph_edit_api_escaped_duplicate_surrogate_key_is_safe_contract_failure(
    client, admin
):
    doc = corvus_document()
    text = '{"id":"scene_corvus_contract","kind":"scene","\\ud800":1,"\\ud800":2}'
    payload = _graph_edit_body(doc, text)
    response = _post_graph_payload(client, admin, payload)

    assert response.status_code == 200, response.text
    assert all(not (0xD800 <= ord(ch) <= 0xDFFF) for ch in response.text)
    graph = response.json()["graph_edit"]
    assert graph["status"] == "validation_failed"
    assert graph["conflicts"] == []
    assert graph["issues"]
    assert graph["issues"][0]["code"] == "text_lone_surrogate"
    assert "\ud800" not in graph["issues"][0]["message"]
    assert "\ud800" not in graph["issues"][0]["key"]


def test_parse_node_text_rejects_lone_surrogate_in_discarded_duplicate_keys():
    text = '{"id":"scene_corvus_contract","kind":"scene","x":{"\\ud800":1,"\\ud800":2},"x":{}}'
    value, issues = parse_node_text(text)

    assert value is None
    assert [issue["code"] for issue in issues] == ["text_lone_surrogate"]
    assert all(not (0xD800 <= ord(ch) <= 0xDFFF) for ch in json.dumps(issues, ensure_ascii=False))


def test_graph_edit_api_discarded_duplicate_surrogate_key_is_safe(client, admin):
    doc = corvus_document()
    text = '{"id":"scene_corvus_contract","kind":"scene","x":{"\\ud800":1,"\\ud800":2},"x":{}}'
    payload = _graph_edit_body(doc, text)
    response = _post_graph_payload(client, admin, payload)

    assert response.status_code == 200, response.text
    assert all(not (0xD800 <= ord(ch) <= 0xDFFF) for ch in response.text)
    graph = response.json()["graph_edit"]
    assert graph["status"] == "validation_failed"
    assert graph["conflicts"] == []
    assert graph["issues"][0]["code"] == "text_lone_surrogate"


def test_parse_node_text_invariant_for_nonretained_surrogate_and_healthy_unicode():
    cases = [
        '{"id":"n1","x":{"\\ud800":1,"\\ud800":2},"x":{}}',
        '{"id":"n1","x":{"\\ud800":1},"x":{}}',
        '{"id":"n1","x":["ok",{"\\udfff":1}],"x":[]}',
        '{"id":"n1","dup":1,"dup":2,"x":{"\\ud800":1,"\\ud800":2},"x":{}}',
    ]
    for raw in cases:
        value, issues = parse_node_text(raw)
        assert value is None
        assert [issue["code"] for issue in issues] == ["text_lone_surrogate"]
        encoded = json.dumps(issues, ensure_ascii=False).encode("utf-8")
        assert len(encoded) < 512

    healthy = '{"id":"n1","ключ":"🔑","ключ":"🔒"}'
    parsed_healthy, dup_issues = parse_node_text(healthy)
    assert parsed_healthy == {"id": "n1", "ключ": "🔒"}
    assert [issue["code"] for issue in dup_issues] == ["text_duplicate_keys"]
    assert dup_issues[0]["details"]["duplicate_keys"] == ["ключ"]
    json.dumps(dup_issues, ensure_ascii=False).encode("utf-8")


def test_analyze_250_approaches_response_is_bounded_deduplicated_and_deterministic(monkeypatch):
    import hashlib

    sha256 = hashlib.sha256
    group_bytes = 0

    def count_group_bytes(data=b"", **kwargs):
        nonlocal group_bytes
        if data.startswith(b'{"actions":'):
            group_bytes += len(data)
        return sha256(data, **kwargs)

    monkeypatch.setattr(hashlib, "sha256", count_group_bytes)
    doc = corvus_document()
    node = corvus_author_node(doc)
    for index in range(250):
        node["approaches"].append(
            {
                "id": f"synth_{index:03d}",
                "title": f"Синтетический способ {index}",
                "description": "Проверка размера ответа.",
                "location_ids": ["loc_a"],
                "requires": {"mode": "all", "predicates": []},
                "check": {"trait": "int", "difficulty": 11},
                "on_success": [],
                "on_failure": [],
            }
        )
    text = _text(node)
    result = _analyze(doc, text)
    again = _analyze(doc, text)
    assert result == again

    option_groups = result["option_groups"]
    assert option_groups
    for conflict in result["conflicts"]:
        assert "actions" not in conflict["allowed"]
        assert "targets" not in conflict["allowed"]
        if conflict["option_group"] is not None:
            assert conflict["option_group"] in option_groups
    for question in result["questions"]:
        assert "actions" not in question["allowed"]
        assert "targets" not in question["allowed"]
        if question["option_group"] is not None:
            assert question["option_group"] in option_groups

    referenced = {
        c["option_group"] for c in result["conflicts"] if c["option_group"] is not None
    } | {
        q["option_group"] for q in result["questions"] if q["option_group"] is not None
    }
    assert referenced == set(option_groups)

    missing = next(
        conflict
        for conflict in result["conflicts"]
        if conflict["code"] == "missing_transition"
        and conflict["entity"]["approach_id"] == f"synth_{0:03d}"
        and conflict["entity"]["outcome"] == "success"
    )
    group = option_groups[missing["option_group"]]
    action_pairs = {(a["node_id"], a["approach_id"]) for a in group["actions"]}
    assert len(group["actions"]) == 253  # 252 способа сцены + $unmatched
    assert (SELECTED_SCENE_ID, f"synth_{0:03d}") in action_pairs
    assert (SELECTED_SCENE_ID, NEW_HELP_ID) in action_pairs
    assert {t["node_id"] for t in group["targets"]} == {"n2_end", MIRROR_SCENE_ID}
    assert missing["allowed"]["outcomes"] == ["success"]
    assert sum(len(g["actions"]) for g in option_groups.values()) < 5000
    assert sum(len(g["targets"]) for g in option_groups.values()) < 100
    group_wire_bytes = sum(len(json.dumps(group, ensure_ascii=True)) for group in option_groups.values())
    # Two analyses may build a few equivalent lists, not one group hash per conflict.
    assert 0 < group_bytes < 6 * group_wire_bytes

    encoded = json.dumps(
        result, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    assert len(encoded) < 1_000_000, len(encoded)


def test_graph_edit_analyze_api_offloads_sync_analysis_from_event_loop(client, admin, monkeypatch):
    import asyncio

    import app.api.authoring as authoring_api

    original = authoring_api.analyze_graph_edit
    seen_event_loop: list[bool] = []

    def wrapped(*args, **kwargs):
        try:
            asyncio.get_running_loop()
            seen_event_loop.append(True)
        except RuntimeError:
            seen_event_loop.append(False)
        return original(*args, **kwargs)

    monkeypatch.setattr(authoring_api, "analyze_graph_edit", wrapped)
    doc = corvus_document()
    response = client.post(
        GRAPH_EDIT_URL,
        headers=admin,
        json=_graph_edit_body(doc, corvus_author_text(doc), request_id="req-thread"),
    )
    assert response.status_code == 200, response.text
    assert seen_event_loop == [False]


def test_graph_edit_denies_cross_user_project_and_draft_snapshot_mixing(client, root, admin):
    from tests.conftest import login

    def create_account(name: str, role: str):
        response = client.post(
            "/api/admin/users",
            headers=root,
            json={"name": name, "password": "secret2", "platform_role": role},
        )
        assert response.status_code == 201, response.text
        return login(client, name, "secret2")

    other_admin = create_account("Other graph admin", "admin")
    player = create_account("Graph player", "player")
    doc = corvus_document()
    text = corvus_author_text(doc)

    # First admin creates a draft, keeps one draft unpromoted, and promotes another to a project.
    draft_id = str(uuid4())
    saved_draft = client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        headers=admin,
        json={"expected_revision": 0, "document": doc},
    )
    assert saved_draft.status_code == 200, saved_draft.text

    proj_draft_id = str(uuid4())
    saved_for_proj = client.put(
        f"/api/author/adventure-drafts/{proj_draft_id}",
        headers=admin,
        json={"expected_revision": 0, "document": doc},
    )
    assert saved_for_proj.status_code == 200, saved_for_proj.text
    promoted = client.post(
        f"/api/author/adventure-drafts/{proj_draft_id}/project",
        headers=admin,
        json={"expected_revision": saved_for_proj.json()["revision"]},
    )
    assert promoted.status_code == 200, promoted.text
    project_id = promoted.json()["project_id"]

    # Original owner analyzes first to obtain a real snapshot; then second admin tries both analyze
    # and manual replay using that real snapshot / tampered document.
    owner_project = client.post(
        GRAPH_EDIT_URL,
        headers=admin,
        json={
            "source": {"kind": "project", "project_id": project_id, "base_revision": 1, "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Проверка владельца",
            "history": [],
            "graph_edit": {"mode": "analyze", "text": text, "request_id": "owner-proj-1"},
        },
    )
    assert owner_project.status_code == 200, owner_project.text
    owner_snapshot = owner_project.json()["graph_edit"]["snapshot"]
    assert owner_snapshot

    tampered_doc = copy.deepcopy(doc)
    tampered_doc["adventure"]["title"] = "Подменённый снимок чужого проекта"

    # Second admin cannot analyze or run manual check against first admin's project or draft (404, no snapshot).
    for source in [
        {"kind": "project", "project_id": project_id, "base_revision": 1, "document": tampered_doc},
        {"kind": "draft", "draft_id": draft_id, "base_revision": 1, "document": tampered_doc},
    ]:
        for graph_edit in [
            {"mode": "analyze", "text": text, "request_id": f"cross-{uuid4()}"},
            {
                "mode": "manual",
                "text": text,
                "request_id": f"cross-m-{uuid4()}",
                "expected_snapshot": owner_snapshot,
                "decisions": [],
            },
        ]:
            resp = client.post(
                GRAPH_EDIT_URL,
                headers=other_admin,
                json={
                    "source": source,
                    "node_id": SELECTED_SCENE_ID,
                    "message": "Проверка доступа",
                    "history": [],
                    "graph_edit": graph_edit,
                },
            )
            assert resp.status_code == 404, resp.text
            assert "graph_edit" not in resp.json()

    # Non-admin user receives 403 even on preview or project source.
    for source in [
        {"kind": "preview", "document": doc},
        {"kind": "project", "project_id": project_id, "base_revision": 1, "document": doc},
    ]:
        resp = client.post(
            GRAPH_EDIT_URL,
            headers=player,
            json={
                "source": source,
                "node_id": SELECTED_SCENE_ID,
                "message": "Проверка доступа",
                "history": [],
                "graph_edit": {"mode": "analyze", "text": text, "request_id": f"player-{uuid4()}"},
            },
        )
        assert resp.status_code == 403, resp.text
        assert "graph_edit" not in resp.json()

    owner_draft = client.post(
        GRAPH_EDIT_URL,
        headers=admin,
        json={
            "source": {"kind": "draft", "draft_id": draft_id, "base_revision": 1, "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": "Проверка черновика владельца",
            "history": [],
            "graph_edit": {"mode": "analyze", "text": text, "request_id": "owner-draft-1"},
        },
    )
    assert owner_draft.status_code == 200, owner_draft.text
    assert owner_draft.json()["graph_edit"]["snapshot"]
    project_doc_resp = client.get(f"/api/author/projects/{project_id}/adventure-document", headers=admin)
    assert project_doc_resp.json()["document"]["adventure"]["title"] == doc["adventure"]["title"]


def test_graph_edit_telemetry_logs_safe_metrics_without_story_or_user_text(client, admin, caplog):
    import logging

    marker = "CORVUS_TELEMETRY_SECRET_MARKER_9911"
    doc = corvus_document()
    edited = copy.deepcopy(selected_node(doc))
    edited["title"] = f"Условия {marker}"
    edited["description"] = f"Описание {marker}"
    edited["approaches"].append(
        {
            "id": NEW_REFUSE_ID,
            "title": f"Отказаться {marker}",
            "description": f"Отказаться {marker}",
            "location_ids": ["loc_a"],
            "requires": {"mode": "all", "predicates": []},
            "check": None,
            "on_success": [],
            "on_failure": [],
        }
    )
    text = json.dumps(edited, ensure_ascii=False)
    caplog.set_level(logging.DEBUG)

    analyze_res = client.post(
        GRAPH_EDIT_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": f"Анализ {marker}",
            "history": [{"role": "user", "content": f"История {marker}"}],
            "graph_edit": {"mode": "analyze", "text": text, "request_id": "tel-analyze"},
        },
    )
    assert analyze_res.status_code == 200, analyze_res.text
    analysis = analyze_res.json()["graph_edit"]
    [conflict] = analysis["conflicts"]

    manual_res = client.post(
        GRAPH_EDIT_URL,
        headers=admin,
        json={
            "source": {"kind": "preview", "document": doc},
            "node_id": SELECTED_SCENE_ID,
            "message": f"Ручной {marker}",
            "history": [],
            "graph_edit": {
                "mode": "manual",
                "text": text,
                "request_id": "tel-manual",
                "expected_snapshot": analysis["snapshot"],
                "decisions": [
                    {
                        "kind": "add_transition",
                        "conflict_key": conflict["key"],
                        "transition_id": "t_refuse_help",
                        "target": {"kind": "existing", "node_id": "n2_end"},
                    }
                ],
            },
        },
    )
    assert manual_res.status_code == 200, manual_res.text

    telemetry_records = [r for r in caplog.records if r.name == "app.authoring.graph_edit"]
    assert len(telemetry_records) == 2
    messages = [r.getMessage() for r in telemetry_records]
    assert any(
        "mode=analyze" in m
        and "status=needs_clarification" in m
        and "llm_calls=0" in m
        and "missing_transition" in m
        for m in messages
    )
    assert any("mode=manual" in m and "status=ready" in m and "llm_calls=0" in m for m in messages)
    for msg in messages:
        assert "duration_ms=" in msg
        assert "input_chars=" in msg
        assert "output_chars=" in msg

    for record in caplog.records:
        assert marker not in record.getMessage()
        assert marker not in str(record.msg)
        assert marker not in str(record.args)
