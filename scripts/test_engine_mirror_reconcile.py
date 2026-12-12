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
