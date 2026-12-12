"""Archiving now: the Working-notes lane, the daily runner (its sweep, its holds) and its archive step.

Pure planner checks plus a mocked Workflowy; never touches Workflowy or the live cut ledger.
"""
import asyncio
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import pytest

import oc_archive_cut as A
import oc_archive_daily as D
from oc_archive_inventory import inventory_row
import oc_freeze as F
from oc_freeze import is_working_notes
from test_oc_archive_frozen import NOW, FreezeDaemon, ripe_facts


class RoomAnswer:
    """The Room one_program reads: a full program whose policy reads, no pause and no bound Conductor."""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def policy(self, handle, **kwargs):
        return {"ok": True, "coverage": {"store": "ok"}, "error": None,
                "data": {"program": handle, "kind": "full", "policy": {}, "policy_coverage": "ok",
                         "policy_last_error": None}}

    def program(self, handle, **kwargs):
        return {"ok": True, "coverage": {"store": "ok"}, "error": None,
                "data": {"program": handle, "kind": "full", "pause": {}}}

    def holder(self, target, **kwargs):
        return {"ok": True, "coverage": {"store": "ok"}, "error": None,
                "data": {"status": "no_row", "session": None}}

    def session(self, sid, **kwargs):
        return {"ok": True, "coverage": {"store": "ok"}, "error": None, "data": {}}


@pytest.fixture(autouse=True)
def room_answers(monkeypatch):
    """one_program asks Room.policy and Room.program: answer them here; a test may still install its own."""
    monkeypatch.setattr(D.oc_meta, "open_room", lambda *args, **kwargs: RoomAnswer())


def row(n, name, parent="root", ap=None, **kw):
    return {"uuid": f"{n:08x}-1111-2222-3333-444444444444", "parent_id": parent,
            "name": name, "ap_id": ap, "tags": [], "self_bytes": 10, "created_at": 1,
            "modified_at": 1, "note": "", **kw}


ROOT = {"uuid": "root", "ap_id": "[ap:ROOT]", "name": "[ap:ROOT] Program — long title"}
NAVIGATOR_DONE = ("SkyView: [ap:SKY]\nsession_role: NAVIGATOR\n\nWrite a concise account. Steer no / review_audit / "
                  "ask_human as your manual.\n\nFor the human → [ap:CHILD]\n\nresolved_dispatch: |\n  read all\n\n"
                  "Steer: no — nothing needs steering.")


def state(nodes=None, written="1970-01-01T00:01:40Z", **kw):
    keep = {"written": written, "nodes": nodes or []} if nodes is not None else None
    return {"active_scopes": [], "keep_writable": keep, **kw}


def ids(entries):
    return [e["row"]["uuid"] for e in entries]


class WorkingNotesFixture(unittest.TestCase):
    def test_canonical_and_suffixed_titles_match_near_misses_do_not(self):
        for name in ("📁 Working notes", "📁 Working notes · Sample Swarm", "[ap:ABCDEF] 📁 Working notes · x #prog-x"):
            self.assertTrue(is_working_notes(inventory_row(row(1, name)), "root"), name)
        for name in ("📁 Working notes2", "📁 Working notesX", "📁 Working notes ·", "Working notes", "📁 Working notes ·  "):
            self.assertFalse(is_working_notes(inventory_row(row(1, name)), "root"), name)
        self.assertFalse(is_working_notes(inventory_row(row(1, "📁 Working notes", parent="other")), "root"))

    def test_suffixed_working_notes_children_use_the_working_notes_lane(self):
        working = row(1, "📁 Working notes · Sample Swarm")
        socket = row(2, "⚡ QUICK · done #frozen", working["uuid"], note="## Result\ndone")
        deeper = row(3, "📁 a unit's folder", working["uuid"])
        inner = row(4, "⚡ QUICK · inner #frozen", deeper["uuid"])
        plan = A.plan_cut(ROOT, [working, socket, deeper, inner], ripe_facts([socket["uuid"], inner["uuid"]]), now=NOW)
        self.assertEqual(ids(plan["working"]), [socket["uuid"], inner["uuid"]])
        self.assertEqual(plan["program"], [])


MATCHES = [{"rule": rule, "gate": gate, "ref": "[ap:REF]", "row": {"id": f"m{n}", "name": f"page {n}", "order": n}}
           for n, (rule, gate) in enumerate([("S3", None), ("S1", "window 1/2 work days"), ("S2", "facts unreadable: x")])]
SWEEP = {"apply": False, "matches": MATCHES, "would_freeze": MATCHES[:1], "applied": [], "problems": [],
         "live": {"sessions": [], "notes": []}, "title": "Program", "program": "[ap:ROOT]", "work": None}


class DailyRunner(unittest.TestCase):
    def test_plan_holds_are_the_plans_own_holds(self):
        self.assertEqual(D.plan_holds({"holds": [], "warnings": ["journal: 2 malformed lines skipped"]}), [])
        self.assertEqual(D.plan_holds({"holds": ["live sessions unclear: x"]}), ["live sessions unclear: x"])

    def one_program(self, args, *, facts=None, sweeps=None, events=None):
        working = row(1, "📁 Working notes")
        done = row(2, "⚡ QUICK · done #frozen", working["uuid"], note="## Result\ndone")
        events = [] if events is None else events
        plan_cut = D.cut.plan_cut

        async def read_program(wf, program):
            return dict(ROOT), {"id": "parent"}, [working, done], {}

        async def read_facts(wf, program, root, rows, interface):
            events.append("facts")
            return ripe_facts([done["uuid"]]) if facts is None else facts

        def plan(*args, **kwargs):
            events.append("plan")
            return plan_cut(*args, **kwargs)

        async def sweep(wf, program, *, apply=False, now=None, inventory=None):
            events.append("sweep")
            sweeps.append((program, apply, [r["uuid"] for r in inventory[1]]))
            return {**SWEEP, "apply": apply}

        with patch.object(D.cut, "read_program", read_program), patch.object(D.cut, "read_facts", read_facts), \
                patch.object(D.oc_freeze_sweep, "sweep", sweep), patch.object(D.cut, "plan_cut", plan), \
                patch.object(A.time, "time", return_value=NOW):
            return asyncio.run(D.one_program(AncestorsWorkflowy(), "[ap:ROOT]", args))

    def test_the_sweep_runs_after_each_plan_and_apply_alone_never_applies_it(self):
        """The cut plans first, even when held; the sweep's separate switch is unchanged."""
        sweeps, events = [], []
        dry = self.one_program(type("Args", (), {"min_mib": 0, "apply": False})(), sweeps=sweeps, events=events)
        self.assertEqual((dry["outcome"], dry["holds"], dry["moves"]), ("would_cut", [], 1))
        held_apply = self.one_program(type("Args", (), {"min_mib": 0, "apply": True, "sweep_apply": False})(),
                                      facts={**ripe_facts([]), "unavailable": "the daemon has no node.freeze.status yet"},
                                      sweeps=sweeps, events=events)
        swept = self.one_program(type("Args", (), {"min_mib": 0, "apply": False, "sweep_apply": True})(),
                                 sweeps=sweeps, events=events)
        self.assertEqual(events, ["facts", "plan", "sweep"] * 3)
        self.assertEqual([apply for _, apply, _ in sweeps], [False, False, True])
        self.assertEqual(sweeps[0][2][1], "00000002-1111-2222-3333-444444444444")  # the cut's own inventory, no 2nd read
        self.assertEqual(dry["sweep"], {"apply": False, "would_freeze": 1, "by_rule": {"S3": 1},
                                        "held": {"window": 1, "facts unreadable": 1}, "frozen": 0, "problems": []})
        self.assertIn("sweep: would freeze 1 (S3 ×1), held facts unreadable ×1, window ×1", D.line_for(dry))
        self.assertEqual(swept["sweep"]["apply"], True)
        self.assertIn("sweep: froze 0", D.line_for(swept))
        # On a daemon before the restart the cut holds the program with the reason; the sweep still reported.
        self.assertEqual(held_apply["outcome"], "held")
        self.assertIn("the daemon has no node.freeze.status yet (Unit N is not live)", D.line_for(held_apply))
        self.assertEqual(held_apply["owner"]["reach"], "none")

    def test_the_sweep_still_runs_after_a_raised_plan(self):
        events = []
        with patch.object(D.cut, "plan_cut", side_effect=ValueError("plan failed")):
            result = self.one_program(type("Args", (), {"min_mib": 0, "apply": False})(), sweeps=[], events=events)
        self.assertEqual(events, ["facts", "plan", "sweep"])
        self.assertEqual(result["outcome"], "error")
        self.assertEqual(result["error"], "ValueError: plan failed")
        self.assertEqual(result["sweep"]["would_freeze"], 1)

    def test_a_frozen_root_still_waiting_is_named_with_its_reason(self):
        facts = ripe_facts(["00000002-1111-2222-3333-444444444444"], days=["2026-11-24"])
        result = self.one_program(type("Args", (), {"min_mib": 0, "apply": False})(), facts=facts, sweeps=[])
        self.assertEqual(result["outcome"], "nothing_to_cut")
        self.assertEqual(result["waiting"]["by"], {"window": 1})
        self.assertIn("1 frozen roots waiting (0.0 MiB: window ×1)", D.line_for(result))

    def test_archive_target_never_reuses_a_taken_file(self):
        library = Path(os.environ["OC_ARCHIVE_LEDGER"]).parent / "library"
        (library / "workflowy").mkdir(parents=True)
        with patch.object(A.oc_history_settings, "load", return_value=type("S", (), {"library_dir": str(library)})()):
            name, _, local = A.archive_target(ROOT, 7)
            self.assertEqual(name, "Program · earlier record, cut at -007")
            local.write_text("{}")
            name2, _, local2 = A.archive_target(ROOT, 7)
            self.assertRegex(name2, r"cut at -007 · \d{4}-\d{2}-\d{2}$")
            self.assertNotEqual(local, local2)

    def test_archive_file_slug_is_capped_and_the_dock_count_wins(self):
        library = Path(os.environ["OC_ARCHIVE_LEDGER"]).parent / "library"
        root = {**ROOT, "name": "[ap:ROOT] " + "very long program title " * 8 + "— tail"}
        with patch.object(A.oc_history_settings, "load", return_value=type("S", (), {"library_dir": str(library)})()):
            name, path, _ = A.archive_target(root, 7)
        self.assertTrue(name.startswith("very long program title"))
        self.assertLessEqual(len(path.name), 60 + len("-ROOT-earlier-record-007.json"))
        pending = D.pending_cuts([{"event": "cut", "dock": "d", "nodes": 3, "moved": 1, "bytes": 1, "working_lane": 0},
                                  {"event": "cut", "dock": "d", "nodes": 2, "moved": 1, "bytes": 1, "working_lane": 0,
                                   "dock_nodes": 9}])
        self.assertEqual(D.expected_nodes(pending[0]), 9)

    def test_pending_cuts_merge_per_dock_and_drop_archived(self):
        events = [{"event": "cut", "dock": "d1", "nodes": 3, "moved": 1, "bytes": 30, "working_lane": 0, "file": "f1"},
                  {"event": "cut", "dock": "d1", "nodes": 2, "moved": 1, "bytes": 20, "working_lane": 1, "file": "f1"},
                  {"event": "cut", "dock": "d2", "nodes": 1, "moved": 1, "bytes": 10, "working_lane": 0, "file": "f2"},
                  {"event": "deleted", "dock": "d2"}]
        pending = D.pending_cuts(events)
        self.assertEqual([(p["dock"], p["nodes"], p["working_lane"]) for p in pending], [("d1", 5, 1)])


@pytest.mark.parametrize("fails", [False, True])
def test_the_cut_finishes_before_the_sweep_even_when_apply_raises(monkeypatch, fails):
    events = []
    root = inventory_row(row(0, "[ap:ROOT] Program"))
    done = inventory_row(row(1, "a finished page #frozen", root["id"]))

    async def read_program(*args):
        return root, {"id": "parent"}, [root, done], {}

    async def read_facts(*args):
        events.append("facts")
        return ripe_facts([done["id"]])

    async def apply_cut(*args, **kwargs):
        events.append("cut")
        if fails:
            raise RuntimeError("cut failed")
        return {"moved": 1, "bytes": 10, "dock_ap": "[ap:EARLY1]", "dock": "earlier"}

    async def sweep(*args, **kwargs):
        events.append("sweep")
        return SWEEP

    monkeypatch.setattr(D.cut, "read_program", read_program)
    monkeypatch.setattr(D.cut, "read_facts", read_facts)
    monkeypatch.setattr(D.cut, "apply_cut", apply_cut)
    monkeypatch.setattr(D.oc_freeze_sweep, "sweep", sweep)
    monkeypatch.setattr(A.time, "time", lambda: NOW)
    args = type("Args", (), {"min_mib": 0, "apply": True})()
    result = asyncio.run(D.one_program(AncestorsWorkflowy(), "[ap:ROOT]", args))
    assert events == ["facts", "cut", "sweep"]
    if fails:
        assert result["outcome"] == "error" and result["error"] == "RuntimeError: cut failed"
    else:
        assert result["outcome"] == "cut" and result["moved"] == 1
    assert result["sweep"]["would_freeze"] == 1


def test_a_same_run_freeze_never_looks_like_a_missing_mark_in_the_cut_plan(monkeypatch):
    events, register = [], []
    root = inventory_row(row(0, "[ap:ROOT] Program"))
    fresh = inventory_row(row(1, "a finished leg", root["id"], note="## Result\ndone"))

    async def read_program(*args):
        return root, {"id": "parent"}, [root, fresh], {}

    async def read_facts(*args):
        events.append("facts")
        return ripe_facts(list(register))

    async def sweep(*args, **kwargs):
        events.append("sweep")
        assert kwargs["apply"] is True
        register.append(fresh["id"])  # the register sees the new freeze; the original inventory has no mark
        return {**SWEEP, "apply": True}

    monkeypatch.setattr(D.cut, "read_program", read_program)
    monkeypatch.setattr(D.cut, "read_facts", read_facts)
    monkeypatch.setattr(D.oc_freeze_sweep, "sweep", sweep)
    monkeypatch.setattr(A.time, "time", lambda: NOW)
    args = type("Args", (), {"min_mib": 1, "apply": False, "sweep_apply": True})()
    result = asyncio.run(D.one_program(AncestorsWorkflowy(), "[ap:ROOT]", args))
    assert events == ["facts", "sweep"] and register == [fresh["id"]]
    assert result["outcome"] == "nothing_to_cut"
    assert result["candidates"] == 0 and result["waiting"]["by"] == {}
    assert "mark missing" not in D.line_for(result)


def test_daily_seal_child_read_keeps_large_notes_in_the_file_transport(tmp_path, monkeypatch):
    """The daily's real client consumes a small SSE file receipt, not a 17 MiB in-band child body.

    Replaces test_daily_seal_child_read_keeps_the_whole_large_sse_reply. The file row uses the real daemon's
    cp/completedAt shape, with depth-capped descendants and complete child notes. The live export can retain stale
    derived completed/completedAt fields after completion changes; the raw cp boolean owns both directions.
    """
    import oc_common
    import oc_seal
    import oc_view
    from types import SimpleNamespace
    from test_workflowy_invocation import Peer, serving

    note = "x" * (17 * 1024 * 1024) + "\nEnd of the complete child note."
    terrain = {"export_root_id": "root", "export_root_name": "[ap:PRG001] Program",
               "export_root_note": "The complete root note.", "export_root_children_status": "complete",
               "original_ids_seen": ["root", "large", "grandchild", "completed", "uncompleted", "legacy", "last"], "nodes": [
        {"id": "large", "name": "Large finished record", "note": note, "completedAt": None, "cp": False,
         "children": [], "children_status": "truncated_by_depth"},
        {"id": "completed", "name": "Completed record", "note": "Still present in the file.",
         "completedAt": 123, "cp": True, "completed": False},
        {"id": "uncompleted", "name": "Reopened record", "note": "Explicitly uncompleted.",
         "completedAt": 122, "cp": False},
        {"id": "legacy", "name": "Legacy completed record", "note": "No explicit completion boolean.",
         "completedAt": 121},
        {"id": "last", "name": "Last child", "note": "The end of the child list.", "completedAt": None},
    ]}
    peer = Peer(sse=True)
    outputs, receipts, seen = [], [], []
    keystones = tmp_path / "nexus_backups"
    keystones.mkdir()
    unrelated = keystones / "someone-elses-read.json"
    unrelated.write_text("Unrelated earlier evidence.")

    def file_reader(request):
        args = request["params"]["arguments"]
        assert (request["params"]["name"], args["verb"]) == ("node", "scry")
        params = args["params"]
        path = Path(params["output_file"])
        assert path.parent.is_dir()
        assert params["depth"] == 1 and params["allow_anchor_dock"]
        assert params["size_limit"] == 2 ** 63 - 1
        body = json.dumps(terrain).encode()
        path.write_bytes(body)
        # The existing read owner must remove all its twins and its exact returned keystone, not an older file.
        path.with_suffix(".md").write_text("Companion Markdown.")
        path.with_suffix(".original").write_bytes(body)
        keystone = keystones / f"owned-{len(outputs)}.json"
        keystone.write_bytes(body)
        outputs.append((path, keystone))
        receipt = {"success": True, "mode": "file", "terrain_file": str(path),
                   "node_count": 7, "depth": 1, "keystone_backup_path": str(keystone)}
        receipts.append(receipt)
        return receipt

    peer.reader = file_reader

    async def archive_batch(wf, args, export_pending):
        assert isinstance(wf, oc_seal.SealClient)
        children = await oc_seal.root_children(wf, "PRG001")
        assert [child["id"] for child in children] == ["large", "uncompleted", "last"]
        assert children[0]["note"] == note
        assert children[-1]["note"] == "The end of the child list."
        seen.extend(children)
        complete = await oc_seal.root_children(wf, "PRG001", include_completed=True)
        assert [child["id"] for child in complete] == ["large", "completed", "uncompleted", "legacy", "last"]
        assert complete[1]["note"] == "Still present in the file."
        return {"archives": [], "sealed_summary": ""}

    monkeypatch.setattr(D, "archive_batch", archive_batch)
    monkeypatch.setattr(D, "report_dir", lambda: tmp_path)
    monkeypatch.setenv("OC_ARCHIVE_CUT_SCRY_DIR", str(tmp_path / "scry"))
    monkeypatch.setenv("OC_ARCHIVE_CUT_KEYSTONE_DIR", str(keystones))
    monkeypatch.setattr(oc_view, "_token", lambda: "synthetic-only-no-credentials")
    args = SimpleNamespace(apply=False, min_mib=1.0, program=None, export_only=False, sealed_only=True)
    with serving(peer) as url:
        monkeypatch.setattr(oc_view, "_mcp_url", lambda: url)
        monkeypatch.setattr(oc_common, "_mcp_url", lambda: url)
        assert asyncio.run(D.daily(args)) == 0
    assert len(seen) == 3
    assert peer.effects == [("node", "scry", {"root_handle": "[ap:PRG001]", "depth": 1,
                                            "size_limit": 2 ** 63 - 1, "allow_anchor_dock": True,
                                            "output_file": str(path)}) for path, _ in outputs]
    assert len(outputs) == 2 and all(not path.parent.exists() and not key.exists() for path, key in outputs)
    assert unrelated.read_text() == "Unrelated earlier evidence."
    assert max(len(json.dumps(receipt)) for receipt in receipts) < 2000
    report, = tmp_path.glob("daily-*.json")
    assert json.loads(report.read_text())["apply"] is False


class FakeWorkflowy:
    def __init__(self, export_count, refresh_ok=True):
        self.calls, self.export_count, self.refresh_ok = [], export_count, refresh_ok

    async def call(self, family, verb, params=None):
        self.calls.append((family, verb, params))
        if verb == "cache.refresh":
            return json.dumps({"success": self.refresh_ok, **({} if self.refresh_ok else {"error": "boom"})})
        if verb == "export":
            return json.dumps({"success": True, "verified": True, "node_count": self.export_count, "bytes_written": 99})
        if verb == "delete":
            return json.dumps({"success": True})
        if verb == "archives.list":
            if (params or {}).get("detail") == "full":
                return json.dumps({"success": True, "files": [
                    {"file": "prog-ROOT-earlier-record-003.json", "state": "dormant"}]})
            return "📦 Archive folder\nprog-ROOT-earlier-record-003.json · dormant · dormant · name: x"
        raise AssertionError(verb)


def chain(*names):
    rows = [{"id": "wf-root", "name": "Workflowy Root", "title": "Workflowy Root", "parent_id": None}]
    for n, name in enumerate(names):
        rows.append({"id": name if name == "root" else f"n{n}", "name": name, "title": name, "parent_id": rows[-1]["id"]})
    return rows


EXTERNAL = chain("Runbook", "[ap:EXT1] 🎙️ MANAGER APP — docs #wfy-ns--fav")


class AncestorsWorkflowy:
    """node.ancestors only: a live chain, an archived answer, an unresolved handle or another failure."""
    def __init__(self, chains=None):
        self.calls = []
        self.chains = chains if chains is not None else {"[ap:EXT1]": EXTERNAL, "[ap:3FAH7A]": EXTERNAL,
                                                         "[ap:IN1]": chain("Program", "root", "lost page")}

    async def call(self, family, verb, params=None):
        self.calls.append((family, verb, params))
        assert verb == "ancestors", verb
        handle = params["node_handle"]
        if handle in self.chains:
            return json.dumps({"success": True, "rows": self.chains[handle]})
        if handle == "[ap:ARC1]":
            return json.dumps({"success": True, "rows": EXTERNAL, "archive_warning": "⚠️ ARCHIVED NODE", "archived": [{}]})
        if handle == "[ap:ERR1]":
            return json.dumps({"success": False, "error": {"message": "handle is ambiguous"}})
        return json.dumps({"success": False, "error": {"message": f"handle '{handle}' did not resolve to a Workflowy node"}})


class ExportStep(unittest.TestCase):
    def setUp(self):
        self.library = Path(os.environ["OC_ARCHIVE_LEDGER"]).parent / "library"
        (self.library / "workflowy").mkdir(parents=True)
        self.settings = patch.object(A.oc_history_settings, "load",
                                     return_value=type("S", (), {"library_dir": str(self.library)})())
        self.settings.start()
        self.addCleanup(self.settings.stop)
        A.ledger_append({"event": "cut", "dock": "dock-1", "dock_ap": "[ap:DOCK1]", "program": "[ap:ROOT]",
                         "name": "Program · earlier record, cut at -003", "nodes": 4, "moved": 2, "bytes": 40,
                         "working_lane": 1, "file": "E:\\lib\\workflowy\\prog-ROOT-earlier-record-003.json"})

    def run_step(self, wf, apply=True):
        return asyncio.run(D.export_pending(wf, apply))

    def test_dry_run_lists_pending_and_calls_nothing(self):
        wf = FakeWorkflowy(6)
        rows, _ = self.run_step(wf, apply=False)
        self.assertEqual([r["outcome"] for r in rows], ["pending"])
        self.assertEqual(wf.calls, [])

    def test_one_refresh_export_verified_count_then_delete(self):
        wf = FakeWorkflowy(6)  # Dock + 4 moved nodes + the Working-notes · earlier node
        rows, states = self.run_step(wf)
        self.assertEqual([v for _, v, _ in wf.calls], ["cache.refresh", "export", "delete", "archives.list"])
        self.assertEqual(rows[0]["outcome"], "archived")
        self.assertEqual(rows[0]["state"], "dormant")
        self.assertEqual(D.pending_cuts(A.ledger_read()), [])
        self.assertEqual(self.run_step(FakeWorkflowy(6))[0], [])  # nothing pending: no refresh at all

    def test_short_export_is_held_and_its_file_removed(self):
        target = self.library / "workflowy" / "prog-ROOT-earlier-record-003.json"
        wf = FakeWorkflowy(3)
        original = wf.call

        async def call(family, verb, params=None):
            if verb == "export":
                target.write_text("{}")
            return await original(family, verb, params)
        wf.call = call
        rows, _ = self.run_step(wf)
        self.assertEqual(rows[0]["outcome"], "held")
        self.assertNotIn("delete", [v for _, v, _ in wf.calls])
        self.assertFalse(target.exists())
        self.assertEqual(len(D.pending_cuts(A.ledger_read())), 1)

    def test_a_failed_refresh_stops_the_step(self):
        wf = FakeWorkflowy(6, refresh_ok=False)
        rows, _ = self.run_step(wf)
        self.assertEqual(rows[0]["outcome"], "refresh_failed")
        self.assertEqual([v for _, v, _ in wf.calls], ["cache.refresh"])

    def test_an_existing_file_is_never_overwritten(self):
        (self.library / "workflowy" / "prog-ROOT-earlier-record-003.json").write_text("{}")
        wf = FakeWorkflowy(6)
        rows, _ = self.run_step(wf)
        self.assertEqual(rows[0]["outcome"], "held")
        self.assertNotIn("export", [v for _, v, _ in wf.calls])



class FrozenWorkflowy(FakeWorkflowy):
    """The archive step on a Dock holding frozen roots: the export writes its file; verify and delete as asked."""

    def __init__(self, target, *, answers=None, known=True, refresh_ok=True):
        super().__init__(6, refresh_ok)
        self.target, self.answers, self.known = target, answers or {}, known

    async def call(self, family, verb, params=None):
        if verb == "export":
            self.target.write_text(json.dumps({"archive": {"name": params.get("archive_name")},
                                               "nodes": [{"id": "dock-1", "name": "Dock"},
                                                         {"id": "m1", "name": "⚡ moved #frozen", "parent_id": "dock-1"},
                                                         {"id": "m9", "name": "an older frozen page #frozen"}]}))
        if verb == "freeze.verify":
            self.calls.append((family, verb, params))
            if not self.known:
                return FreezeDaemon.unknown(verb)
            return json.dumps({"success": True, "results": [{"handle": h, "root": h, "answer": self.answers.get(h, "equal")}
                                                            for h in params["handles"]]})
        if verb == "delete" and "verified_export" in params and not self.known:
            self.calls.append((family, verb, params))
            return json.dumps({"success": False, "error": {"code": "forbidden_parameter", "message": "forbidden"}})
        return await super().call(family, verb, params)


class FrozenExportStep(unittest.TestCase):
    """§6.3/§4.8: export, the one refresh, verify every frozen root in the Dock, then the delete naming its export."""

    def setUp(self):
        self.library = Path(os.environ["OC_ARCHIVE_LEDGER"]).parent / "library"
        (self.library / "workflowy").mkdir(parents=True)
        self.settings = patch.object(A.oc_history_settings, "load",
                                     return_value=type("S", (), {"library_dir": str(self.library)})())
        self.settings.start()
        self.addCleanup(self.settings.stop)
        self.file = "E:\\lib\\workflowy\\prog-ROOT-earlier-record-003.json"
        self.target = self.library / "workflowy" / "prog-ROOT-earlier-record-003.json"
        A.ledger_append({"event": "cut", "dock": "dock-1", "dock_ap": "[ap:DOCK1]", "program": "[ap:ROOT]",
                         "name": "Program · earlier record, cut at -003", "nodes": 4, "moved": 2, "bytes": 40,
                         "working_lane": 1, "file": self.file, "frozen_roots": ["m1", "m2"]})

    def test_refresh_export_refresh_verify_then_the_delete_names_its_verified_export(self):
        """The first refresh gives the export Workflowy's order for the moved roots; the second is the witness."""
        wf = FrozenWorkflowy(self.target)
        rows, _ = asyncio.run(D.export_pending(wf, True))
        self.assertEqual([v for _, v, _ in wf.calls],
                         ["cache.refresh", "export", "cache.refresh", "freeze.verify", "delete", "archives.list"])
        verify, delete = wf.calls[3][2], wf.calls[4][2]
        self.assertEqual(sorted(verify["handles"]), ["m1", "m2", "m9"])  # the receipts' roots and every mark in the file
        self.assertEqual(delete, {"node_handle": "dock-1", "verified_export": self.file})
        self.assertEqual(rows[0]["outcome"], "archived")
        self.assertEqual(D.pending_cuts(A.ledger_read()), [])

    def test_a_changed_or_unknown_answer_deletes_nothing(self):
        for answer in ("changed", "unknown"):
            wf = FrozenWorkflowy(self.target, answers={"m2": answer})
            rows, _ = asyncio.run(D.export_pending(wf, True))
            self.assertNotIn("delete", [v for _, v, _ in wf.calls])
            self.assertEqual(rows[0]["outcome"], "held")
            self.assertIn(f"m2 {answer}", rows[0]["why"])
            self.assertFalse(self.target.exists())  # our own export removed: the next run exports again
            self.assertEqual(len(D.pending_cuts(A.ledger_read())), 1)

    def test_a_daemon_without_freeze_verify_deletes_nothing(self):
        """Rule 2: unknown_operation from freeze.verify is never read as equal."""
        wf = FrozenWorkflowy(self.target, known=False)
        rows, _ = asyncio.run(D.export_pending(wf, True))
        self.assertNotIn("delete", [v for _, v, _ in wf.calls])
        self.assertIn("the daemon has no node.freeze.verify yet", rows[0]["why"])
        self.assertEqual(rows[0]["outcome"], "held")

    def test_a_daemon_that_refuses_verified_export_deletes_nothing_and_keeps_the_file(self):
        """Rule 2: forbidden_parameter on the delete stops it; the delete is never retried without the parameter."""
        wf = FrozenWorkflowy(self.target, known=True)

        async def call(family, verb, params=None, original=wf.call):
            if verb == "delete":
                wf.calls.append((family, verb, params))
                return json.dumps({"success": False, "error": {"code": "forbidden_parameter", "message": "no"}})
            return await original(family, verb, params)
        wf.call = call
        rows, _ = asyncio.run(D.export_pending(wf, True))
        self.assertEqual([v for _, v, _ in wf.calls].count("delete"), 1)
        self.assertEqual(rows[0]["outcome"], "exported_not_deleted")
        self.assertIn("does not know node.delete verified_export", rows[0]["why"])
        self.assertTrue(self.target.exists())

    def test_a_failed_refresh_removes_the_own_export_and_deletes_nothing(self):
        """The witness refresh after the export fails (the one before it passed)."""
        wf = FrozenWorkflowy(self.target)
        original, seen = wf.call, []

        async def call(family, verb, params=None):
            if verb == "cache.refresh":
                seen.append(verb)
                wf.refresh_ok = len(seen) == 1
            return await original(family, verb, params)
        wf.call = call
        rows, _ = asyncio.run(D.export_pending(wf, True))
        self.assertEqual(rows[0]["outcome"], "refresh_failed")
        self.assertEqual(rows[1]["outcome"], "held")
        self.assertEqual([v for _, v, _ in wf.calls], ["cache.refresh", "export", "cache.refresh"])
        self.assertFalse(self.target.exists())

    def test_export_one_records_gone_only_on_typed_not_found(self):
        from workflowy_invocation import WorkflowyToolError
        wf = FrozenWorkflowy(self.target)

        async def typed_not_found(family, verb, params=None, original=wf.call):
            if verb == "export":
                wf.calls.append((family, verb, params))
                return json.dumps({"success": False, "operation": "node.export",
                                   "error": {"code": "not_found", "message": "gone"}})
            return await original(family, verb, params)
        wf.call = typed_not_found
        rows, _ = asyncio.run(D.export_pending(wf, True))
        self.assertEqual(rows[0]["outcome"], "gone")
        self.assertEqual(D.pending_cuts(A.ledger_read()), [])

    def test_export_one_does_not_mark_gone_on_prose_only_not_found(self):
        wf = FrozenWorkflowy(self.target)

        async def prose_not_found(family, verb, params=None, original=wf.call):
            if verb == "export":
                wf.calls.append((family, verb, params))
                return json.dumps({"success": False, "operation": "node.export",
                                   "error": {"code": "operation_failed", "message": "NodeNotFound: node not found"}})
            return await original(family, verb, params)
        wf.call = prose_not_found
        rows, _ = asyncio.run(D.export_pending(wf, True))
        self.assertEqual(rows[0]["outcome"], "export_failed")
        self.assertEqual(len(D.pending_cuts(A.ledger_read())), 1)


if __name__ == "__main__":
    unittest.main()
