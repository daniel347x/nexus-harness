"""R1: _Tree's per-instance memo of the five pure reads and the plain-YAML loader choice.

The memo must never change an answer (Desk-193 DR-20261205-079): a warm read equals a
fresh unmemoized read, a read that raises keeps raising with nothing cached, the dict and
list returns are copies so a caller cannot mutate the memo, and top-level lineage is
memoized per (node id, consolidation id) while recursion beneath a non-empty `seen` stays
uncached. The plain fenced-YAML reads parse through
`getattr(yaml, "CSafeLoader", yaml.SafeLoader)` — equal to SafeLoader on every body and
raising like it on malformed ones, with a fallback when libyaml is absent; _UniqueLoader
is untouched."""
import copy
import importlib

import pytest
import yaml


def engine():
    return importlib.import_module("conductor_bookkeeping")


def block(value):
    return "```yaml\n" + yaml.safe_dump(value, sort_keys=False) + "```\n"


def node(handle, name, parent=None, note=""):
    return {"id": handle, "ap_id": handle, "parent": parent, "name": f"{handle} {name}",
            "note": note, "completed": False}


def memo_tree():
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
        node("[ap:R1]", "⚖️ RESULT · done · @25c090b2", "[ap:UNIT]"),
        node("[ap:C1]", "⚖️ CONSOLIDATION · accepted · PREFIX · rev 2 · SYNTHESIZE", "[ap:UNIT]",
             block({"gate_record": {"artifact": "CONSOLIDATION", "kind": "PREFIX", "status": "accepted",
                                    "covers": {"scope": "[ap:UNIT]", "rows": ["[ap:R1]"]}}})),
        node("[ap:A1]", "⚖️ DECISION · CONSOLIDATION accepted @rev 2", "[ap:UNIT]",
             block({"gate_record": {"on": "[ap:C1]", "target": {"ap": "[ap:C1]", "version": "rev 2"}}})),
        node("[ap:W1]", "⚖️ DECISION · fidelity verified", "[ap:UNIT]",
             block({"dispatch": {"target": "[ap:C1]", "role": "FIDELITY_AUDITOR"}})),
        node("[ap:BARE]", "bare typed fence", "[ap:UNIT]",
             "prose\n```\nkind: PREFIX\ncovers:\n  scope: '[ap:UNIT]'\n```\n"),
        node("[ap:VERD]", "top-level verdict", "[ap:UNIT]", block({"verdict": "GO"})),
        node("[ap:BAD]", "two dispatch blocks", "[ap:UNIT]",
             block({"dispatch": {"target": "[ap:X]"}}) + block({"dispatch": {"target": "[ap:Y]"}})),
        node("[ap:C2]", "⚖️ CONSOLIDATION · accepted · PREFIX · rev 2 · SYNTHESIZE", "[ap:UNIT]",
             block({"gate_record": {"artifact": "CONSOLIDATION", "kind": "PREFIX", "status": "accepted",
                                    "covers": {"scope": "[ap:UNIT]", "rows": []}}})),
    ]
    return {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:UNIT]"], "nodes": nodes}


def test_memoized_reads_match_a_fresh_tree_twice():
    B = engine()
    warm = B._Tree(copy.deepcopy(memo_tree()))
    fresh = B._Tree(copy.deepcopy(memo_tree()))
    for handle in ("[ap:C1]", "[ap:A1]", "[ap:W1]", "[ap:VERD]", "[ap:BARE]", "[ap:BAD]"):
        warm_node, fresh_node = warm.index.rows[handle], fresh.index.rows[handle]
        assert warm.gate(warm_node) == fresh.gate(fresh_node) == warm.gate(warm_node)
        assert warm.administrative(warm_node) == fresh.administrative(fresh_node) \
            == warm.administrative(warm_node)
        assert warm.typed_record(warm_node) == fresh.typed_record(fresh_node)
        if handle == "[ap:BAD]":
            continue  # dispatch raises; covered by test_raising_read_raises_again
        assert warm.dispatch(warm_node) == fresh.dispatch(fresh_node) == warm.dispatch(warm_node)
    unit_w, unit_f = warm.index.rows["[ap:UNIT]"], fresh.index.rows["[ap:UNIT]"]
    assert warm.rows(unit_w) == fresh.rows(unit_f) == warm.rows(unit_w)
    a1w, c1w, c2w = (warm.index.rows[h] for h in ("[ap:A1]", "[ap:C1]", "[ap:C2]"))
    a1f, c1f, c2f = (fresh.index.rows[h] for h in ("[ap:A1]", "[ap:C1]", "[ap:C2]"))
    assert warm.lineage(a1w, c1w) is True
    assert warm.lineage(a1w, c2w) is False
    assert warm.lineage(a1w, c1w) == fresh.lineage(a1f, c1f) == warm.lineage(a1w, c1w)
    assert warm.lineage(a1w, c2w) == fresh.lineage(a1f, c2f)


def test_raising_read_raises_again_and_caches_nothing():
    B = engine()
    t = B._Tree(memo_tree())
    bad = t.index.rows["[ap:BAD]"]
    with pytest.raises(B.BookkeepingError):
        t.dispatch(bad)
    with pytest.raises(B.BookkeepingError):
        t.dispatch(bad)  # the failed read is not cached; it raises again
    assert "[ap:BAD]" not in t._dispatch_cache
    assert t.dispatch(t.index.rows["[ap:W1]"]) == {"target": "[ap:C1]", "role": "FIDELITY_AUDITOR"}


def test_memo_returns_copies_not_shared_values():
    B = engine()
    t = B._Tree(memo_tree())
    c1, w1 = t.index.rows["[ap:C1]"], t.index.rows["[ap:W1]"]
    unit = t.index.rows["[ap:UNIT]"]
    gate = t.gate(c1)
    gate["status"] = "MUTATED"
    assert t.gate(c1)["status"] == "accepted"
    dispatch = t.dispatch(w1)
    dispatch["role"] = "MUTATED"
    assert t.dispatch(w1)["role"] == "FIDELITY_AUDITOR"
    rows = t.rows(unit)
    rows.append("junk")
    assert t.rows(unit) == rows[:-1]
    assert len(t._rows_cache["[ap:UNIT]"]) == len(rows) - 1


def test_non_mapping_dispatch_is_handed_back_unchanged():
    # Ledger R1-F1: a fenced dispatch whose value is not a mapping comes back as parsed,
    # cold and warm, as before the memo: a list of two-item entries is never coerced into
    # a dict, and a scalar never raises inside dispatch().
    B = engine()
    tree = memo_tree()
    tree["nodes"] += [
        node("[ap:DL]", "list dispatch", "[ap:UNIT]", "```yaml\ndispatch: [ab, cd]\n```\n"),
        node("[ap:DS]", "scalar dispatch", "[ap:UNIT]", "```yaml\ndispatch: see above\n```\n"),
        node("[ap:DI]", "int dispatch", "[ap:UNIT]", "```yaml\ndispatch: 5\n```\n"),
    ]
    t = B._Tree(tree)
    for handle, parsed in (("[ap:DL]", ["ab", "cd"]), ("[ap:DS]", "see above"), ("[ap:DI]", 5)):
        row = t.index.rows[handle]
        assert t.dispatch(row) == parsed
        assert t.dispatch(row) == parsed


def test_lineage_memo_is_keyed_by_node_and_consolidation():
    B = engine()
    t = B._Tree(memo_tree())
    a1, c1, c2 = (t.index.rows[h] for h in ("[ap:A1]", "[ap:C1]", "[ap:C2]"))
    assert t.lineage(a1, c1) is True
    assert t.lineage(a1, c2) is False
    assert set(t._lineage_cache) == {("[ap:A1]", "[ap:C1]"), ("[ap:A1]", "[ap:C2]")}
    # A call beneath a non-empty `seen` walks uncached: it answers as before and
    # enters no memo entry.
    t2 = B._Tree(memo_tree())
    a1n = t2.index.rows["[ap:A1]"]
    assert t2.lineage(a1n, t2.index.rows["[ap:C1]"], seen=("[ap:X]",)) is True
    assert t2._lineage_cache == {}


def test_plain_yaml_loader_choice_and_parity():
    B = engine()
    assert B._SAFE_LOADER is getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    bodies = [
        "gate_record:\n  status: accepted\n  rows: ['[ap:R1]']\n  n: 2\n",
        "- a\n- b\n",
        "plain scalar\n",
        "when: 2026-12-05\nratio: 0.5\ntext: \"quoted: value\"\n",
        "",
        "nested:\n  deep:\n    list:\n      - {k: v}\n      - 3\n",
    ]
    for body in bodies:
        assert yaml.safe_load(body) == yaml.load(body, Loader=B._SAFE_LOADER)
    for body in ("a: b: c\n", "{unbalanced: [1, 2\n", "\t- tab\n"):
        with pytest.raises(yaml.YAMLError):
            yaml.safe_load(body)
        with pytest.raises(yaml.YAMLError):
            yaml.load(body, Loader=B._SAFE_LOADER)
    # The reader's own plain loads are routed through the chosen loader.
    t = B._Tree(memo_tree())
    assert t.typed_record(t.index.rows["[ap:BARE]"]) == {"kind": "PREFIX", "covers": {"scope": "[ap:UNIT]"}}
    assert B._verdict_record(t.index.rows["[ap:VERD]"]["note"]) == {"verdict": "GO"}
