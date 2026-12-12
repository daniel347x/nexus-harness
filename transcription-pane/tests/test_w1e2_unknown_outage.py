"""Hub authority over native OpenCode enrichment, including cold and established outages."""
import scratch_settings
from dataclasses import replace

import pytest

from test_w1e_guard7_and_cards import PROGRAM, T0, execution, room_app
from test_universe_inventory import FakeOpenCode as InventoryOpenCode, session as native_session
from test_opencode_activity import FakeOpenCode as ActivityOpenCode, step, tool
from engine.meta import index
from opencode_programs import OpenCodePrograms, Unavailable, opencode_evidence
from app_room_hub import AppRoomHub, HubSnapshot, set_hub
from engine.mark import MarkStore
from engine.prog import ProgRecords


def native_row(sid, *, days=1, core=None):
    row = native_session(1, days=days, core=core)
    row.update(id=sid, title="Native display for " + sid, agent="quick-worker",
               model={"providerID": "openai", "id": "fixture-model"},
               directory="/fixture/worker", cost=1.25)
    return row


class NativeSources:
    """Independent inventory and activity fixtures at the native HTTP boundary."""
    def __init__(self, rows, *, active=(), shell_ids=()):
        self.inventory = InventoryOpenCode(rows)
        self.activity = ActivityOpenCode(
            active=active,
            pages={sid: [step("msg_" + sid, [tool("call_" + sid, created=T0 - 30)], created=T0 - 31)]
                   for sid in active},
            shells={"/fixture/worker": [
                {"id": "sh_fixture%04d" % n, "status": "running", "command": "long native watcher",
                 "metadata": {"sessionID": sid}, "time": {"started": (T0 - 30) * 1000}}
                for n, sid in enumerate(shell_ids)]},
            locations=["/fixture/worker"])
        self.inventory_failure = None

    def __call__(self, path, timeout, *, raw=False):
        if path.startswith("/api/session?"):
            if self.inventory_failure:
                raise Unavailable(self.inventory_failure)
            return self.inventory(path, timeout)
        return self.activity(path, timeout, raw=raw)


def reader_for(rig, source, *, spawn=lambda work: work(), places=None):
    MarkStore(rig.writer).admit_fresh(ts=T0)
    ProgRecords.ensure(rig.writer)
    ProgRecords(rig.writer).mark_migrated(at=T0)
    hub = AppRoomHub(rig.path, cards=rig.cards, clock=lambda: rig.now)
    set_hub(hub)
    assert hub._lap().status == "ready", hub.snapshot().reasons
    reader = OpenCodePrograms(request=source, clock=lambda: rig.now, spawn=spawn,
                              universe_state=rig.evidence, places=places, hub=hub)
    reader._follow_once()
    return reader


def evidence_rows(rig):
    return {row["key"]: row for row in rig.evidence.snapshot()[1] if row.get("key", "").startswith("opencode:")}


def assert_activity_omits(answer, sid):
    assert answer["status"] == "complete"
    assert sid not in answer["active"]
    assert sid not in {row["id"] for row in answer["sessions"]}


@pytest.mark.parametrize("fault", ["missing_card", "unknown_card", "silent_backend"])
def test_room_unknown_overrides_native_busy_shells_and_activity_across_all_faults(room_app, fault):
    rig = room_app
    rig.program()
    known, unknown = execution("opencode", 201), execution("opencode", 202)
    rig.session(known, phase="running")
    rig.session(unknown, program=None, created=T0 - 200 * 86400,
                card=fault != "missing_card", phase="unknown" if fault == "unknown_card" else "running")
    if fault == "silent_backend":
        with rig.writer.write("meta") as tx:
            index.set_silent(tx, "opencode", "Fixture source is silent", now=T0)
    native = native_row(unknown, days=200)
    source = NativeSources([native_row(known, core="PROG01"), native],
                           active=[known, unknown], shell_ids=[known, unknown])
    reader = reader_for(rig, source)
    cold = reader.activity()
    assert_activity_omits(cold, unknown)
    answer = reader.programs(view="all")
    rows = {row["id"]: row for row in answer["sessions"]}
    row = rows[unknown]
    assert not row["busy"] and not row["waiting"]
    assert {key: row[key] for key in ("title", "agent", "directory", "cost")} == {
        key: native[key] for key in ("title", "agent", "directory", "cost")}
    assert row["model"] == "openai/fixture-model"
    assert evidence_rows(rig)["opencode:" + unknown]["live"] is False
    assert opencode_evidence([{**row, "busy": True, "waiting": True}], unknown_ids={unknown})[0]["live"] is False
    assert_activity_omits(reader.activity(), unknown)
    assert unknown not in {row["id"] for row in reader.programs(view="week")["sessions"]}
    if fault == "silent_backend":
        assert_activity_omits(cold, known)
    else:
        assert rows[known]["busy"] is True and known in cold["active"]


def test_native_http_outage_retains_room_only_rows_with_http_degraded_and_no_fabricated_model(room_app):
    rig = room_app
    rig.program()
    sid = execution("opencode", 211)
    rig.session(sid, phase="running", title="Room display")
    source = NativeSources([native_row(sid, core="WRONG1")])
    source.inventory_failure = "OpenCode unreachable"
    reader = reader_for(rig, source)
    answer = reader.programs(view="all")
    assert answer["status"] == "complete" and answer["httpDegraded"]
    row, = answer["sessions"]
    assert row["id"] == sid and row["program"] == "PROG01"
    assert row["title"] == "Room display" and "model" not in row and "agent" not in row


def test_native_only_sessions_are_excluded_without_a_request_thread_engine_read(room_app, monkeypatch):
    from engine.store import Store
    rig = room_app
    rig.program()
    indexed, native_only = execution("opencode", 220), execution("opencode", 221)
    rig.session(indexed, phase="running")
    reader = reader_for(rig, NativeSources(
        [native_row(sid, core="PROG01") for sid in (indexed, native_only)],
        active=[indexed, native_only], shell_ids=[native_only]))
    monkeypatch.setattr(Store, "reader", lambda *a, **k: pytest.fail("an observer opened an engine reader"))
    assert_activity_omits(reader.activity(), native_only)
    assert {row["id"] for row in reader.programs(view="all")["sessions"]} == {indexed}


@pytest.mark.parametrize("reason", ["a raised read failed", "a non-raising error envelope", "a partial page failed"])
def test_cold_hub_unavailable_never_falls_back_to_native_http(tmp_path, reason):
    hub = AppRoomHub(tmp_path / "missing.sqlite3")
    hub._publish(HubSnapshot(as_of=1, reasons=(reason,)))
    def forbidden(*args, **kwargs):
        pytest.fail("a cold engine outage fell back to native HTTP")
    reader = OpenCodePrograms(request=forbidden, hub=hub)
    try:
        result = reader.programs(view="all")
        assert result["status"] == "unavailable" and result["sessions"] == []
        assert reason in result["error"]
        assert reader.activity()["status"] == "unavailable"
    finally:
        reader.close()


def test_established_hub_outage_keeps_visible_rows_only_as_unavailable_and_recovers(room_app):
    rig = room_app
    rig.program()
    sid = execution("opencode", 240)
    rig.session(sid, phase="running")
    reader = reader_for(rig, NativeSources([native_row(sid, core="PROG01")], active=[sid]))
    first = reader.programs(view="all")
    assert first["status"] == "complete"
    saved = reader.hub.snapshot()
    reader.hub._publish(HubSnapshot(as_of=1, reasons=("engine unavailable",)))
    reader._follow_once()
    bad = reader.programs(view="all")
    assert bad["status"] == "unavailable"
    assert {row["id"] for row in bad["sessions"]} == {sid}
    assert bad["observation"]["status"] == "unavailable"
    assert reader.activity()["status"] == "unavailable"
    reader.hub._publish(saved)
    reader._follow_once()
    assert reader.programs(view="all")["status"] == "complete"


def test_new_hub_generation_moves_busy_waiting_and_evidence_together(room_app):
    rig = room_app
    rig.program()
    sid = execution("opencode", 250)
    rig.session(sid, phase="running")
    reader = reader_for(rig, NativeSources([native_row(sid, core="PROG01")], active=[sid]))
    first = reader.programs(view="all")
    assert first["sessions"][0]["busy"] is True
    assert evidence_rows(rig)["opencode:" + sid]["live"] is True
    rig.session(sid, phase="unknown")
    with rig.writer.write("meta") as tx:
        tx.event("session.changed", at=T0 + 1, session=sid)
    assert reader.hub._lap().status == "ready"
    reader._follow_once()
    current = reader.programs(view="all")
    assert not current["sessions"][0]["busy"] and not current["sessions"][0]["waiting"]
    assert evidence_rows(rig)["opencode:" + sid]["live"] is False
    assert_activity_omits(reader.activity(), sid)
    assert first["sessions"][0]["busy"] is True
