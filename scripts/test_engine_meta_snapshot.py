"""Keeper-local snapshot reuse through real births and hourly cycles, entirely offline."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.meta import records
from test_engine_meta import T0
from test_engine_meta_births import line
from test_engine_meta_record_typing import tracked


def snapshot_rows(owner="FIRST", carrier="carrier"):
    return [
        {"id": "destination", "name": f"[ap:{owner}] Destination #prog-root"},
        {"id": carrier, "name": "[ap:CARRIER] Page", "parent_id": "destination"},
    ]


@pytest.fixture
def source(tmp_path, monkeypatch):
    import oc_archive
    import oc_archive_cut
    import oc_backup

    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps({"nodes": snapshot_rows()}), encoding="utf-8")
    selected = SimpleNamespace(path=path, lookups=0, parses=[])
    monkeypatch.setattr(oc_archive, "runtime_path", lambda: tmp_path)
    monkeypatch.setattr(oc_archive_cut, "ledger_read", lambda: [])

    def select(runtime):
        assert runtime == tmp_path
        selected.lookups += 1
        return selected.path, "fixture manifest"

    load = json.load

    def counted(stream, *args, **kwargs):
        selected.parses.append(Path(stream.name))
        return load(stream, *args, **kwargs)

    monkeypatch.setattr(oc_backup, "_nodes_snapshot", select)
    monkeypatch.setattr(records.json, "load", counted)
    return selected


def birth(meta, feeds, ap, *, owner="FIRST"):
    feeds["journal"].append({**line(ap), "parent_ancestors": ["destination"]})
    assert meta.step(T0 + len(feeds["journal"].lines) * 5)["errors"] == []
    assert records.record(meta.store, ap)["program"] == f"[ap:{owner}]"


def hourly(meta):
    first = meta.housekeeping_kinds_step(T0 + 3600)
    assert first["errors"] == [] and not first["done"]
    last = meta.housekeeping_kinds_step(T0 + 3605)
    assert last["errors"] == [] and last["done"]
    assert meta._kinds_cycle is None


def warm(source):
    meta, feeds = tracked()
    birth(meta, feeds, "ONE")
    birth(meta, feeds, "TWO")
    assert source.parses == [source.path]
    return meta, feeds


@pytest.mark.parametrize("first", ["birth", "hourly"])
@pytest.mark.parametrize("wrapped", [False, True])
def test_births_and_hourly_cycles_share_unchanged_bytes(source, first, wrapped):
    rows = snapshot_rows()
    data = {"nodes_export": {"nodes": rows}} if wrapped else {"nodes": rows}
    source.path.write_text(json.dumps(data), encoding="utf-8-sig")
    before = source.path.read_bytes()
    meta, feeds = tracked()
    if first == "hourly":
        hourly(meta)
    birth(meta, feeds, "ONE")
    birth(meta, feeds, "TWO")
    hourly(meta)
    hourly(meta)
    assert source.parses == [source.path]
    assert source.lookups == (5 if first == "hourly" else 4)
    assert source.path.read_bytes() == before
    assert records.record(meta.store, "carrier")["node"] == "carrier"


@pytest.mark.parametrize("change", ["selected path", "replacement", "in-place rewrite", "size", "mtime"])
@pytest.mark.parametrize("observer", ["birth", "hourly"])
def test_changed_snapshot_is_reread_by_births_and_hourly_cycle(source, change, observer):
    meta, feeds = warm(source)
    path = source.path
    before = path.stat()
    updated = json.dumps({"nodes": snapshot_rows("OTHER", "changed")})
    assert len(updated.encode()) == before.st_size
    if change == "selected path":
        other = path.with_name("new-snapshot.json")
        other.write_text(updated, encoding="utf-8")
        os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
        source.path = other
    elif change == "replacement":
        other = path.with_name("replacement.json")
        other.write_text(updated, encoding="utf-8")
        os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
        other.replace(path)
        assert path.stat().st_ino != before.st_ino
    elif change == "in-place rewrite":
        path.write_text(updated, encoding="utf-8")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = path.stat()
        assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
            before.st_ino, before.st_size, before.st_mtime_ns)
        assert after.st_ctime_ns != before.st_ctime_ns
    elif change == "size":
        path.write_text(updated + " ", encoding="utf-8")
    else:
        path.write_text(updated, encoding="utf-8")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
    if observer == "hourly":
        hourly(meta)
        assert records.record(meta.store, "carrier")["node"] == "changed"
    birth(meta, feeds, "THREE", owner="OTHER")
    hourly(meta)
    birth(meta, feeds, "FOUR", owner="OTHER")
    assert source.parses == [path, source.path]
    assert records.record(meta.store, "carrier")["node"] == "changed"


def test_cache_is_local_and_direct_reads_remain_fresh(source):
    meta, _ = warm(source)
    other, feeds = tracked()
    birth(other, feeds, "OTHER")
    assert source.parses == [source.path, source.path]
    path, nodes = records.read_snapshot(source.path)
    assert path == source.path and nodes == snapshot_rows()
    nodes[0]["name"] = "A caller's private edit"
    _, again = records.read_snapshot(source.path)
    assert again == snapshot_rows()
    assert len(source.parses) == 4
    assert meta.snapshot is other.snapshot is None


@pytest.mark.parametrize("failure", ["malformed JSON", "missing nodes", "missing file", "missing selection"])
def test_changed_unreadable_snapshot_keeps_existing_fallback_and_error_behavior(source, failure):
    meta, feeds = warm(source)
    path = source.path
    if failure == "malformed JSON":
        path.write_text("{broken", encoding="utf-8")
    elif failure == "missing nodes":
        path.write_text("{}", encoding="utf-8")
    elif failure == "missing file":
        path.unlink()
    else:
        source.path = None
    # The birth path still falls back to indexed roots; it must not use the old destination.
    feeds["journal"].append({**line("FALLBACK"), "parent_ancestors": ["destination"]})
    assert meta.step(T0 + 15)["errors"] == []
    assert records.record(meta.store, "fallback")["program"] is None
    result = meta.housekeeping_kinds_step(T0 + 3600)
    assert result["done"] and len(result["errors"]) == 1
    assert result["errors"][0].startswith("meta snapshot:")
    assert meta._kinds_cycle is None
    source.path = path
    path.write_text(json.dumps({"nodes": snapshot_rows("OTHER", "changed")}), encoding="utf-8")
    birth(meta, feeds, "RECOVERED", owner="OTHER")
    hourly(meta)
    assert records.record(meta.store, "carrier")["node"] == "changed"


def test_file_changed_during_parse_is_not_cached_under_new_identity(source, monkeypatch):
    meta, feeds = warm(source)
    path = source.path
    path.write_text(json.dumps({"nodes": snapshot_rows("OLDER")}), encoding="utf-8")
    load = records.json.load

    def replaced_during_read(stream, *args, **kwargs):
        value = load(stream, *args, **kwargs)
        before = path.stat()
        path.write_text(json.dumps({"nodes": snapshot_rows("OTHER")}), encoding="utf-8")
        # A tiny fixture can be rewritten within one filesystem timestamp tick.
        # Make the concurrent version's changed-file witness deterministic.
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        return value

    with monkeypatch.context() as patch:
        patch.setattr(records.json, "load", replaced_during_read)
        birth(meta, feeds, "THREE", owner="OLDER")
    assert json.loads(path.read_text())["nodes"] == snapshot_rows("OTHER")
    assert meta._snapshot_cache == {}
    birth(meta, feeds, "FOUR", owner="OTHER")
    birth(meta, feeds, "FIVE", owner="OTHER")
    assert source.parses == [path, path, path]


def test_injected_callable_is_never_cached_or_given_cache_arguments(source):
    meta, feeds = warm(source)
    calls = []

    def injected():
        calls.append(True)
        return None, snapshot_rows("OTHER", "changed")

    meta.snapshot = injected
    birth(meta, feeds, "THREE", owner="OTHER")
    birth(meta, feeds, "FOUR", owner="OTHER")
    hourly(meta)
    hourly(meta)
    assert calls == [True] * 4
    assert source.parses == [source.path]
    assert records.record(meta.store, "carrier")["node"] == "changed"
