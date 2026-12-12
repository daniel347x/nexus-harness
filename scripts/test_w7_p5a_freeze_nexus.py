"""Immutable W7-P5a acceptance tests: rev 4 §4.5.3–4 and §9.5."""
from __future__ import annotations

import argparse
import ast
import asyncio
from contextlib import contextmanager
import copy
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_freeze
import oc_meta
from engine.meta import views


PROGRAM = "[ap:W7P5A1]"
SOCKET = "[ap:W7SOCK]"
ROOT_ID = "10000000-0000-4000-8000-000000000001"
CHILD_ID = "20000000-0000-4000-8000-000000000002"
MOVED_ID = "30000000-0000-4000-8000-000000000003"
DURABILITY = {
    "infrastructure_error", "incident_unpersisted", "escalations_pending", "recovery_failed",
    "input_undelivered", "uncertain_input", "delivery_incomplete", "writer_stalled", "writer_behind",
}


def adapter():
    assert importlib.util.find_spec("nexus_adapter") is not None, "W7 requires nexus_adapter"
    return importlib.import_module("nexus_adapter")


def answer(*, data=None, items=(), error=None, coverage=None, cursor=None):
    return {"ok": error is None, "as_of": 1000.0, "coverage": coverage or {
        "store": "ok", "index": "ok", "workflowy": "ok",
        "claude": "ok", "antigravity": "ok", "opencode": "ok"},
        "stale": [], "data": data, "items": list(items), "error": error,
        "has_more": cursor is not None, "next_cursor": cursor}


def session(sid="ses_w7", *, state="open", phase="done", end_reason=None, codes=(), blockers=(), occupied=False):
    backend = "claude" if sid.startswith("cc-") else "antigravity" if sid.startswith("agy-") else "opencode"
    return {"id": sid, "backend": backend, "program": PROGRAM, "socket": SOCKET, "kind": "seat", "role": "worker",
            "state": state, "phase": phase, "end_reason": end_reason, "socket_occupied": occupied,
            "turn_live": phase in {"starting", "running"},
            "assessment": {"observation": {"status": "current"},
                           "diagnostics": {"codes": list(codes)},
                           "work": {"settlement_blockers": list(blockers)}}}


class FreezeRoom:
    """Wire inputs to production live_sessions and the real typed-coverage bridge."""
    def __init__(self, rows=(), *, states=None, incomplete=False, keeper_stale=False, durability="ok",
                 tenures=(), missing=(), watched=()):
        self.rows, self.tenure_rows, self.missing = list(rows), list(tenures), set(missing)
        self.calls, self.watched = [], set(watched)
        self.cov = {key: views.coverage_entry("ok") for key in
                    ("claude", "antigravity", "opencode", "workflowy", "index", "linked", "store")}
        for key, value in (states or {}).items():
            self.cov[key] = views.coverage_entry(value)
        self.incomplete = incomplete
        self.keeper_stale, self.durability = keeper_stale, durability
        self.meta = SimpleNamespace(
            _coverage=lambda: copy.deepcopy(self.cov),
            _listing=self.listing, _linked=lambda rich: copy.deepcopy(self.cov["linked"]),
            session=lambda sid, **kw: SimpleNamespace(state=SimpleNamespace(
                value="waiting" if sid in self.watched else "done")),
        )

    def listing(self, rich):
        if self.incomplete:
            rich["opencode"] = {**rich["opencode"], "incomplete": True, "floor": 123.0}
        return rich

    def health(self):
        self.calls.append(("health",))
        return answer(data={"keeper": {"present": True, "stale": self.keeper_stale},
                            "closes": {"host_durability": {"status": self.durability}}})

    def program(self, handle, **kwargs):
        self.calls.append(("program", handle, kwargs))
        page = self.rows[1:] if kwargs.get("cursor") else self.rows[:1]
        cursor = "second" if len(self.rows) > 1 and not kwargs.get("cursor") else None
        return answer(data={"program": PROGRAM}, items=copy.deepcopy(page), cursor=cursor,
                      coverage={key: value["state"] for key, value in self.cov.items()})

    def tenures(self, handle, **kwargs):
        self.calls.append(("tenures", handle, kwargs))
        page = self.tenure_rows[1:] if kwargs.get("cursor") else self.tenure_rows[:1]
        cursor = "tenure second" if len(self.tenure_rows) > 1 and not kwargs.get("cursor") else None
        return answer(items=page, cursor=cursor)

    def session(self, sid, **kwargs):
        self.calls.append(("session", sid))
        if sid in self.missing:
            return answer(error={"code": "not_found", "message": "No indexed session"})
        return answer(data=next((copy.deepcopy(row) for row in self.rows if row["id"] == sid), None))


def install(monkeypatch, room):
    @contextmanager
    def open_room(*args, **kwargs):
        yield room
    monkeypatch.setattr(oc_meta, "open_room", open_room)
    original = oc_meta._room_typed_coverage
    bridge = []

    def typed(room, envelopes, **kwargs):
        bridge.append(kwargs)
        return original(room, envelopes, **kwargs)

    monkeypatch.setattr(oc_meta, "_room_typed_coverage", typed)
    import oc_claude
    import oc_agy
    import oc_client

    def forbidden(*args, **kwargs):
        raise AssertionError("private runtime reads are forbidden; Room already owns these facts")

    monkeypatch.setattr(oc_claude, "connect", forbidden)
    monkeypatch.setattr(oc_agy, "connect", forbidden)
    monkeypatch.setattr(oc_client, "oc_running_shells", forbidden)
    return bridge


@pytest.mark.parametrize("sid", ["cc-w7-active", "agy-w7-active", "ses_w7_active"])
def test_active_turns_use_room_across_all_three_runtimes(monkeypatch, sid):
    room = FreezeRoom([session(sid, phase="running")])
    bridge = install(monkeypatch, room)
    result = oc_freeze.live_sessions(PROGRAM)
    assert result["readable"] is True and result["hold_codes"] == set()
    assert result["sessions"][0]["live"] is True and result["sessions"][0]["why"] == "turn running"
    assert bridge and bridge[-1].get("listing") is True and bridge[-1].get("include_linked") is True
    assert any(call[0] == "health" for call in room.calls)
    assert any(call[0] == "tenures" for call in room.calls)


@pytest.mark.parametrize("state", ["open", "ended"])
def test_incident_unpersisted_alone_holds_socket_without_infrastructure_error(monkeypatch, state):
    row = session("cc-w7-incident", state=state, phase="gone" if state == "ended" else "done",
                  codes=["incident_unpersisted"])
    assert row["assessment"]["diagnostics"]["codes"] == ["incident_unpersisted"]
    install(monkeypatch, FreezeRoom([row]))
    result = oc_freeze.live_sessions(PROGRAM)
    assert result["readable"] is True
    [held] = result["sessions"]
    assert held["live"] is True and held["why"].startswith("unclear")
    assert "incident_unpersisted" in held["why"]


@pytest.mark.parametrize("code", sorted(DURABILITY))
@pytest.mark.parametrize("end_reason", ["forgotten", "trimmed"])
def test_every_cf20_fault_precedes_ended_without_an_end_reason_exemption(monkeypatch, code, end_reason):
    row = session("agy-w7-ended", state="ended", phase="gone", end_reason=end_reason, codes=[{"code": code}])
    install(monkeypatch, FreezeRoom([row]))
    result = oc_freeze.live_sessions(PROGRAM)
    assert result["readable"] is True and result["hold_codes"] == set()
    assert result["sessions"][0]["live"] is True
    assert result["sessions"][0]["why"].startswith("unclear")
    assert code in result["sessions"][0]["why"]


@pytest.mark.parametrize("end_reason, codes", [
    ("forgotten", []), ("trimmed", []), ("forgotten", ["turn_interrupted_by_exit"]),
])
def test_clean_ended_and_verified_neon_interrupted_turn_are_not_durability_holds(monkeypatch, end_reason, codes):
    row = session("agy-w7-clean", state="ended", phase="gone", end_reason=end_reason, codes=codes)
    row["durability"] = "verified"
    install(monkeypatch, FreezeRoom([row]))
    result = oc_freeze.live_sessions(PROGRAM)
    assert result["readable"] is True and result["sessions"][0]["live"] is False
    assert result["sessions"][0]["why"] == "landed, nothing pending"


@pytest.mark.parametrize("blocker, why", [
    ("work_running", "background work pending"), ("pending_inputs", "input unanswered"),
    ("recovery", "recovery pending"), ("work_unknown", "unclear"),
    ("episode_unknown", "unclear"), ("wake_unknown", "unclear"),
])
def test_assessment_shells_inputs_recovery_and_unknown_work_are_not_lost(monkeypatch, blocker, why):
    row = session(blockers=[{"code": blocker}])
    install(monkeypatch, FreezeRoom([row]))
    result = oc_freeze.live_sessions(PROGRAM)
    assert result["readable"] is True and result["sessions"][0]["live"] is True
    assert result["sessions"][0]["why"].startswith(why)


def test_socket_occupancy_watch_wait_manager_exclusion_and_paging(monkeypatch):
    rows = [session("ses_occupied", occupied=True), session("ses_watch"),
            {**session("cc-manager", phase="running"), "role": "manager"}]
    room = FreezeRoom(rows, watched=["ses_watch"])
    install(monkeypatch, room)
    result = oc_freeze.live_sessions(PROGRAM)
    assert result["readable"] is True
    assert {row["id"] for row in result["sessions"]} == {"ses_occupied", "ses_watch"}
    assert all(row["live"] for row in result["sessions"])
    assert any(call[0] == "program" and call[2].get("cursor") == "second" for call in room.calls)
    assert all(call[2].get("sessions") is True and call[2].get("include_history") is True
               for call in room.calls if call[0] == "program")


@pytest.mark.parametrize("backend", ["claude", "antigravity", "opencode"])
@pytest.mark.parametrize("state", ["silent", "not_offered"])
def test_silent_or_unoffered_backend_is_host_unreachable(monkeypatch, backend, state):
    install(monkeypatch, FreezeRoom([session()], states={backend: state}))
    result = oc_freeze.live_sessions(PROGRAM)
    assert result["readable"] is False and result["hold_codes"] == {"host_unreachable"}


@pytest.mark.parametrize("fault", ["stale backend", "unknown backend", "stopped keeper", "incomplete backfill",
                                   "unhealthy durability", "missing index", "stale linked"])
def test_stale_keeper_incomplete_backfill_and_durability_are_typed_unclear_holds(monkeypatch, fault):
    kwargs = {
        "stale backend": {"states": {"opencode": "stale"}},
        "unknown backend": {"states": {"claude": "unknown"}},
        "stopped keeper": {"keeper_stale": True},
        "incomplete backfill": {"incomplete": True},
        "unhealthy durability": {"durability": "unhealthy"},
        "missing index": {"states": {"index": "not_indexed"}},
        "stale linked": {"states": {"linked": "stale"}},
    }[fault]
    bridge = install(monkeypatch, FreezeRoom([session()], **kwargs))
    result = oc_freeze.live_sessions(PROGRAM)
    assert result["readable"] is False and result["hold_codes"] == {"live_sessions_unclear"}
    assert bridge[-1].get("listing") is True and bridge[-1].get("include_linked") is True


@pytest.mark.parametrize("degraded", [False, True])
def test_archived_tenure_not_found_is_ended_only_after_complete_coverage(monkeypatch, degraded):
    room = FreezeRoom([], tenures=[{"session": "cc-old", "number": 1, "state": "ended"},
                                  {"session": "ses_old", "number": 2, "state": "ended"}],
                      missing=["cc-old", "ses_old"], incomplete=degraded)
    install(monkeypatch, room)
    result = oc_freeze.live_sessions(PROGRAM)
    assert result["readable"] is (not degraded)
    assert {row["id"] for row in result["sessions"]} == {"cc-old", "ses_old"}
    assert all(row["live"] is degraded for row in result["sessions"])
    if degraded:
        assert all(row["why"].startswith("unclear") for row in result["sessions"])
    assert any(call[0] == "tenures" and call[2].get("cursor") == "tenure second" for call in room.calls)


def saved_snapshot(*, version=1):
    return {"snapshot_schema_version": version, "epoch_number": 7, "epoch_id": "epoch-7",
            "snapshot_timestamp": "2026-12-10T12:00:00Z", "inventory_complete": True,
            "nodes_export": {"nodes": [
                {"id": ROOT_ID, "name": PROGRAM + " Program #prog-root", "note": "", "parent_id": None,
                 "priority": 0, "created_at": 1, "modified_at": 1},
                {"id": CHILD_ID, "name": "Retained anchor", "note": "", "parent_id": ROOT_ID,
                 "priority": 0, "created_at": 1, "modified_at": 1},
                {"id": MOVED_ID, "name": "Moved record", "note": "", "parent_id": ROOT_ID,
                 "priority": 1, "created_at": 1, "modified_at": 1},
            ]}}


def runtime_files(tmp_path):
    runtime = tmp_path / "runtime"
    manifest = runtime / "cartographer_jobs/.coherence" / ("a" * 32) / "manifest.json"
    manifest.parent.mkdir(parents=True)
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(saved_snapshot()))
    manifest.write_text(json.dumps({"schema_version": 1, "base_snapshot_path": str(path), "epoch_number": 7}))
    return runtime, path


def spy_adapter(monkeypatch, module, name):
    owner = adapter()
    original = getattr(owner, name)
    calls = []

    def observed(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    for alias, value in list(vars(module).items()):
        if value is original:
            monkeypatch.setattr(module, alias, observed)
    monkeypatch.setattr(owner, name, observed)
    return calls


def test_records_read_snapshot_cache_parse_count_and_release_before_parse(tmp_path, monkeypatch):
    owner = adapter()
    from engine.meta import records
    import oc_archive
    runtime, path = runtime_files(tmp_path)
    monkeypatch.setattr(owner, "runtime_path", lambda **kw: runtime)
    monkeypatch.setattr(oc_archive, "runtime_path", lambda: runtime)
    if getattr(records, "runtime_path", None) is not None:
        monkeypatch.setattr(records, "runtime_path", lambda: runtime)
    cache, counts = {}, []
    original = json.loads

    def count(data, *args, **kwargs):
        text = data.decode("utf-8-sig") if isinstance(data, bytes) else data
        if '"nodes_export"' in text:
            assert cache == {}, "release the previous large list before parsing its replacement"
            counts.append(text)
        return original(data, *args, **kwargs)

    calls = spy_adapter(monkeypatch, records, "read_manifest_snapshot")
    monkeypatch.setattr(json, "loads", count)
    first = records.read_snapshot(_cache=cache)
    second = records.read_snapshot(_cache=cache)
    assert first[0] == second[0] == path and first[1] is second[1]
    assert len(counts) == 1 and calls
    value = saved_snapshot()
    value["nodes_export"]["nodes"][1]["name"] = "A longer changed record"
    path.write_text(json.dumps(value))
    third = records.read_snapshot(_cache=cache)
    assert third[1][1]["name"] == "A longer changed record" and len(counts) == 2


def test_measure_inventory_and_attestation_use_the_strict_adapter(tmp_path, monkeypatch):
    import oc_archive
    import oc_archive_inventory as inventory
    import oc_archive_cut as cut
    runtime, _ = runtime_files(tmp_path)
    measured = spy_adapter(monkeypatch, oc_archive, "read_manifest_snapshot")
    assert oc_archive.measure_cache(runtime)["nodes"] == 3
    assert measured
    projected = spy_adapter(monkeypatch, inventory, "parse_inventory_snapshot")
    value = saved_snapshot()
    assert inventory.inventory_from_snapshot(value, PROGRAM, ("#wfy-ns",))["root"]["uuid"] == ROOT_ID
    assert projected
    attested = spy_adapter(monkeypatch, cut, "parse_inventory_snapshot")
    event = cut.attest_placements(value, PROGRAM, "dock", [MOVED_ID],
                                 cut_ats=["2026-12-11T19:00:00Z"])
    assert event["placements"][0]["root"] == MOVED_ID
    assert attested
    value["snapshot_schema_version"] = 2
    with pytest.raises(ValueError):
        inventory.inventory_from_snapshot(value, PROGRAM, ("#wfy-ns",))


def test_inventory_out_runs_production_cli_path_and_stamps_version(tmp_path, monkeypatch):
    import oc_archive_cut as cut
    import oc_archive_inventory as inventory
    from test_oc_archive_frozen import ripe_facts
    value = saved_snapshot()
    terrain = inventory.inventory_from_snapshot(value, PROGRAM, ("#wfy-ns",))
    root = terrain["root"]
    root["_snapshot_records"] = value["nodes_export"]["nodes"]

    class OfflineWorkflowy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    async def read_program(*args, **kwargs):
        return root, {}, terrain["rows"], {}

    async def facts(*args, **kwargs):
        return ripe_facts([])

    monkeypatch.setattr(cut, "Workflowy", OfflineWorkflowy)
    monkeypatch.setattr(cut, "read_program", read_program)
    monkeypatch.setattr(cut, "read_facts", facts)
    target = tmp_path / "inventory.json"
    args = argparse.Namespace(program=PROGRAM, apply=False, list=False, move_root_to=None,
                              inventory_out=target, dock_tags=None, scry_dir=tmp_path / "scry")
    assert asyncio.run(cut.run(args)) == 0
    assert json.loads(target.read_text())["snapshot_schema_version"] == 1


def test_conductor_nested_archive_evidence_and_snapshot_witness_use_adapter(tmp_path, monkeypatch):
    import conductor_bookkeeping as bookkeeping
    value = saved_snapshot()
    archive_path, snapshot_path = tmp_path / "archive.json", tmp_path / "inventory.json"
    header = {"root_ids": [CHILD_ID], "exported_at": "2026-12-10T13:00:00Z"}
    archive_path.write_text(json.dumps({"archive": header, "nodes": [value["nodes_export"]["nodes"][1]]}))
    snapshot_path.write_text(json.dumps(value))
    archive_calls = spy_adapter(monkeypatch, bookkeeping, "parse_archive_export")
    snapshot_calls = spy_adapter(monkeypatch, bookkeeping, "parse_inventory_snapshot")
    row = {**value["nodes_export"]["nodes"][1], "_nexus_archive": {
        "archive_root": CHILD_ID, "archive_file": str(archive_path), "exported_at": header["exported_at"]}}
    placement = {"original_parent": ROOT_ID, "after": CHILD_ID, "before": None}
    events = [{"evidence": {"snapshot": str(snapshot_path),
                            "sha256": hashlib.sha256(snapshot_path.read_bytes()).hexdigest()}}]
    placements = {MOVED_ID: [{"dock": "dock", "position": 0, "placement": placement}]}
    result = bookkeeping._retained_anchor_order([row], events, ROOT_ID, PROGRAM, placements)
    assert result[CHILD_ID]["unavailable"] == []
    assert result[CHILD_ID]["witnesses"][0]["snapshot"] == str(snapshot_path)
    assert archive_calls and snapshot_calls


def test_explicit_records_snapshot_envelopes_are_strict(tmp_path):
    owner = adapter()
    from engine.meta import records
    path = tmp_path / "explicit.json"
    path.write_text(json.dumps(saved_snapshot()))
    assert len(records.read_snapshot(path)[1]) == 3
    path.write_text(json.dumps({"archive": {}, "nodes": [{"id": "a"}]}))
    assert records.read_snapshot(path)[1] == [{"id": "a"}]
    path.write_text(json.dumps({"nodes": [{"id": "a"}]}))
    with pytest.raises(owner.NexusAdapterError):
        records.read_snapshot(path)


@pytest.mark.parametrize("hold_code", ["host_unreachable", "live_sessions_unclear"])
def test_read_facts_and_real_plan_keep_the_typed_live_hold(monkeypatch, hold_code):
    import oc_archive_cut as cut
    from test_oc_archive_frozen import ROOT, ripe_facts
    facts = ripe_facts([])["freeze"]
    async def program_facts(*args, **kwargs):
        return facts
    async def sockets(*args, **kwargs):
        return {"ids": {}, "unresolved": []}
    monkeypatch.setattr(oc_freeze, "program_facts", program_facts)
    monkeypatch.setattr(oc_freeze, "live_sockets", sockets)
    monkeypatch.setattr(oc_freeze, "live_sessions", lambda *a, **kw: {
        "readable": False, "sessions": [], "notes": ["A typed coverage failure"], "hold_codes": {hold_code}})
    monkeypatch.setattr(cut, "_all_room_tenures", lambda *a, **kw: [])
    bundle = asyncio.run(cut.read_facts(None, PROGRAM, copy.deepcopy(ROOT), [], {}))
    plan = cut.plan_cut(copy.deepcopy(ROOT), [], bundle, interface={})
    assert hold_code in {row["kind"] for row in plan["hold_records"]}


def test_measure_uses_declared_program_tag_and_inventory_uses_dock_vocabulary(tmp_path, monkeypatch):
    adapter()
    assert importlib.util.find_spec("record_kinds") is not None
    assert importlib.util.find_spec("nexus_vocab") is not None
    import record_kinds
    import nexus_vocab
    import oc_archive
    runtime, path = runtime_files(tmp_path)
    data = json.loads(path.read_text())
    data["nodes_export"]["nodes"][0]["name"] = PROGRAM + " Program #custom-program-root"
    path.write_text(json.dumps(data))
    calls = []
    original = record_kinds.program_root_tag
    value = lambda **kw: calls.append("program tag") or "custom-program-root"
    for alias, found in list(vars(oc_archive).items()):
        if found is original:
            monkeypatch.setattr(oc_archive, alias, value)
    monkeypatch.setattr(record_kinds, "program_root_tag", value)
    result = oc_archive.measure_cache(runtime)
    assert result["kinds"]["programs"]["roots"] == 1
    assert "program tag" in calls
    # The measurement classifies by program and fixed container IDs; it has no
    # Dock decision to make. Verify the Dock owner, not an unasked extra read.
    import oc_archive_inventory as inventory
    tree = ast.parse(Path(inventory.__file__).read_text())
    assert any(isinstance(node, ast.Call) and (
        isinstance(node.func, ast.Name) and node.func.id == "load_dock_vocabulary"
        or isinstance(node.func, ast.Attribute) and node.func.attr == "load_dock_vocabulary")
               for node in ast.walk(tree))
