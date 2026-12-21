"""W7-P4 / Unit 9 9a-1 census tests: core Room.programs + Room.seat, archive receipts, loud loaders, dynamic tables."""
from __future__ import annotations

import copy
import gzip
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

import oc_census as census
from engine.room import Room
from engine.store import Store


ROOT = Path(__file__).resolve().parents[1]
NOW = 8200.0


def envelope(*, data=None, items=(), cursor=None, ok=True, error=None):
    return {
        "ok": ok,
        "as_of": NOW,
        "data": data,
        "items": list(items),
        "has_more": cursor is not None,
        "next_cursor": cursor,
        "error": error,
    }


class CoreCensusRoom:
    """Fake Room matching Destination 2's core Room.programs / Room.seat / Room.session contract."""

    def __init__(self, *, ok=True, primary_number=412, label=None):
        self.calls = []
        self.ok = ok
        self.primary_number = primary_number
        self.label = label
        self.pages = [
            [{"id": "[ap:W7C001]", "kind": "full", "lifecycle": "open", "stance": "done"}],
            [{"id": "[ap:W7C002]", "kind": "quick", "lifecycle": "sealed", "stance": "done"}],
        ]

    def programs(self, **kwargs):
        self.calls.append(("programs", kwargs))
        if not self.ok:
            return envelope(ok=False, error={"code": "unknown_coverage", "message": "store unavailable"})
        page = 1 if kwargs.get("cursor") == "second" else 0
        return envelope(items=copy.deepcopy(self.pages[page]), cursor="second" if page == 0 else None)

    def seat(self, seat_name, **kwargs):
        self.calls.append(("seat", seat_name))
        if not self.ok:
            return envelope(ok=False, error={"code": "unknown_coverage", "message": "store unavailable"})
        return envelope(data={
            "seat": seat_name,
            "status": "held",
            "holder": "cc-primary",
            "seat_number": self.primary_number,
        })

    def session(self, sid, **kwargs):
        self.calls.append(("session", sid, kwargs))
        return envelope(data={
            "id": sid,
            "seat_number": self.primary_number,
            "label": self.label or "Manager-Session-412",
        })


def test_store_neon_index_reads_header_and_saved_count_without_host_health(tmp_path):
    database = tmp_path / "native.db"
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE fixture(id)")
    convs = tmp_path / "conversations"
    convs.mkdir()
    (convs / "a.db").write_bytes(b"x")
    (convs / "b.db").write_bytes(b"x")
    native_line = {
        "id": "store:neon-index",
        "kind": "sqlite",
        "paths": [str(database)],
        "source": {"type": "neon_index", "conversations_path": str(convs)},
        "way": "windowed",
        "line": 10**9,
        "judged_from": "now",
        "owner": "[ap:AK9X3T]",
        "basis": "header only",
    }
    config = {"revision": "W7 proof", "roots": [], "lines": [native_line]}
    data = census.measure(config, home=tmp_path, now=NOW, sources={})
    [reading] = data["lines"]
    assert reading["live_bytes"] > 0
    assert reading["saved_conversations"] == 2
    assert "native" not in reading
    assert not ({"H1", "H2", "N1"} & set(data["activations"]))


def test_room_program_states_drain_core_pages_and_primary_uses_role_seat():
    room = CoreCensusRoom()
    result = census._room_program_states(room=room)
    assert result["W7C001"]["kind"] == "full" and result["W7C001"]["finished"] is True
    assert result["W7C001"]["sealed"] is False and result["W7C001"]["unknown"] is False
    assert result["W7C002"]["sealed"] is True
    pages = [call[1] for call in room.calls if call[0] == "programs"]
    assert len(pages) == 2 and all(page.get("include_sealed") is True and page.get("live") is False for page in pages)
    assert pages[1]["cursor"] == "second"

    assert census._room_primary_manager(room=room) == "412"
    assert ("seat", "role:primary") in room.calls

    # Label fallback via Room.session(holder) when seat_number is absent on seat().
    room_label = CoreCensusRoom(primary_number=None, label="Manager-Session-419")
    assert census._room_primary_manager(room=room_label) == "419"
    assert any(call[0] == "session" and call[1] == "cc-primary" for call in room_label.calls)


def test_room_program_states_and_seat_fail_loudly_on_room_error():
    room = CoreCensusRoom(ok=False)
    with pytest.raises(census.SourceError, match="room_programs_failed"):
        census._room_program_states(room=room)
    with pytest.raises(census.SourceError, match="room_seat_failed"):
        census._room_primary_manager(room=room)


def test_archive_daily_receipt_releases_holds_and_loud_errors(tmp_path):
    assert census._latest_archive_daily_receipt(tmp_path) is None
    path = tmp_path / "daily-20261211T190000Z.json"
    report = {
        "schema": "archive-daily-receipt/2", "apply": True, "finished": census.stamp(NOW),
        "cuts": [
            {"program": "[ap:W7C001]", "register_readable": True, "release": {"at": 1000},
             "outcome": "no_frozen_roots", "held_roots": []},
            {
                "program": "[ap:W7C002]",
                "outcome": "held",
                "first_held": NOW - 4 * 86400,
                "register_readable": False, "release": None,
                "held_roots": [{"root": "u-held", "reason": "freeze_status_failed", "detail": "Unclear"}],
            },
        ],
        "sealed": [
            {"program": "[ap:W7C003]", "outcome": "skipped", "reason": "not_due"},
            {"program": "[ap:W7C004]", "outcome": "held", "reason": "pin", "first_held": None},
        ],
    }
    path.write_text(json.dumps(report), encoding="utf-8")
    receipt = census._latest_archive_daily_receipt(tmp_path)
    releases = census._receipt_releases(receipt)
    assert releases["[ap:W7C001]"] is True
    assert "[ap:W7C002]" not in releases
    holds = census._receipt_holds(receipt)
    assert "[ap:W7C002]" in holds and holds["[ap:W7C002]"]["why"] == "Unclear"
    assert holds["[ap:W7C002]"]["first_held"] == NOW - 4 * 86400
    assert "[ap:W7C003]" not in holds
    assert holds["[ap:W7C004]"]["first_held"] is None
    assert census._receipt_releases({"cuts": [{"program": "[ap:W7C001]", "release": None}]}) == {}

    # Preview metadata is explicit; a corrupt possible applied receipt is never skipped.
    (tmp_path / "daily-20261212T190000Z.json").write_text(
        json.dumps({**report, "apply": False}), encoding="utf-8",
    )
    (tmp_path / "daily-20261210T190000Z.json").write_text(json.dumps(report), encoding="utf-8")
    assert census._latest_archive_daily_receipt(tmp_path) == report

    # Wrong schema and malformed JSON fail loudly via SourceError (never returning None silently).
    path.write_text(json.dumps({**report, "schema": "archive-daily-receipt/99"}), encoding="utf-8")
    with pytest.raises(census.SourceError, match="unexpected archive receipt schema"):
        census._latest_archive_daily_receipt(tmp_path)
    path.write_text("{not JSON", encoding="utf-8")
    with pytest.raises(census.SourceError, match="json_unreadable"):
        census._latest_archive_daily_receipt(tmp_path)


@pytest.mark.parametrize("payload", ["{not JSON", "[]", "{}", '{"repository": ""}', '{"repository": "relative/repo"}'])
def test_existing_invalid_export_settings_raise_loudly(tmp_path, payload):
    settings = tmp_path / "export.json"
    settings.write_text(payload, encoding="utf-8")
    spec = {"settings_path": str(settings), "default_path": str(tmp_path / "stale-repository")}
    with pytest.raises(census.SourceError, match="export_settings_unreadable"):
        census._nexus_repo_path(spec, tmp_path)


def test_export_settings_absent_default_and_valid_repository(tmp_path):
    settings = tmp_path / "export.json"
    default = tmp_path / "default-repository"
    relocated = tmp_path / "relocated-repository"
    spec = {"settings_path": str(settings), "default_path": str(default)}
    assert census._nexus_repo_path(spec, tmp_path) == default
    settings.write_text(json.dumps({"repository": str(relocated)}), encoding="utf-8")
    assert census._nexus_repo_path(spec, tmp_path) == relocated


@pytest.mark.parametrize("schema", ["backup-health/2", None])
def test_backup_success_reads_only_valid_health_v2_tiers(tmp_path, schema):
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    health = {
        "schema_version": 2,
        "tiers": {
            "15m": {"last_outcome": "ok", "last_good_at": "2026-12-11T12:00:00Z"},
            "library": {"last_outcome": "degraded", "last_good_at": "2026-12-11T11:00:00Z"},
            "6h": {"last_outcome": "red", "last_good_at": "2026-12-11T10:00:00Z"},
        },
    }
    if schema is not None:
        health["schema"] = schema
    (receipts / "health.json").write_text(json.dumps(health), encoding="utf-8")
    assert census._backup_success({"local_root": str(tmp_path)}) == {
        "15m": census.epoch("2026-12-11T12:00:00Z"),
        "library": census.epoch("2026-12-11T11:00:00Z"),
    }


@pytest.mark.parametrize(
    "payload, raises",
    [
        (None, False),
        ("{bad JSON", True),
        ('{"schema": "backup-health/99", "tiers": {"15m": {"last_outcome": "ok", "last_good_at": "2026-12-11T12:00:00Z"}}}', True),
        ('{"schema_version": 1, "tiers": {"15m": {"last_outcome": "ok", "last_good_at": "2026-12-11T12:00:00Z"}}}', True),
    ],
)
def test_backup_success_missing_or_wrong_schema_has_no_legacy_fallback(tmp_path, monkeypatch, payload, raises):
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    (receipts / "library-old.json").write_text(json.dumps({"outcome": "ok", "started_at": 1000.0}), encoding="utf-8")
    if payload is not None:
        (receipts / "health.json").write_text(payload, encoding="utf-8")
    import oc_backup
    monkeypatch.setattr(oc_backup, "list_snapshots", lambda *a, **kw: pytest.fail("legacy snapshot fallback ran"))
    if raises:
        with pytest.raises(census.SourceError, match="json_unreadable"):
            census._backup_success({"local_root": str(tmp_path)})
    else:
        assert census._backup_success({"local_root": str(tmp_path)}) == {}


def test_backup_config_uses_catalog_directly(monkeypatch):
    from backup import catalog
    sentinel = SimpleNamespace(local_root=Path("/unused"))
    calls = []
    monkeypatch.setattr(catalog, "load_catalog", lambda *a, **kw: calls.append(True) or sentinel)
    assert census._backup_config() is sentinel
    assert calls == [True]


@pytest.mark.parametrize("group", ["N", "P"])
def test_dynamic_tables_preserve_engine_and_memory_claims_groups(tmp_path, monkeypatch, group):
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
    monkeypatch.setenv("OC_BACKUP_CONFIG", str(config_path))
    result = census.tables(
        {"id": f"store:{group}", "backup_group": group},
        backup_config=raw,
        cache=tmp_path / "cache",
    )
    assert result["backup_group"] == group
    assert any(row["name"] == "preserved" for row in result["tables"])
    assert list((tmp_path / "cache").iterdir()) == []


def test_census_config_preserves_group_declarations_and_retires_past_grace():
    data = json.loads((ROOT / "config/census.json").read_text(encoding="utf-8"))
    rows = {row["id"]: row for row in data["lines"]}
    assert rows["store:engine"]["backup_group"] == "N"
    assert rows["store:memory-claims"]["backup_group"] == "P"
    assert "memory:past-grace" not in rows
    assert "store:host" not in rows
    assert "store:rows" not in rows
