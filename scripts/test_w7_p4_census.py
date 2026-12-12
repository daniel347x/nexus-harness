"""Immutable W7-P4 acceptance tests: rev 4 §4.4.3 and §9.4."""
from __future__ import annotations

from contextlib import contextmanager
import copy
import gzip
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

import oc_census as census
from engine.meta import Meta, closes
from engine.room import Room
from engine.store import Store
from fixtures.w1_fixtures import make_meta_store


ROOT = Path(__file__).resolve().parents[1]
NOW = 8200.0


def envelope(*, data=None, items=(), coverage=None, cursor=None, ok=True):
    return {"ok": ok, "as_of": NOW, "coverage": coverage or {
        "store": "ok", "index": "ok", "workflowy": "ok",
        "claude": "ok", "antigravity": "ok", "opencode": "ok"},
        "stale": [], "data": data, "items": list(items), "has_more": cursor is not None,
        "next_cursor": cursor, "error": None}


def install_room(monkeypatch, room):
    @contextmanager
    def opened(*args, **kwargs):
        yield room
    import oc_meta
    monkeypatch.setattr(oc_meta, "open_room", opened)
    monkeypatch.setattr(Room, "open", classmethod(lambda cls, *args, **kwargs: room))


class CensusRoom:
    def __init__(self, *, coverage=None):
        self.calls = []
        self.coverage = coverage
        self.store = SimpleNamespace(close=lambda: None)
        self.pages = [[{"program": "[ap:W7C001]", "kind": "full", "status": "done",
                        "lifecycle": {"sealed": False}, "pause": {"in_force": False}}],
                      [{"program": "[ap:W7C002]", "kind": "quick", "status": "sealed",
                        "lifecycle": {"sealed": True}, "pause": {"in_force": False}}]]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def programs(self, **kwargs):
        self.calls.append(("programs", kwargs))
        page = 1 if kwargs.get("cursor") == "second" else 0
        return envelope(items=copy.deepcopy(self.pages[page]), coverage=self.coverage,
                        cursor="second" if page == 0 else None)

    def holder(self, target, **kwargs):
        self.calls.append(("holder", target))
        return envelope(data={"number": 412, "session": "cc-primary"})


def lifecycle_line():
    return {"id": "memory:past-grace", "kind": "status", "source": {"type": "lifecycle"},
            "way": "alarm", "line": 10, "judged_from": "now", "owner": "[ap:TE5SN4]",
            "basis": "Room host projection"}


def test_two_hour_stopped_keeper_keeps_alarm_unknown_without_host_rpc(tmp_path, monkeypatch):
    seeded = make_meta_store(now=1000.0, heartbeat_at=1000.0)
    closes._remember(seeded, "health", {
        "polled_at": 1000.0, "lifecycle_memory_at": 1000.0,
        "lifecycle": {"sessions": 0}, "lifecycle_memory": {"past_grace": {"rss_bytes": 0}},
        "antigravity": {"observer": {}, "native": {}}, "implemented": ["forget_neon"],
    }, 1000.0)
    path = seeded.backup(tmp_path / "engine.sqlite3")
    seeded.close()
    line = lifecycle_line()
    config = {"revision": "W7 proof", "roots": [], "lines": [line]}
    previous = census.judge(config, {"lines": [{**line, "value": 11}], "activations": {}}, now=1000.0)
    assert previous["items"][0]["reason"] == "over_line"
    # Do not inject a precomputed host answer: production Room performs expiry.
    @contextmanager
    def open_room(*args, **kwargs):
        with Store.reader(path) as reader:
            yield Room.over(reader, meta=Meta(reader, feeds={}, clock=lambda: NOW), clock=lambda: NOW)

    import oc_meta
    monkeypatch.setattr(oc_meta, "open_room", open_room)
    monkeypatch.setattr(Room, "open", classmethod(lambda cls, *args, **kwargs: Room(
        Store.reader(path), meta=None, clock=lambda: NOW)))
    from claude_headless.client import Client

    def forbidden(*args, **kwargs):
        raise AssertionError("census must not query the live host")

    monkeypatch.setattr(Client, "request", forbidden)
    measured = census.measure(config, home=tmp_path, proc=tmp_path / "proc", now=NOW, previous=previous)
    report = census.judge(config, measured, previous=previous, now=NOW)
    [reading] = report["lines"]
    assert reading["value"] is None and reading["judgment"] == "unknown"
    assert reading["missing"] == "host health or lifecycle_memory is stale/unavailable"
    assert report["items"] == previous["items"] and report["cleared"] == []
    assert not {"H1", "H2", "N1"}.intersection(report["activations"])


@pytest.mark.parametrize("present", [True, False])
def test_fresh_host_projects_memory_native_and_activation_only_when_present(tmp_path, monkeypatch, present):
    class HostRoom(CensusRoom):
        def health(self):
            self.calls.append(("health",))
            return envelope(data={"keeper": {"present": True, "stale": False}, "host": {
                "present": present, "stale": not present, "observer_active": True,
                "lifecycle_active": True, "forget_neon": True, "antigravity_native": {"dbs": 2},
                "lifecycle": {"sessions": 1}, "lifecycle_memory": {"past_grace": {"rss_bytes": 5}},
            }})

        def closes(self, **kwargs):
            self.calls.append(("closes", kwargs))
            return envelope(items=[])

    room = HostRoom()
    install_room(monkeypatch, room)
    database = tmp_path / "native.db"
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE fixture(id)")
    native_line = {"id": "store:neon-index", "kind": "sqlite", "paths": [str(database)],
                   "source": {"type": "neon_index"}, "way": "alarm", "line": 10**9, "judged_from": "now"}
    config = {"revision": "W7 proof", "roots": [], "lines": [lifecycle_line(), native_line]}
    data = census.measure(config, home=tmp_path, now=NOW)
    by_id = {row["id"]: row for row in data["lines"]}
    assert by_id["memory:past-grace"]["value"] == (5 if present else None)
    assert (by_id["store:neon-index"].get("native") == {"dbs": 2}) is present
    assert {"H1", "H2", "N1"}.intersection(data["activations"]) == ({"H1", "H2", "N1"} if present else set())
    assert any(call[0] == "health" for call in room.calls)
    assert any(call[0] == "closes" and call[1].get("limit") == 100 for call in room.calls)


def test_workflowy_statuses_drain_room_pages_and_primary_uses_holder(monkeypatch):
    room = CensusRoom()
    install_room(monkeypatch, room)
    inventory = {"programs": [{"handle": "[ap:W7C001]"}, {"handle": "[ap:W7C002]"}]}
    result = census._workflowy_statuses(inventory)
    assert result["W7C001"]["kind"] == "full" and result["W7C001"]["finished"] is True
    assert result["W7C002"]["sealed"] is True
    pages = [call[1] for call in room.calls if call[0] == "programs"]
    assert len(pages) == 2 and all(page.get("include_sealed") is True for page in pages)
    assert pages[1]["cursor"] == "second"
    assert census._workflowy_primary() == "412"
    assert ("holder", "primary") in room.calls


@pytest.mark.parametrize("source, state", [("index", "absent"), ("index", "silent"), ("store", "restore_pending")])
def test_workflowy_statuses_fail_closed_on_missing_index_or_store(monkeypatch, source, state):
    coverage = {"store": "ok", "index": "ok", "workflowy": "ok"}
    coverage[source] = state
    room = CensusRoom(coverage=coverage)
    install_room(monkeypatch, room)
    assert census._workflowy_statuses({"programs": [{"handle": "[ap:W7C001]"}]}) is None


def test_release_receipts_schema_and_unclear_hold_codes_join_room_programs(tmp_path, monkeypatch):
    room = CensusRoom()
    install_room(monkeypatch, room)
    path = tmp_path / "daily-20261211T190000Z.json"
    report = {"schema": "archive-daily-receipt/1", "programs": [
        {"program": "[ap:W7C001]", "freeze_facts": {"release": {"at": 1000}}, "hold_records": []},
        {"program": "[ap:W7C002]", "freeze_facts": {"release": None},
         "hold_records": [{"kind": "freeze_facts_unread", "class": "error", "detail": "Unclear"}]},
    ]}
    path.write_text(json.dumps(report))
    found = census._workflowy_releases(tmp_path)
    assert found["[ap:W7C001]"] is True
    assert "[ap:W7C002]" not in found
    assert any(call[0] == "programs" for call in room.calls)
    path.write_text(json.dumps({**report, "schema": "archive-daily-receipt/99"}))
    assert census._workflowy_releases(tmp_path) is None
    path.write_text("{not JSON")
    assert census._workflowy_releases(tmp_path) is None


@pytest.mark.parametrize("payload", ["{not JSON", "[]", "{}", '{"repository": ""}', '{"repository": "relative/repo"}'])
def test_existing_invalid_export_settings_never_fall_back(tmp_path, payload):
    settings = tmp_path / "export.json"
    settings.write_text(payload)
    spec = {"settings_path": str(settings), "default_path": str(tmp_path / "stale-repository")}
    try:
        result = census._nexus_repo_path(spec, tmp_path)
    except (ValueError, OSError, RuntimeError):
        return
    assert result is None or (isinstance(result, tuple) and result[0] is None and result[1]), (
        "an existing broken relocation file must not select the old repository")


def test_export_settings_absent_default_and_valid_repository(tmp_path):
    settings = tmp_path / "export.json"
    default = tmp_path / "default-repository"
    relocated = tmp_path / "relocated-repository"
    spec = {"settings_path": str(settings), "default_path": str(default)}
    assert census._nexus_repo_path(spec, tmp_path) == default
    settings.write_text(json.dumps({"repository": str(relocated)}))
    assert census._nexus_repo_path(spec, tmp_path) == relocated


@pytest.mark.parametrize("schema", ["backup-health/2", None])
def test_backup_success_reads_only_valid_health_v2_tiers(tmp_path, schema):
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    health = {"schema_version": 2, "tiers": {
        "15m": {"last_outcome": "ok", "last_good_at": "2026-12-11T12:00:00Z"},
        "library": {"last_outcome": "degraded", "last_good_at": "2026-12-11T11:00:00Z"},
        "6h": {"last_outcome": "red", "last_good_at": "2026-12-11T10:00:00Z"},
    }}
    if schema is not None:
        health["schema"] = schema
    (receipts / "health.json").write_text(json.dumps(health))
    assert census._backup_success({"local_root": str(tmp_path)}) == {
        "15m": census.epoch("2026-12-11T12:00:00Z"),
        "library": census.epoch("2026-12-11T11:00:00Z"),
    }


@pytest.mark.parametrize("payload", [
    None, "{bad JSON",
    '{"schema": "backup-health/99", "tiers": {"15m": {"last_outcome": "ok", "last_good_at": "2026-12-11T12:00:00Z"}}}',
    '{"schema_version": 1, "tiers": {"15m": {"last_outcome": "ok", "last_good_at": "2026-12-11T12:00:00Z"}}}',
])
def test_backup_success_missing_or_wrong_schema_has_no_legacy_fallback(tmp_path, monkeypatch, payload):
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    (receipts / "library-old.json").write_text(json.dumps({"outcome": "ok", "started_at": 1000.0}))
    if payload is not None:
        (receipts / "health.json").write_text(payload)
    import oc_backup
    monkeypatch.setattr(oc_backup, "list_snapshots", lambda *a, **kw: pytest.fail("legacy snapshot fallback ran"))
    try:
        value = census._backup_success({"local_root": str(tmp_path)})
    except (ValueError, OSError, RuntimeError):
        return
    assert value == {}


def test_backup_config_uses_catalog_directly(monkeypatch):
    from backup import catalog
    sentinel = SimpleNamespace(local_root=Path("/unused"))
    calls = []
    monkeypatch.setattr(catalog, "load_catalog", lambda *a, **kw: calls.append(True) or sentinel)
    assert census._backup_config() is sentinel
    assert calls == [True]


@pytest.mark.parametrize("group", ["N", "P"])
def test_dynamic_tables_preserve_engine_and_memory_claims_groups(tmp_path, monkeypatch, group):
    # A real schema-v2 Catalog, not the pre-cutover hardcoded five-group whitelist.
    from test_w7_p3_backup_v2 import catalog_fixture
    from backup.catalog import load_catalog
    config_path = catalog_fixture(tmp_path, groups=[group])
    catalog = load_catalog(config_path)
    raw = json.loads(config_path.read_text())
    source = catalog.home / catalog.groups[group].sources[0]
    source.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(source) as db:
        db.execute("CREATE TABLE preserved(body TEXT)")
        db.execute("INSERT INTO preserved VALUES ('A preserved table')")
    packed = tmp_path / f"{group}.sqlite3.gz"
    with gzip.open(packed, "wb") as sink:
        sink.write(source.read_bytes())
    monkeypatch.setattr(census, "_newest_backup", lambda selected, cfg: packed)
    # W6 accepts Catalog-backed discovery; the raw config remains the public
    # compatibility input for callers that already supplied backup_config.
    monkeypatch.setenv("OC_BACKUP_CONFIG", str(config_path))
    result = census.tables({"id": f"store:{group}", "backup_group": group},
                           backup_config=raw, cache=tmp_path / "cache")
    assert result["backup_group"] == group
    assert any(row["name"] == "preserved" for row in result["tables"])
    assert list((tmp_path / "cache").iterdir()) == []


def test_census_config_preserves_group_declarations_and_names_new_host_basis():
    data = json.loads((ROOT / "config/census.json").read_text())
    rows = {row["id"]: row for row in data["lines"]}
    assert rows["store:engine"]["backup_group"] == "N"
    assert rows.get("store:memory-claims", {}).get("backup_group") == "P"
    basis = rows["memory:past-grace"]["basis"]
    assert "Room.health" in basis and "Room.closes" in basis
