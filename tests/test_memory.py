"""Память и правила кампании: поиск по правилам и видимость лора."""

from app.content.catalog import Catalog, Entry
from app.content.loader import load_with_dependencies
from app.core import knowledge
from tests.game import BASE


def base_catalog():
    chain, _ = load_with_dependencies(BASE, None)
    entries = {r.id: Entry(r.id, r.kind, r.status, p.id, r.data) for p in chain for r in p.records.values()}
    return Catalog(entries, []).view(False)


def test_rules_search_finds_by_russian_word_forms():
    cat = base_catalog()
    top = lambda q: knowledge.rules_for(cat, q, 1)[0].id  # noqa: E731
    assert top("прячусь в тени за бочкой") == "rule.hiding"
    assert top("хочу отдохнуть у костра до утра") == "rule.resting"
    assert top("спрыгиваю с обрыва") == "rule.falling"
    assert top("убеждаю стражника пропустить нас") == "rule.social"
    assert knowledge.rules_for(cat, "", 3) == []


def test_lore_visibility_filter():
    secs = [
        knowledge.Section(
            "l1", "lore_fact", "Левиафаны — ангелы", "Все знают: левиафаны пришли спасти людей.", "common"
        ),
        knowledge.Section("l2", "lore_fact", "Левиафаны — корабли", "Левиафаны — живые корабли глубин.", "hidden"),
    ]
    idx = knowledge.Index(secs)
    assert {s.id for s in idx.search("левиафаны", 5)} == {"l1", "l2"}
    assert [s.id for s in idx.search("левиафаны", 5, visible=("common",))] == ["l1"]
    assert "[только мастер]" in secs[1].render()
