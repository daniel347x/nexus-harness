"""Offline W1E-2 witnesses for Room authority, outage retention and coherent publication."""
import scratch_settings  # noqa: F401 -- isolate App state before imports

from copy import deepcopy
import threading

import pytest

from test_w1e_guard7_and_cards import PROGRAM, T0, execution, room_app
from test_universe_inventory import FakeOpenCode as InventoryOpenCode, session as native_session
from test_opencode_activity import FakeOpenCode as ActivityOpenCode, step, tool
from engine.meta import index
from fixtures.w1_fixtures import make_card1, make_meta_store
import opencode_programs as module
from opencode_programs import OpenCodePrograms, Unavailable, opencode_evidence
import pane_room


def native_row(sid, *, days=1, core=None):
    """Reuse the existing native inventory shape with distinctive display metadata."""
    row = native_session(1, days=days, core=core)
    row.update(id=sid, title="Native display for " + sid, agent="quick-worker",
               model={"providerID": "openai", "id": "fixture-model"},
               directory="/fixture/worker", cost=1.25)
    return row


class NativeSources:
    """Join the existing independent inventory and activity fakes at their HTTP boundary."""

    def __init__(self, rows, *, active=(), shell_ids=()):
        self.inventory = InventoryOpenCode(rows)
        self.activity = ActivityOpenCode(
            active=active,
            pages={sid: [step("msg_" + sid, [tool("call_" + sid, created=T0 - 30)], created=T0 - 31)]
                   for sid in active},
            shells={"/fixture/worker": [
                {"id": "sh_fixture%04d" % n, "status": "running", "command": "long native watcher",
                 "metadata": {"sessionID": sid}, "time": {"started": (T0 - 30) * 1000}}
                for n, sid in enumerate(shell_ids)
            ]},
            locations=["/fixture/worker"],
        )
        self.inventory_failure = None

    def __call__(self, path, timeout, *, raw=False):
        if path.startswith("/api/session?"):
            if self.inventory_failure:
                raise Unavailable(self.inventory_failure)
            return self.inventory(path, timeout)
        return self.activity(path, timeout, raw=raw)


def reader_for(rig, source, *, spawn=lambda work: work(), places=None):
    return OpenCodePrograms(request=source, clock=lambda: rig.now, spawn=spawn,
                            universe_state=rig.evidence, places=places)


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
    known_sid, unknown_sid = execution("opencode", 201), execution("opencode", 202)
    rig.session(known_sid, phase="running")
    # Keep the old unknown unit separate: the recent known program must not admit it by whole-unit windowing.
    rig.session(unknown_sid, program=None, created=T0 - 200 * 86400,
                card=fault != "missing_card", phase="unknown" if fault == "unknown_card" else "running")
    if fault == "silent_backend":
        with rig.writer.write("meta") as tx:
            index.set_silent(tx, "opencode", "Fixture source is silent", now=T0)
    native = native_row(unknown_sid, days=200)
    source = NativeSources([native_row(known_sid, core="PROG01"), native],
                           active=[known_sid, unknown_sid], shell_ids=[known_sid, unknown_sid])
    reader = reader_for(rig, source)
    cold = reader.activity()
    assert reader.cached is None
    assert_activity_omits(cold, unknown_sid)
    assert cold["shellLocations"][0]["status"] == "complete"
    assert any(args == (unknown_sid,) and kw.get("index_only") is True
               for args, kw, _ in rig.calls["session"])
    answer = reader.programs(view="all")
    rows = {row["id"]: row for row in answer["sessions"]}
    unknown = rows[unknown_sid]
    assert unknown["busy"] is False and unknown["waiting"] is False
    assert {key: unknown[key] for key in ("title", "agent", "directory", "cost")} == {
        key: native[key] for key in ("title", "agent", "directory", "cost")
    }
    assert unknown["model"] == "openai/fixture-model"
    assert evidence_rows(rig)["opencode:" + unknown_sid]["live"] is False
    assert opencode_evidence([{**unknown, "busy": True, "waiting": True}],
                             unknown_ids={unknown_sid})[0]["live"] is False
    warm = reader.activity()
    assert_activity_omits(warm, unknown_sid)
    # The overlay is not a mutation of the one-second native cache.
    assert unknown_sid in reader.activity_cached[1]["active"]
    raw_unknown = next(row for row in reader.activity_cached[1]["sessions"] if row["id"] == unknown_sid)
    assert raw_unknown["runningCalls"] and raw_unknown["runningShells"]
    assert warm["observedAt"] == cold["observedAt"]
    assert unknown_sid not in {row["id"] for row in reader.programs(view="week")["sessions"]}
    if fault != "silent_backend":
        assert rows[known_sid]["busy"] is True
        assert known_sid in cold["active"] and known_sid in warm["active"]
        known = next(row for row in warm["sessions"] if row["id"] == known_sid)
        assert known["runningCalls"] and known["runningShells"]
    else:
        assert_activity_omits(warm, known_sid)
        assert rows[known_sid]["busy"] is False and rows[known_sid]["waiting"] is False


def test_native_http_outage_retains_room_only_rows_with_http_degraded_and_no_fabricated_model(room_app):
    rig = room_app
    rig.program()
    parent = execution("antigravity", 210)
    rig.session(parent, kind="conductor", role="conductor")
    ids = [execution("opencode", 211), execution("opencode", 212)]
    for sid in ids:
        rig.session(sid, parent=parent, phase="running", title="Room display for " + sid)
    for fault in ("inventory", "active"):
        source = NativeSources([native_row(sid, core="WRONG1") for sid in ids])
        if fault == "inventory":
            source.inventory_failure = "OpenCode unreachable"
        else:
            source.activity.fail_active = "Active map down"
        # Even an older placement callback loses to the bracketed Room answer.
        reader = reader_for(rig, source, places=lambda wanted: {
            sid: {"program": "[ap:WRONG2]", "parent": execution("claude", 210)} for sid in wanted
        })
        answer = reader.programs(view="all")
        assert answer["status"] == "complete" and answer["httpDegraded"]
        assert answer["read"] == len(ids)
        assert {row["id"] for row in answer["sessions"]} == set(ids)
        for row in answer["sessions"]:
            assert row["id"].startswith("ses_")
            assert row["program"] == "PROG01" and row["parent"] == parent
            assert row["busy"] is False and row["waiting"] is False
            evidence = evidence_rows(rig)["opencode:" + row["id"]]
            assert evidence["parent_key"] == "antigravity:" + parent and evidence["live"] is False
            if fault == "inventory":
                assert "agent" not in row and "model" not in row
                assert row["title"] == "Room display for " + row["id"]
            else:
                assert row["agent"] == "quick-worker" and row["model"] == "openai/fixture-model"
        assert "roomDegraded" not in answer and reader.last_full_scan == rig.now


def test_native_only_sessions_excluded_from_room_inventory_and_activity(room_app, monkeypatch):
    rig = room_app
    rig.program()
    indexed, native_only = execution("opencode", 220), execution("opencode", 221)
    rig.session(indexed, phase="running")
    source = NativeSources([native_row(sid, core="PROG01") for sid in (indexed, native_only)],
                           active=[indexed, native_only], shell_ids=[native_only])
    reader = reader_for(rig, source)
    cold = reader.activity()
    assert_activity_omits(cold, native_only)
    assert indexed in cold["active"]
    assert {row["id"] for row in reader.programs(view="all")["sessions"]} == {indexed}
    assert set(evidence_rows(rig)) == {"opencode:" + indexed}
    assert_activity_omits(reader.activity(), native_only)
    # A single-target read error or unusable card is unknown too, without altering cached native observations.
    real_session = pane_room.Room.session
    for failure in (OSError("Fixture session read failed"), {"data": None}, {"data": {"state": "unknown"}}):
        def unread(room, sid, **kwargs):
            if sid == indexed:
                if isinstance(failure, Exception):
                    raise failure
                return failure
            return real_session(room, sid, **kwargs)
        monkeypatch.setattr(pane_room.Room, "session", unread)
        assert_activity_omits(reader.activity(), indexed)
    monkeypatch.setattr(pane_room.Room, "session", real_session)
    # An idle result has no candidate and must not open Room at all.
    def unexpected_open():
        raise AssertionError("Idle activity must not open Room")
    monkeypatch.setattr(pane_room, "open_room", unexpected_open)
    idle = {"status": "complete", "active": [], "sessions": [], "observedAt": T0}
    assert reader._overlay_activity_unknown(idle) is idle


def test_failed_global_room_drain_without_cache_returns_unavailable_without_empty_complete(room_app, monkeypatch):
    rig = room_app
    rig.program()
    sid = execution("opencode", 230)
    rig.session(sid)
    failures = [
        {"ok": False, "items": [], "error": {"message": "Fixture global drain failed"}},
        {"ok": True, "items": None, "error": {"code": "unknown_coverage", "message": "Fixture coverage is unknown"}},
        OSError("Fixture global read failed"),
    ]
    for failure in failures:
        def failed(*args, **kwargs):
            if isinstance(failure, Exception):
                raise failure
            return [], failure
        monkeypatch.setattr(pane_room, "drain_sessions", failed)
        work = []
        source = NativeSources([native_row(sid, core="PROG01")])
        reader = reader_for(rig, source, spawn=work.append)
        answer = reader.programs(view="all")
        assert answer["status"] == "unavailable" and answer["sessions"] == [] and answer["error"]
        assert rig.evidence.snapshot() == ((), ())
        assert reader.last_full_scan is None and reader._room_unknown == frozenset()
        assert work == [] and source.inventory.calls == []


def test_failed_global_room_drain_with_complete_cache_retains_rows_unknown_set_and_evidence(room_app, monkeypatch):
    rig = room_app
    rig.program()
    known, unknown = execution("opencode", 240), execution("opencode", 241)
    rig.session(known, phase="running")
    rig.session(unknown, program=None, card=False, created=T0 - 200 * 86400)
    source = NativeSources([native_row(known, core="PROG01"), native_row(unknown, days=200)],
                           active=[known, unknown], shell_ids=[unknown])
    reader = reader_for(rig, source)
    reader.activity()
    reader.programs(view="all")
    cached_rows, unknown_ids, last_scan = reader.cached[1]["sessions"], reader._room_unknown, reader.last_full_scan
    before = deepcopy(rig.evidence.snapshot())
    real_drain = pane_room.drain_sessions
    for failure in (
        {"ok": False, "items": [], "error": {"message": "Fixture global drain failed"}},
        {"ok": True, "items": None, "error": {"message": "Fixture coverage is unknown"}},
        OSError("Fixture global read failed"),
    ):
        def failed(*args, **kwargs):
            if isinstance(failure, Exception):
                raise failure
            return [], failure
        monkeypatch.setattr(pane_room, "drain_sessions", failed)
        retained = reader._read(module.LIST_TIMEOUT, full=True)
        assert retained["status"] == "complete" and retained["roomDegraded"]
        assert retained["sessions"] is cached_rows and reader._room_unknown is unknown_ids
        assert reader.last_full_scan == last_scan and rig.evidence.snapshot() == before
        visible = reader.programs(view="all")
        assert {row["id"] for row in visible["sessions"]} == {known, unknown}
        row = next(row for row in visible["sessions"] if row["id"] == unknown)
        assert row["busy"] is False and row["waiting"] is False
        assert evidence_rows(rig)["opencode:" + unknown]["live"] is False
        assert_activity_omits(reader.activity(), unknown)
    monkeypatch.setattr(pane_room, "drain_sessions", real_drain)
    real_program_drain = pane_room.drain_program_sessions
    for failure in ({"ok": False, "items": []}, OSError("Fixture program read failed")):
        def failed_program(*args, **kwargs):
            if isinstance(failure, Exception):
                raise failure
            return None, [], failure
        monkeypatch.setattr(pane_room, "drain_program_sessions", failed_program)
        recovered = reader._read(module.LIST_TIMEOUT, full=True)
        assert recovered["status"] == "complete" and "roomDegraded" not in recovered
        assert {row["id"] for row in recovered["sessions"]} == {known, unknown}
        assert reader._room_unknown == unknown_ids
    monkeypatch.setattr(pane_room, "drain_program_sessions", real_program_drain)
    assert "roomDegraded" not in reader._read(module.LIST_TIMEOUT, full=True)
    assert reader.programs(view="all")["status"] == "complete"


def test_room_pagination_drains_beyond_200_sessions_and_program_members(room_app, monkeypatch):
    # Pin DRAIN_PAGE to 200 so this test exercises multi-page continuation across 205 rows.
    monkeypatch.setattr(pane_room, "DRAIN_PAGE", 200)
    rig = room_app
    rig.program()
    ids = [execution("opencode", 1000 + n) for n in range(205)]
    seed = make_meta_store(sessions=[
        {"id": sid, "program": PROGRAM, "kind": "worker", "role": "worker",
         "created": T0 - n, "recency": T0 - n,
         "facts": {"card1": make_card1(sid, program=PROGRAM, role="worker")}}
        for n, sid in enumerate(ids)
    ], now=T0)
    try:
        rows = [index.session(seed, sid) for sid in ids]
        with rig.writer.write("meta") as tx:
            index.put_sessions(tx, rows)
    finally:
        seed.close()
    reader = reader_for(rig, NativeSources([]))
    rig.clear_calls()
    answer = reader.programs(view="all")
    assert answer["status"] == "complete" and answer["read"] == 205
    assert {row["id"] for row in answer["sessions"]} == set(ids)
    assert all(row["program"] == "PROG01" for row in answer["sessions"])
    global_pages = [(kw, ans) for _, kw, ans in rig.calls["sessions"] if kw.get("backend") == "opencode"]
    program_pages = [(kw, ans) for args, kw, ans in rig.calls["program"] if args == (PROGRAM,)]
    for pages in (global_pages, program_pages):
        assert len(pages) == 2
        assert pages[0][1]["has_more"] is True and pages[0][1]["next_cursor"] is not None
        assert pages[1][0]["cursor"] is not None and pages[1][1]["has_more"] is False
        assert all(kw["limit"] == 200 for kw, _ in pages)
    assert all("index_only" not in kw for _, kw, _ in rig.calls["sessions"])
    assert all(kw.get("sessions") is True and kw.get("index_only") is True for kw, _ in program_pages)


def test_coherent_snapshot_publication_forbids_mixed_generation_busy_waiting_and_live(room_app, monkeypatch):
    rig = room_app
    sid = execution("opencode", 250)
    rig.session(sid, program=None, phase="running")
    source = NativeSources([native_row(sid)], active=[sid], shell_ids=[sid])
    reader = reader_for(rig, source, spawn=lambda work: None)
    reader.activity()
    assert reader.programs(view="all")["sessions"][0]["busy"] is True
    assert evidence_rows(rig)["opencode:" + sid]["live"] is True
    old_rows, old_unknown, old_scan = reader.cached[1]["sessions"], reader._room_unknown, reader.last_full_scan
    rig.now += 1
    rig.session(sid, program=None, phase="unknown")
    snapshot_ready, allow_commit, publish_attempted, committed = (threading.Event() for _ in range(4))
    evidence_entered, allow_evidence, project_entered, allow_project = (threading.Event() for _ in range(4))
    real_publish = reader._publish_snapshot
    real_evidence, real_project = module.opencode_evidence, rig.evidence.project
    failures, answers, threads = [], {}, []

    def delayed_publish(snap):
        assert snap["unknown_ids"] == frozenset({sid})
        snapshot_ready.set()
        assert allow_commit.wait(10), "The test did not release the G2 commit"
        publish_attempted.set()
        result = real_publish(snap)
        committed.set()
        return result

    def delayed_evidence(rows, *, unknown_ids=()):
        if threading.current_thread().name == "older-programs":
            evidence_entered.set()
            assert allow_evidence.wait(10), "The test did not release the G1 evidence"
        return real_evidence(rows, unknown_ids=unknown_ids)

    def delayed_project(*args, **kwargs):
        if threading.current_thread().name == "older-programs":
            project_entered.set()
            assert allow_project.wait(10), "The test did not release the G1 projection"
        return real_project(*args, **kwargs)

    def launch(name, work):
        def run():
            try:
                answers[name] = work()
            except BaseException as error:
                failures.append(error)
        thread = threading.Thread(target=run, name=name, daemon=True)
        threads.append(thread)
        thread.start()
        return thread

    monkeypatch.setattr(reader, "_publish_snapshot", delayed_publish)
    try:
        with reader.lock:
            reader.refreshing = True
        launch("refresh", lambda: reader._refresh(full=True))
        assert snapshot_ready.wait(10)
        # G2 has read unknown, but none of its publication state may leak before commit.
        assert reader.cached[1]["sessions"] is old_rows and reader._room_unknown is old_unknown
        assert reader.last_full_scan == old_scan
        g1 = reader.programs(view="all")
        assert g1["sessions"][0]["busy"] is True and g1["sessions"][0]["waiting"] is False
        assert evidence_rows(rig)["opencode:" + sid]["live"] is True
        monkeypatch.setattr(module, "opencode_evidence", delayed_evidence)
        monkeypatch.setattr(rig.evidence, "project", delayed_project)
        launch("older-programs", lambda: reader.programs(view="all"))
        assert evidence_entered.wait(10)
        # The old call must hold the snapshot lock through evidence publication, not just row copying.
        acquired = reader.lock.acquire(blocking=False)
        if acquired:
            reader.lock.release()
        assert not acquired, "G1 evidence was built after releasing the coherent snapshot lock"
        allow_commit.set()
        assert publish_attempted.wait(10)
        allow_evidence.set()
        assert project_entered.wait(10) and committed.wait(10)
        assert reader._room_unknown == frozenset({sid}) and reader.last_full_scan == rig.now
        assert evidence_rows(rig)["opencode:" + sid]["live"] is False
        fresh = launch("current-programs", lambda: reader.programs(view="all"))
        activity = launch("current-activity", reader.activity)
        fresh.join(10)
        activity.join(10)
        assert not fresh.is_alive() and not activity.is_alive() and not failures
        g2 = answers["current-programs"]["sessions"][0]
        assert g2["busy"] is False and g2["waiting"] is False
        assert_activity_omits(answers["current-activity"], sid)
        allow_project.set()
    finally:
        for gate in (allow_commit, allow_evidence, allow_project):
            gate.set()
        for thread in threads:
            thread.join(10)
    assert not failures and all(not thread.is_alive() for thread in threads)
    assert answers["older-programs"]["sessions"][0]["busy"] is True
    assert evidence_rows(rig)["opencode:" + sid]["live"] is False
