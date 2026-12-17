"""Immutable H19 P3 caller acceptance tests on the live-main codec track.

No Stage 2 reason export or sibling H19 test is imported. The retired
engine.desk.migrate module is intentionally neither imported nor recreated.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
from pathlib import Path
import sqlite3

import pytest


UUID = "264034ef-5869-4883-96a3-67129eb9dfbe"
AGY = "agy-" + UUID
ROOT = Path(__file__).resolve().parents[1]


def codec(name):
    assert importlib.util.find_spec(name) is not None, f"H19 requires the {name} codec"
    return importlib.import_module(name)


def observe_codec(monkeypatch, module, names, *consumers):
    """Observe delegation without prescribing module imports versus bound function imports."""
    calls = []
    for name in names:
        original = getattr(module, name)

        def observed(*args, _name=name, _original=original, **kwargs):
            calls.append((_name, args, kwargs))
            return _original(*args, **kwargs)

        for consumer in consumers:
            for alias, value in list(vars(consumer).items()):
                if value is original:
                    monkeypatch.setattr(consumer, alias, observed)
        monkeypatch.setattr(module, name, observed)
    return calls


@pytest.mark.parametrize("level,kind,identifier", [
    (4, "claim", "CLM-20261211-1001"),
    (5, "ruling", "DR-20261211-1000"),
])
@pytest.mark.parametrize("field", ["doc_key", "id", "claim_id", "ruling_id"])
def test_memory_hit_labels_keep_the_complete_four_digit_identifier(level, kind, identifier, field):
    from memory import labels
    hit = {"level": level, "kind": kind, field: identifier}
    header = labels.hit_header(hit, now_ms=1797000000000)
    assert identifier in header, header


def test_memory_desk_stamp_cutting_recognizes_the_complete_four_digit_identity():
    from memory import edges
    raw = "Before [desk:DR-20261211-1000]A quoted ruling.[/desk:DR-20261211-1000] after."
    clean, found = edges.cut_stamps(raw, "session:example", level=2)
    assert clean == "Before  after."
    assert [row["src"] for row in found] == ["ruling:DR-20261211-1000"]


def test_memory_mentions_and_fate_edges_never_truncate_ruling_or_claim_counters():
    from memory import edges
    text = "This confirms DR-20261211-1000 and CLM-20261211-1001."
    expected = ["ruling:DR-20261211-1000", "claim:CLM-20261211-1001"]
    assert [row["dst"] for row in edges.mentions(text, "source:example")] == expected
    assert [row["dst"] for row in edges.fate_edges(text, "source:example")] == expected


def test_antigravity_exact_id_and_host_ingress_delegate_identically(monkeypatch):
    ids = codec("session_ids")
    import oc_agy
    from claude_headless import antigravity
    calls = observe_codec(monkeypatch, ids, ["parse_agy_id", "parse_session_id"], oc_agy, antigravity)
    before = len(calls)
    assert oc_agy.exact_id(AGY) == "agy-" + ids.parse_agy_id(AGY)
    assert antigravity.host_id(AGY) == UUID
    assert len(calls) >= before + 3, "The two callers must not retain their own exact-id parsers"
    with pytest.raises(ValueError):
        antigravity.host_id(UUID)
    assert oc_agy.exact_id("agy-not-a-UUID") is None
