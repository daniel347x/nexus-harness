"""Targeted regressions for the engine mirror step (C1 nested loop, C2 read storm, C3 repair storm).

Proves:
- C1: Keeper's live Workflowy port runs mirror repairs inside ONE asyncio event loop and ONE WorkflowyHTTP
  session per pass (zero nested asyncio.run(), zero unawaited-coroutine RuntimeWarnings, PassDeadline bound).
- C2 + C3: A pass over ~750 backfilled historical programs (ended, sealed, archived, done/halted) performs
  ZERO reads and ZERO edits on them and touches only active unsealed or changed programs, with exact
  per-pass Workflowy call counts strictly bounded.
"""
from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import sys
import warnings
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from engine.meta import Meta  # noqa: E402
from engine.meta.feeds import (  # noqa: E402
    MemoryClaude,
    MemoryHistory,
    MemoryJournal,
    MemoryOpenCode,
    MemoryRecords,
)
from engine.seats import mirror as mirror_module  # noqa: E402
from engine.seats import tenures  # noqa: E402
from test_w4a_seats_tenures_schema import (  # noqa: E402
    AUTH,
    BRIEFS,
    C,
    NOW,
    O,
    P,
    SCOPE,
    legacy_row,
    raw_interface,
    root_note,
    world,
)
from workflowy_invocation import PassDeadline, WorkflowyUnreachable, current_pass_deadline, pass_deadline  # noqa: E402


class _LiveShapedWorkflowyHTTP:
    """Async client matching production oc_common.WorkflowyHTTP (context manager, PassDeadline, live loop checks)."""

    instances: list["_LiveShapedWorkflowyHTTP"] = []

    def __init__(self, notes: dict[str, str], names: dict[str, str], *, fail_on: set[str] | None = None):
        self.notes = notes
        self.names = names
        self.fail_on = set(fail_on or ())
        self.deadline = current_pass_deadline()
        self.entered = 0
        self.exited = 0
        self.active = False
        self.loop_ids: set[int] = set()
        self.reads: list[str] = []
        self.edits: list[str] = []
        self.calls = 0
        self.instances.append(self)

    async def __aenter__(self):
        self.loop_ids.add(id(asyncio.get_running_loop()))
        self.entered += 1
        self.active = True
        return self

    async def __aexit__(self, *exc):
        self.exited += 1
        self.active = False
        return False

    async def read_note(self, handle: str):
        assert self.active, "Live WorkflowyHTTP must be entered via async with before read_note"
        self.loop_ids.add(id(asyncio.get_running_loop()))
        self.calls += 1
        self.reads.append(handle)
        if handle in self.fail_on:
            raise WorkflowyUnreachable("pass deadline reached during read_note")
        return self.names.get(handle, handle), self.notes[handle]

    async def call(self, family: str, verb: str, params: dict | None = None):
        assert self.active, "Live WorkflowyHTTP must be entered via async with before call"
        self.loop_ids.add(id(asyncio.get_running_loop()))
        self.calls += 1
        params = params or {}
        assert (family, verb) == ("node", "edit"), f"unexpected Workflowy call: {family}.{verb}"
        handle = params["node_handle"]
        self.edits.append(handle)
        before = self.notes[handle]
        search, replace = params["note_search"], params["note_replace"]
        assert before.count(search) == 1
        self.notes[handle] = before.replace(search, replace, 1)
        return json.dumps({"success": True})


def _seed_backfilled_history(w, records: MemoryRecords, count: int = 750) -> set[str]:
    """Seed `count` untouched historical backfilled programs across ended, sealed, done, halted, and archived states."""
    historical: set[str] = set()
    with w.store.write("seats") as tx:
        for i in range(count):
            handle = f"[ap:H{i:05d}]"
            scope = f"program:{handle}"
            historical.add(handle)
            # 540 ended-only, 150 sealed-with-open-row, 30 done/halted/paused-with-open-row, 30 archived-with-open-row
            if i < 540:
                state, ending = "ended", "unknown_backfill"
            else:
                state, ending = "open", None
            sid = f"ses_hist_{i:05d}"
            tx.execute(
                "INSERT INTO seats_tenures("
                "scope, role, number, sub_ordinal, title, session, backend, state, ending, "
                "source, version, authority, briefs_json, entry_action, human_present"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (scope, "conductor", 1, "", "Conductor -001", sid, "opencode", state, ending,
                 "backfill", 1, AUTH, json.dumps(BRIEFS), "seeded", 0),
            )
    with w.store.write("meta") as tx:
        for i in range(count):
            handle = f"[ap:H{i:05d}]"
            if i < 540:
                status, kind, name, is_running = "sealed", "quick", f"{handle} historical ended", 0
                records.seals[handle] = {"outcome": "completed", "seal": "[ap:SEAL00]", "sealed_at": NOW * 1000}
            elif i < 690:
                status, kind, name, is_running = "sealed", "quick", f"{handle} historical sealed open", 0
                records.seals[handle] = {"outcome": "completed", "seal": "[ap:SEAL00]", "sealed_at": NOW * 1000}
            elif i < 720:
                status = ("done", "halted")[i % 2]
                kind, name, is_running = "quick", f"{handle} historical {status}", 0
            else:
                status, kind, name, is_running = "done", "full", f"⚠️⚠️⚠️ ARCHIVED NODE: {handle}", 0
            mp_status = status if kind == "quick" else None
            tx.execute(
                "INSERT OR REPLACE INTO meta_programs("
                "handle, core, root_id, name, kind, status, registry, read_at, version, updated_at, records"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (handle, handle[4:-1], f"root-{i:05d}", name, kind, mp_status, "[]", NOW - 1000, 1, NOW - 1000, "{}"),
            )
            summary = {
                "handle": handle, "kind": kind, "name": name, "status": status, "paused": status == "paused",
                "turn_live": False, "quiet_since": None, "counts": {"active_sessions": 0, "open_legs": 0},
                "holder": None,
            }
            summary_json = json.dumps(summary, sort_keys=True, separators=(",", ":"))
            summary_sha = hashlib.sha256(summary_json.encode("utf-8")).hexdigest()
            tx.execute(
                "INSERT OR REPLACE INTO meta_program_summaries("
                "handle, is_running, status, kind, name, paused, turn_live, quiet_since, "
                "active_sessions, open_legs, holder_session, holder_number, holder_status, "
                "summary_json, summary_sha256, coverage_fingerprint, next_transition_at, source_rev, updated_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (handle, is_running, status, kind, name, 1 if status == "paused" else 0, 0, None,
                 0, 0, None, None, "no_row", summary_json, summary_sha, "0" * 64, None, 1, NOW - 1000),
            )
            records.roots[handle] = {"id": f"root-{i:05d}", "name": name, "note": root_note([])}
    return historical


def test_c1_live_workflowy_port_runs_in_single_event_loop_with_zero_warnings(tmp_path, monkeypatch):
    """C1: Keeper's production _mirror_port runs all repairs in one asyncio loop & one WorkflowyHTTP session."""
    import oc_common
    import engine.keeper as keeper_module

    _LiveShapedWorkflowyHTTP.instances.clear()
    with world(tmp_path, monkeypatch) as w:
        p2 = "[ap:W4A002]"
        scope2 = f"program:{p2}"
        w.session(C)
        w.session(O)
        w.bind(C, expect=0)
        tenures.bind(
            w.store, w.roles, scope=scope2, role="conductor", to=O, number=1, expect=0,
            source="launch", authority=AUTH, briefs=BRIEFS, entry_action="seeded", human_present=False, now=NOW,
        )
        notes = {P: root_note([]), p2: root_note([])}
        names = {P: f"{P} PROGRAM · one", p2: f"{p2} PROGRAM · two"}
        monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: _LiveShapedWorkflowyHTTP(notes, names))

        # Construct Keeper with world=None so _mirror_port() uses the real production WorkflowyHTTP path!
        keeper = keeper_module.Keeper(w.store, w.seats, boot_at=None, clock=lambda: NOW)
        keeper.meta.last_mirror_observations = {P: [], p2: []}

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            reach = PassDeadline(25.0, total=60.0)
            with pass_deadline(reach):
                step = keeper._mirror_step(NOW)
            gc.collect()

        unawaited = [item for item in caught if issubclass(item.category, RuntimeWarning)
                     and "was never awaited" in str(item.message)]
        assert unawaited == [], f"Unawaited coroutine warnings leaked: {[str(x.message) for x in unawaited]}"
        assert step["errors"] == [], step
        assert any("repaired 2 root mirror(s)" in line for line in step["did"]), step
        assert [r["number"] for r in raw_interface(notes[P])["sessions"]] == [1]
        assert [r["number"] for r in raw_interface(notes[p2])["sessions"]] == [1]

        # ONE WorkflowyHTTP instance entered ONCE inside ONE event loop, carrying the active PassDeadline!
        assert len(_LiveShapedWorkflowyHTTP.instances) == 1
        client = _LiveShapedWorkflowyHTTP.instances[0]
        assert (client.entered, client.exited) == (1, 1)
        assert len(client.loop_ids) == 1
        assert client.deadline is reach
        assert (len(client.reads), len(client.edits)) == (2, 2)

        # Steady-state second pass: both roots are canonical and synced -> ZERO WorkflowyHTTP sessions opened!
        keeper.meta.last_mirror_observations = {
            P: raw_interface(notes[P])["sessions"],
            p2: raw_interface(notes[p2])["sessions"],
        }
        with pass_deadline(PassDeadline(25.0, total=60.0)):
            second = keeper._mirror_step(NOW + 5)
        assert second["errors"] == [], second
        assert len(_LiveShapedWorkflowyHTTP.instances) == 1, "Canonical steady-state pass must open 0 Workflowy clients"


def test_c2_c3_750_backfilled_historical_programs_get_zero_reads_and_zero_edits(tmp_path, monkeypatch):
    """C2 + C3: a pass with 750 historical backfilled programs never reads or edits them; touches only live/changed."""
    import oc_common
    import engine.keeper as keeper_module

    _LiveShapedWorkflowyHTTP.instances.clear()
    with world(tmp_path, monkeypatch) as w:
        from engine.prog import ProgRecords
        ProgRecords.ensure(w.store)
        ProgRecords(w.store).mark_migrated(at=NOW)
        p_live = P
        p_changed = "[ap:LIVE02]"
        scope_changed = f"program:{p_changed}"

        # Track every single records.root(handle) call Meta makes!
        root_reads: list[str] = []

        class CountingRecords(MemoryRecords):
            def root(self, handle: str):
                root_reads.append(handle)
                return super().root(handle)

        records = CountingRecords()
        historical = _seed_backfilled_history(w, records, count=750)

        # Two live unsealed programs:
        # 1) p_live: post-backfill open tenure (source='launch'), initially missing its root row.
        w.session(C)
        w.bind(C, expect=0)
        # 2) p_changed: backfilled open tenure whose root is ALREADY canonical on Pass 1, then edited on Pass 2.
        w.session(O)
        with w.store.write("seats") as tx:
            tx.execute(
                "INSERT INTO seats_tenures("
                "scope, role, number, sub_ordinal, title, session, backend, state, ending, "
                "source, version, authority, briefs_json, entry_action, human_present"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (scope_changed, "conductor", 1, "", "Conductor -001", O, "opencode", "open", None,
                 "backfill", 1, AUTH, json.dumps(BRIEFS), "seeded", 0),
            )

        notes = {
            p_live: root_note([]),
            p_changed: root_note([legacy_row(1, O, state="running")]),
        }
        names = {
            p_live: f"{p_live} PROGRAM · live active",
            p_changed: f"{p_changed} PROGRAM · live backfilled",
        }
        for handle in (p_live, p_changed):
            records.roots[handle] = {"id": f"root-{handle[4:-1]}", "name": names[handle], "note": notes[handle]}

        claude = MemoryClaude([{
            "id": C, "program": p_live, "role": "conductor", "owner": "host", "state": "ready",
            "busy": False, "generation": 1, "created": NOW - 100, "recency": NOW,
            "labels": {"kind": "conductor", "program": p_live, "lifetime_class": "conductor"},
        }])
        opencode = MemoryOpenCode([{
            "id": O, "agent": "conductor", "title": f"{p_changed}-001 · holder",
            "metadata": {"kind": "conductor", "program": p_changed, "lifetime_class": "conductor"},
            "time": {"created": (NOW - 50) * 1000, "updated": NOW * 1000},
        }])
        journal = MemoryJournal()
        feeds = {"claude": claude, "opencode": opencode, "journal": journal,
                 "records": records, "history": MemoryHistory()}

        monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: _LiveShapedWorkflowyHTTP(notes, names))

        keeper = keeper_module.Keeper(
            w.store, w.seats, boot_at=None, clock=lambda: NOW,
            world={
                "meta": {"feeds": feeds, "snapshot": lambda: (None, [])},
                "wf": lambda: _LiveShapedWorkflowyHTTP(notes, names),
                "ready": lambda: "Offline fixture: no recovery",
                "gone": lambda sid: False,
                "seats": {"holder_live": lambda sid: True,
                          "recover": {"alive": lambda sid: (True, "Fixture session", None),
                                      "wall": lambda *a: None}},
            },
        )
        monkeypatch.setattr(keeper.mail, "spawn", lambda *a, **k: None)

        # Pass 1: p_live is repaired once; p_changed is already canonical (0 mirror reads/edits);
        # ALL 750 historical programs get ZERO reads and ZERO edits!
        pass1 = keeper.run_pass(NOW)
        assert pass1["errors"] == {}, pass1
        assert set(root_reads).isdisjoint(historical), f"Read historical roots: {set(root_reads) & historical}"
        assert set(root_reads) <= {p_live, p_changed}, root_reads
        all_wf_reads = [h for inst in _LiveShapedWorkflowyHTTP.instances for h in inst.reads]
        all_wf_edits = [h for inst in _LiveShapedWorkflowyHTTP.instances for h in inst.edits]
        assert set(all_wf_reads).isdisjoint(historical)
        assert set(all_wf_edits).isdisjoint(historical)
        assert all_wf_reads == [p_live], f"Only unsynced p_live should be read by mirror, got {all_wf_reads}"
        assert all_wf_edits == [p_live], f"Only unsynced p_live should be edited by mirror, got {all_wf_edits}"
        assert [r["number"] for r in raw_interface(notes[p_live])["sessions"]] == [1]

        # Refresh fixture records view of p_live's repaired root for Pass 2.
        records.roots[p_live]["note"] = notes[p_live]
        root_reads.clear()
        _LiveShapedWorkflowyHTTP.instances.clear()

        # Pass 2 (steady state): both active roots are canonical -> 0 mirror reads, 0 mirror edits,
        # and at most 2 Meta observation reads (still ZERO historical reads!).
        pass2 = keeper.run_pass(NOW + 5)
        assert pass2["errors"] == {}, pass2
        assert set(root_reads).isdisjoint(historical)
        assert len(root_reads) <= 2, f"Expected <= 2 active observe reads, got {root_reads}"
        assert _LiveShapedWorkflowyHTTP.instances == [], "Steady-state pass must make 0 mirror Workflowy calls"

        # Pass 3: p_changed gets a new forward row via hand edit -> adopted & repaired ONCE, 0 historical touches.
        next_sid = "ses_w4a_adopted_002"
        w.session(next_sid)
        notes[p_changed] = root_note([legacy_row(2, next_sid)])
        records.roots[p_changed]["note"] = notes[p_changed]
        root_reads.clear()
        pass3 = keeper.run_pass(NOW + 10)
        assert pass3["errors"] == {}, pass3
        assert set(root_reads).isdisjoint(historical)
        holder = tenures.holder(w.store, w.roles, "conductor", scope=scope_changed)
        assert (holder.number, holder.session, holder.source) == (2, next_sid, "workflowy_adopted")
        wf_edits_3 = [h for inst in _LiveShapedWorkflowyHTTP.instances for h in inst.edits]
        assert wf_edits_3 == [p_changed]
        assert [r["number"] for r in raw_interface(notes[p_changed])["sessions"]] == [1, 2]


def test_c2_round_robin_caps_observe_reads_and_stops_on_unreachable(tmp_path, monkeypatch):
    """C2: active unsealed roots rotate under MIRROR_OBSERVE_PER_PASS and bail out immediately on WorkflowyUnreachable."""
    with world(tmp_path, monkeypatch) as w:
        observed_order: list[str] = []

        class SlowRecords(MemoryRecords):
            fail_after: int | None = None

            def root(self, handle: str):
                observed_order.append(handle)
                if self.fail_after is not None and len(observed_order) >= self.fail_after:
                    raise WorkflowyUnreachable("total Workflowy time reached 60 s")
                return super().root(handle)

        records = SlowRecords()
        active_handles = [f"[ap:ACT{i:03d}]" for i in range(6)]
        with w.store.write("seats") as tx:
            for i, handle in enumerate(active_handles):
                tx.execute(
                    "INSERT INTO seats_tenures("
                    "scope, role, number, sub_ordinal, title, session, backend, state, ending, "
                    "source, version, authority, briefs_json, entry_action, human_present"
                    ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"program:{handle}", "conductor", 1, "", "Conductor -001", f"ses_act_{i}",
                     "opencode", "open", None, "backfill", 1, AUTH, "[]", "seeded", 0),
                )
        for handle in active_handles:
            records.roots[handle] = {"id": f"root-{handle[4:-1]}", "name": handle, "note": root_note([])}

        meta = Meta(w.store, w.seats, feeds={
            "claude": MemoryClaude(), "opencode": MemoryOpenCode(),
            "journal": MemoryJournal(), "records": records, "history": MemoryHistory(),
        })

        # Three passes rotate cleanly across all 6 active programs at <= 2 reads per pass.
        seen_across_passes: list[list[str]] = []
        for idx in range(3):
            observed_order.clear()
            report = {"did": [], "errors": []}
            meta.last_mirror_observations = {}
            meta.last_mirror_reads = 0
            meta._observe_mirror_roots(report)
            assert report["errors"] == []
            assert len(observed_order) == 2
            seen_across_passes.append(list(observed_order))
        assert sorted(h for batch in seen_across_passes for h in batch) == active_handles

        # On WorkflowyUnreachable, stop immediately after the first failing read (no error storm).
        observed_order.clear()
        records.fail_after = 1
        report = {"did": [], "errors": []}
        meta.last_mirror_observations = {}
        meta._observe_mirror_roots(report)
        assert len(observed_order) == 1
        assert len(report["errors"]) == 1


def test_c1_c3_reconcile_batch_stops_on_unreachable_and_ignores_untouched_backfill(tmp_path, monkeypatch):
    """C1 + C3: reconcile_mirror never reads untouched backfill directly and breaks its batch on WorkflowyUnreachable."""
    _LiveShapedWorkflowyHTTP.instances.clear()
    with world(tmp_path, monkeypatch) as w:
        # Seed 200 untouched backfilled programs directly in seats_tenures (no observations passed).
        with w.store.write("seats") as tx:
            for i in range(200):
                handle = f"[ap:B{i:05d}]"
                tx.execute(
                    "INSERT INTO seats_tenures("
                    "scope, role, number, sub_ordinal, title, session, backend, state, ending, "
                    "source, version, authority, briefs_json, entry_action, human_present"
                    ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"program:{handle}", "conductor", 1, "", "Conductor -001", f"ses_bf_{i:05d}",
                     "opencode", "ended", "unknown_backfill", "backfill", 1, AUTH, "[]", "seeded", 0),
                )
        notes = {}
        names = {}
        # With empty observations and only untouched backfilled rows: 0 clients opened, 0 reads, 0 edits!
        empty_res = mirror_module.reconcile_mirror(
            w.store, w.roles, w.meta, lambda: _LiveShapedWorkflowyHTTP(notes, names), observations={}, now=NOW)
        assert empty_res.programs == []
        assert (empty_res.reads, empty_res.edits, empty_res.errors) == (0, 0, [])
        assert _LiveShapedWorkflowyHTTP.instances == []

        # Two post-backfill unsynced binds where the first raises WorkflowyUnreachable -> batch breaks at 1 error.
        p1, p2 = "[ap:U00001]", "[ap:U00002]"
        w.session(C)
        w.session(O)
        tenures.bind(w.store, w.roles, scope=f"program:{p1}", role="conductor", to=C, number=1, expect=0,
                     source="launch", authority=AUTH, briefs=BRIEFS, entry_action="seeded", human_present=False, now=NOW)
        tenures.bind(w.store, w.roles, scope=f"program:{p2}", role="conductor", to=O, number=1, expect=0,
                     source="launch", authority=AUTH, briefs=BRIEFS, entry_action="seeded", human_present=False, now=NOW)
        notes.update({p1: root_note([]), p2: root_note([])})
        names.update({p1: p1, p2: p2})

        fail_res = mirror_module.reconcile_mirror(
            w.store, w.roles, w.meta,
            lambda: _LiveShapedWorkflowyHTTP(notes, names, fail_on={p1}),
            observations={}, now=NOW,
        )
        assert fail_res.reads == 1 and fail_res.edits == 0
        assert len(fail_res.errors) == 1 and p1 in fail_res.errors[0]
        assert len(_LiveShapedWorkflowyHTTP.instances) == 1
        assert _LiveShapedWorkflowyHTTP.instances[0].reads == [p1]



def test_reconcile_mirror_prunes_sealed_and_archived_conflicts_and_keeps_active(tmp_path, monkeypatch):
    """A3: a sealed or archived program's root keeps its last mirror as history, so a conflict recorded there can
    never clear; the Keeper prunes exactly those scopes and leaves a live program's conflict intact. When the seal
    index cannot be read the sealed half fails CLOSED: the archived row (a ⚠️ node name, readable without seals)
    still goes and no live row is ever touched."""
    from engine.meta import Meta, _SEALS_FAILED, index
    active, sealed, archived = "[ap:ACTIVE]", "[ap:SEALED]", "[ap:ARCHIV]"
    with world(tmp_path, monkeypatch) as w:
        with w.store.write("meta") as tx:
            for handle, name, status in ((active, f"{active} a live program", "running"),
                                         (sealed, f"{sealed} a sealed program", "sealed"),
                                         (archived, "⚠️⚠️⚠️ ARCHIVED NODE: NOT IN WORKFLOWY " + archived, "done")):
                index.put_program(tx, {"handle": handle, "core": handle[4:-1], "name": name, "kind": "full",
                                       "status": status, "registry": [], "records": {}, "read_at": NOW,
                                       "updated_at": NOW, "version": 1})
        mirror_module.ensure(w.store)
        scopes = {handle: f"program:{handle}" for handle in (active, sealed, archived)}

        def seed_conflicts():
            with w.store.write("seats") as tx:
                for handle, scope in scopes.items():
                    tx.execute("INSERT OR REPLACE INTO seats_mirror_conflicts(scope, program, detail, observed_at) "
                               "VALUES (?,?,?,?)", (scope, handle, f"row -001 disagrees on {handle}", NOW))

        def left():
            return {row["scope"] for row in w.store.read("SELECT scope FROM seats_mirror_conflicts")}

        seed_conflicts()
        result = mirror_module.reconcile_mirror(w.store, w.roles, w.meta, wf=None, observations={}, now=NOW)
        assert left() == {scopes[active]} and result.errors == []
        # An unread seal index must not call a live program sealed: the sealed row stays, the archived one still goes.
        seed_conflicts()

        class _UnreadableSeals(MemoryRecords):
            def seals(self):
                raise ConnectionError("the seal index is unreachable")

        dark = Meta(w.store, None, feeds={"records": _UnreadableSeals()}, clock=lambda: NOW)
        assert dark._seals() is _SEALS_FAILED
        mirror_module.reconcile_mirror(w.store, w.roles, dark, wf=None, observations={}, now=NOW)
        assert left() == {scopes[active], scopes[sealed]}


def test_wo3_pruned_conflicts_reach_room_and_materialized_summaries_and_idle_passes_stay_quiet(
        tmp_path, monkeypatch):
    """WO-3 ([ap:0HB1SY]/F1): a conflict written, changed or pruned journals ONE tenure.changed in the same seats
    transaction, so the sealed/archived program's stale ``mirror_conflict`` problem drops from BOTH the immediate
    Room listing (zero-lag overlay) and the summaries the next Meta.step materializes, while the live program keeps
    its conflict; an unchanged detail and an idle pass emit zero events."""
    from engine.seats import load as load_roles
    from test_engine_program_summaries import W4EWorld

    world = W4EWorld(tmp_path, monkeypatch, programs=3, members=1)
    try:
        active, sealed, archived = world.handles
        # One sealed program (the batch seal index is its only seal authority) and one archived program (⚠️ name).
        world.records.seal_entries[sealed[4:-1]] = {
            "outcome": "completed", "seal": "[ap:SEAL03]", "sealed_at": world.clock() * 1000}
        world.patch_program(archived, name="⚠️⚠️⚠️ ARCHIVED NODE: " + archived)
        mirror_module.ensure(world.store)

        def seed_conflicts(detail_suffix: str = "row -001 disagrees with seats_tenures") -> None:
            with world.store.write("seats") as tx:
                for handle in (active, sealed, archived):
                    tx.execute(
                        "INSERT OR REPLACE INTO seats_mirror_conflicts(scope, program, detail, observed_at) "
                        "VALUES (?,?,?,?)",
                        (f"program:{handle}", handle, f"mirror_conflict: {handle} {detail_suffix}",
                         world.clock()))

        seed_conflicts()
        assert world.step()["errors"] == []
        before = {row["program"]: row for row in world.room.programs(include_sealed=True)["items"]}
        for handle in (active, sealed, archived):
            assert any("mirror_conflict" in problem for problem in before[handle]["problems"]), \
                (handle, before[handle]["problems"])

        def conflict_problems() -> dict[str, list[str]]:
            rows = world.room.programs(include_sealed=True)["items"]
            return {row["program"]: [p for p in row["problems"] if "mirror_conflict" in p] for row in rows}

        def tenure_events() -> int:
            return int(world.store.read(
                "SELECT COUNT(*) FROM engine_events WHERE kind='tenure.changed'")[0][0])

        # Pass 1 prunes the sealed and archived scopes (their roots are frozen history) and journals one event each.
        events_before = tenure_events()
        pruned = mirror_module.reconcile_mirror(
            world.store, load_roles(), world.meta, wf=None, observations={}, now=world.clock() + 5)
        assert pruned.errors == [] and pruned.conflicts == [] and pruned.programs == []
        assert tenure_events() == events_before + 2

        # Immediate Room read: the zero-lag overlay recomputes exactly the dirty programs.
        immediate = conflict_problems()
        assert immediate[active], immediate
        assert immediate[sealed] == [] and immediate[archived] == [], immediate

        # The next Meta.step materializes the invalidation into meta_program_summaries itself.
        assert world.step()["errors"] == []
        materialized = conflict_problems()
        assert materialized[active], materialized
        assert materialized[sealed] == [] and materialized[archived] == [], materialized
        stored = world.store.read("SELECT summary_json FROM meta_program_summaries WHERE handle IN (?,?)",
                                  (sealed, archived))
        assert stored and all("mirror_conflict" not in json.loads(row["summary_json"])["problems"]
                              for row in stored)
        for handle in (sealed, archived):
            detail = world.room.program(handle, index_only=True)
            assert detail["ok"], detail
            assert not any("mirror_conflict" in problem for problem in detail["data"]["problems"]), detail

        # A second idle pass never re-journals the already-pruned scopes.
        steady = tenure_events()
        idle = mirror_module.reconcile_mirror(
            world.store, load_roles(), world.meta, wf=None, observations={}, now=world.clock() + 10)
        assert idle.errors == [] and idle.programs == [] and idle.conflicts == []
        assert tenure_events() == steady

        # An unchanged conflict detail refreshes only observed_at: ONE event on arrival, none on the repeat.
        steady = tenure_events()
        conflicting = {active: [legacy_row(1, "ses_other_conflict")]}
        mirror_module.reconcile_mirror(
            world.store, load_roles(), world.meta, wf=None, observations=conflicting, now=world.clock() + 15)
        assert tenure_events() == steady + 1
        mirror_module.reconcile_mirror(
            world.store, load_roles(), world.meta, wf=None, observations=conflicting, now=world.clock() + 20)
        assert tenure_events() == steady + 1, "an unchanged observed_at refresh must never journal an event"
        assert world.store.read("SELECT 1 FROM seats_mirror_conflicts WHERE scope=?", (f"program:{active}",))
    finally:
        world.close()


def test_wo4_sealed_candidate_without_a_conflict_row_is_skipped_and_the_finder_never_scans_all_programs(
        tmp_path, monkeypatch):
    """WO-4 ([ap:0HB1SY]/F5): a sealed program with a post-backfill ended tenure is skipped on EVERY pass — with or
    without a stored conflict row — with zero Workflowy reads/edits on a live double; its conflict row is pruned by
    the caller-named scope; the finder answers candidate scopes through per-handle lookups (never index.programs());
    and an unread seal index fails CLOSED (a sealed scope is never called ineligible)."""
    from engine.meta import Meta, _SEALS_FAILED, index

    with world(tmp_path, monkeypatch) as w:
        sealed = "[ap:SEALC1]"
        scope = f"program:{sealed}"
        with w.store.write("meta") as tx:
            index.put_program(tx, {"handle": sealed, "core": sealed[4:-1],
                                   "name": f"{sealed} sealed program", "kind": "full", "status": "sealed",
                                   "registry": [], "records": {}, "read_at": NOW, "updated_at": NOW, "version": 1})
        # A post-backfill ended tenure (source != 'backfill', version bumped past 1) and no seats_mirror_synced row:
        # the program is a candidate of every pass even though its root is never observed.
        w.session(O)
        tenures.bind(w.store, w.roles, scope=scope, role="conductor", to=O, number=1, expect=0,
                     source="launch", authority=AUTH, briefs=BRIEFS, entry_action="seeded",
                     human_present=False, now=NOW - 60)
        tenures.end(w.store, w.roles, scope=scope, role="conductor", expect=1, ending="handover", now=NOW - 30)
        mirror_module.ensure(w.store)
        _LiveShapedWorkflowyHTTP.instances.clear()
        live_wf = lambda: _LiveShapedWorkflowyHTTP({}, {})   # any real I/O would raise (or count) here

        def seed_conflict() -> None:
            with w.store.write("seats") as tx:
                tx.execute("INSERT OR REPLACE INTO seats_mirror_conflicts(scope, program, detail, observed_at) "
                           "VALUES (?,?,?,?)", (scope, sealed, f"mirror_conflict: {sealed} row -001 disagrees", NOW))

        def conflict_row() -> list:
            return [dict(row) for row in w.store.read(
                "SELECT * FROM seats_mirror_conflicts WHERE scope=?", (scope,))]

        # Pass 1: the row exists and is pruned; the program itself is skipped BEFORE any inspection.
        seed_conflict()
        first = mirror_module.reconcile_mirror(
            w.store, w.roles, w.meta, live_wf, observations={}, now=NOW)
        assert (first.programs, first.reads, first.edits, first.errors) == ([], 0, 0, []), first.to_dict()
        assert conflict_row() == []
        # Pass 2: no row at all; still skipped with zero I/O.
        second = mirror_module.reconcile_mirror(
            w.store, w.roles, w.meta, live_wf, observations={}, now=NOW + 5)
        assert (second.programs, second.reads, second.edits, second.errors) == ([], 0, 0, []), second.to_dict()
        assert _LiveShapedWorkflowyHTTP.instances == [], "a skipped sealed scope must open no Workflowy client"

        # Fail closed: an unread seal index never calls a scope sealed (the row and the candidate both survive).
        class _UnreadableSeals(MemoryRecords):
            def seals(self):
                raise ConnectionError("the seal index is unreachable")

        dark = Meta(w.store, None, feeds={"records": _UnreadableSeals()}, clock=lambda: NOW)
        assert dark._seals() is _SEALS_FAILED
        seed_conflict()
        assert dark.ineligible_mirror_conflict_scopes(extra_scopes=[scope]) == []
        assert dark.ineligible_mirror_conflict_scopes() == []
        assert conflict_row(), "fail-closed: an unread seal index must not prune a stored conflict"

        # No full-table scan: the finder must answer candidate scopes without index.programs().
        def _forbidden_full_scan(*args, **kwargs):
            raise AssertionError("ineligible_mirror_conflict_scopes must not scan every meta_programs row")

        monkeypatch.setattr(index, "programs", _forbidden_full_scan)
        assert w.meta.ineligible_mirror_conflict_scopes(extra_scopes=[scope]) == [scope]
        assert w.meta.ineligible_mirror_conflict_scopes(extra_scopes=[sealed]) == [scope]
