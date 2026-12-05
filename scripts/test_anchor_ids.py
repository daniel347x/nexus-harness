"""One AP grammar for companion readers; citations are never node identity."""
import pytest

from anchor_ids import canonical_ap, leading_ap, lookup_ap, own_ap


@pytest.mark.parametrize("value", ["abc", "[AP:abc]", "ap:AbC", "[abc]", " [ap:AbC] "])
def test_argument_spellings_have_one_canonical_form(value):
    assert canonical_ap(value) == "[ap:ABC]"


@pytest.mark.parametrize("value", [None, "", "ab", "[ap:ab]", "[ap:ABC", "ap:ABC]", "text [ap:ABC]",
                                   "[ap:ABC] words", "AB_C", "K123", "[ap:ı23]"])
def test_invalid_whole_arguments_do_not_become_ids(value):
    assert canonical_ap(value) is None


@pytest.mark.parametrize("decoration", ["", "  ", "⚡", "🗣️ ", "1️⃣ ", "#️⃣", "*️⃣", "↔️", "‼️ ", "🔱\u200d"])
def test_own_id_is_leading_after_nexus_decoration(decoration):
    name = decoration + "[AP:aBc123long] A title citing [ap:OTHER]"
    assert own_ap(name) == "[ap:ABC123LONG]"
    assert name[leading_ap(name).end():].startswith(" A title")


@pytest.mark.parametrize("prefix", ["A title ", "1 ", "# ", "* ", "↔ ", "‼ ", "- ", "[ap:AB] "])
def test_citations_and_bare_punctuation_are_not_leading_identity(prefix):
    assert own_ap(prefix + "[ap:OTHER]") is None


def test_lookup_answers_zero_one_and_many_without_choosing():
    nodes = [
        {"id": "c", "name": "Citation [ap:ABC]"},
        {"id": "b", "name": "[AP:abc] Copy"},
        {"id": "a", "name": "⚡ [ap:ABC] Original"},
        {"id": "d", "name": "[ap:ONLY] One"},
    ]
    assert lookup_ap("ABC", nodes) == {
        "ap": "[ap:ABC]", "match_count": 2,
        "candidates": [{"uuid": "a", "name": "⚡ [ap:ABC] Original"},
                       {"uuid": "b", "name": "[AP:abc] Copy"}],
    }
    assert lookup_ap("ONLY", {row["id"]: row for row in nodes})["match_count"] == 1
    assert lookup_ap("ABSENT", nodes)["candidates"] == []
    assert lookup_ap("not an AP", nodes)["ap"] is None
    assert lookup_ap("ABC", [nodes[1], nodes[1]])["match_count"] == 1


def test_program_core_listing_uses_the_shared_own_id_reader():
    from engine.meta import Meta, _Plan
    from engine.meta.feeds import MemoryRecords
    from engine.store import Store
    records = MemoryRecords()
    records.roots["[ap:PROGRAM]"] = {"children": [
        {"id": "citation", "name": "An account citing [ap:OTHER] #prog-result"},
        {"id": "own", "name": "⚡ [AP:longsocket] Result citing [ap:OTHER] #prog-result"},
    ]}
    with Store.memory() as store:
        plan = _Plan()
        Meta(store, feeds={"records": records})._read_children("[ap:PROGRAM]", plan, 123)
        assert list(plan.legs) == ["[ap:LONGSOCKET]"]
        assert plan.legs["[ap:LONGSOCKET]"]["node"] == "own"
