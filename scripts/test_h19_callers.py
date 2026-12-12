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


@pytest.mark.parametrize("operation", ["history", "explain"])
def test_desk_history_accepts_four_digits_but_rejects_an_invalid_calendar_date(monkeypatch, operation):
    monkeypatch.syspath_prepend(str(ROOT / "transcription-pane"))
    spec = importlib.util.spec_from_file_location("h19_desk_history", ROOT / "transcription-pane" / "desk_history.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls = []

    def runner(argv, cwd, timeout):
        calls.append(argv)
        payload = {"schemaVersion": 1, "results": []} if operation == "explain" else {
            "rulings": [{"id": "DR-20261211-1000"}]}
        return 0, json.dumps(payload), ""

    reader = module.DeskHistory(runner=runner, start=lambda work: work())
    method = getattr(reader, operation)
    result = method(id="DR-20261211-1000")
    assert result[0] == 200
    with pytest.raises(module.DeskHistoryError) as refused:
        method(id="DR-20261301-001")
    assert refused.value.code == 400
    assert len(calls) == 1, "An invalid calendar date must not reach the child runner"


def test_stamp_ap_handle_delegates_to_the_single_ap_codec(monkeypatch):
    import anchor_ids
    import oc_stamp
    canonical = anchor_ids.canonical_ap
    calls = observe_codec(monkeypatch, anchor_ids, ["canonical_ap"], oc_stamp)
    for raw in ("[ap:ABC]", "ap:k7m2qf", "K7M2QF", UUID, "[ap:AB]"):
        assert oc_stamp.ap_handle(raw) == canonical(raw)
    assert calls, "The stamp wrapper must delegate to the one AP codec"


def test_common_manager_session_helpers_delegate_and_keep_their_public_shapes(monkeypatch):
    ids = codec("manager_session_ids")
    import oc_common
    calls = observe_codec(monkeypatch, ids, ["parse_manager_session", "format_manager_session",
                                          "format_short_stamp", "extract_from_dock_name"], oc_common)
    for raw in ("84", "084-b", "84b", "084.B", "Manager-Session-390-b"):
        expected = ids.parse_manager_session(raw, allow_bare=True)
        before = len(calls)
        parsed = oc_common.parse_session_id(raw)
        assert parsed == (f"{expected.ordinal:03d}", expected.sub_ordinal or None)
        assert len(calls) > before, "oc_common.parse_session_id must delegate"
        assert oc_common.normalize_session_id(raw) == ids.format_short_stamp(expected)
    rows = [{"name": "[ap:ABC] Manager-Session-1000 · Current"},
            {"name": "Archive citing Manager-Session-9999"}]
    before = len(calls)
    assert oc_common.newest_session_index(row["name"] for row in rows) == 1000
    assert oc_common.newest_session_row(rows) == (1000, rows[0])
    assert len(calls) > before
    with pytest.raises(ValueError):
        oc_common.parse_session_id("0")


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


def test_antigravity_cli_prefix_resolution_uses_the_codec_and_one_stored_read(monkeypatch):
    ids = codec("session_ids")
    import oc_agy
    calls = observe_codec(monkeypatch, ids, ["parse_agy_id", "parse_agy_prefix", "parse_session_id"], oc_agy)
    reads = []

    class Host:
        def call(self, verb, **params):
            reads.append((verb, params))
            return {"execution_id": AGY}

    host = Host()
    assert oc_agy.resolve_id(AGY, host) == AGY
    assert reads == []
    before = len(calls)
    assert oc_agy.resolve_id("agy-264034EF", host) == AGY
    assert reads == [("antigravity", {"operation": "resolve", "prefix": "264034ef"})]
    assert len(calls) > before
    for prefix in ("agy-" + "a" * 7, "agy-" + "a" * 33):
        with pytest.raises(oc_agy.SeatError):
            oc_agy.resolve_id(prefix, host)
    assert len(reads) == 1


def test_stored_antigravity_prefix_read_delegates_to_the_same_eight_to_thirty_two_hex_codec(monkeypatch):
    ids = codec("session_ids")
    from claude_headless import agy_reads
    calls = observe_codec(monkeypatch, ids, ["parse_agy_prefix"], agy_reads)
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE agy_versions(host_uuid TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO agy_versions(host_uuid) VALUES (?)", (UUID,))
        assert agy_reads.resolve(conn, "264034ef") == {"execution_id": AGY}
        assert calls, "The stored range reader must delegate prefix validation"
        assert agy_reads.resolve(conn, "agy-264034EF") == {"execution_id": AGY}
        for prefix in ("a" * 7, "a" * 33):
            with pytest.raises(ValueError):
                agy_reads.resolve(conn, prefix)
