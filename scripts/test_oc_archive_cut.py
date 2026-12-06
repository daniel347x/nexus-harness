"""Archive cut's pure planner and mocked sequential move protocol; never touches Workflowy."""
import argparse
import asyncio
import contextlib
import io
import json
import signal
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import oc_archive_cut as A
from test_oc_archive_frozen import ROOT, ROOT_ID, node, ripe_facts, uid


def row(n, name, parent="root", ap=None, **kw):
    return {"uuid": f"{n:08x}-1111-2222-3333-444444444444", "parent_id": parent,
            "name": name, "ap_id": ap, "tags": [], "self_bytes": 10, "created_at": 1,
            "modified_at": 1, "note": "", **kw}


async def eligible(wf, root, entry, plan):
    """The per-move recheck the tests below inject: the facts asked again, no scry, no second planner."""
    return {"eligible": True, "reasons": [], "read_seconds": 0}


class ArchiveCut(unittest.TestCase):
    def test_apply_resume_sequential_moves_and_failure_receipt(self):
        root = {"uuid": "root", "name": "[ap:ROOT] Program — long title", "ap_id": "[ap:ROOT]", "tags": ["#prog-root", "#session"]}
        parent = {"id": "parent", "name": "Manager-Session-001"}
        old, socket = row(1, "old"), row(2, "socket")
        plan = {"number": 3,
                "program": [{"row": old, "level": "program", "nodes": 1, "bytes": 10, "member_ids": [old["uuid"]]}],
                "working": [{"row": socket, "level": "Working notes", "nodes": 1, "bytes": 10,
                             "member_ids": [socket["uuid"]]}]}

        class WF:
            def __init__(self, resume=False, fail=False):
                self.calls, self.resume, self.fail = [], resume, fail

            async def call(self, family, verb, params):
                self.calls.append((family, verb, params))
                detail = {}
                if verb == "dock.peek":
                    rows = [{"uuid": "dock", "name": "Program · earlier record, cut at -003", "ap_id": "[ap:DOCK]"}] if params["dock_handle"] == "parent" and self.resume else []
                    if params["dock_handle"] == "dock" and self.resume:
                        rows = [{"uuid": "earlier", "name": A.EARLIER_WORKING}]
                    return json.dumps({"success": True, "rows": rows})
                if verb == "dock.create":
                    assert params["record_kind"] == "scope"
                    detail = {"root_node_ids": ["dock"]}
                if verb == "point.assign_id":
                    assert params["record_kind"] == "scope" and params["ap_id"] == "auto"
                    detail = {"ap_id": "[ap:DOCK]"}
                if verb == "etch":
                    assert params["record_kind"] == "note" and params["nodes"][0]["ap_id"] == "auto"
                    detail = {"root_node_ids": ["earlier"]}
                if verb == "move" and self.fail and params["parent_handle"] == "earlier":
                    return json.dumps({"success": False, "error": "test failure"})
                return json.dumps({"success": True, "detail": detail})

        for resume in (False, True):
            wf = WF(resume)
            out = io.StringIO()
            with patch.object(A, "read_move_evidence", new=eligible), contextlib.redirect_stdout(out):
                asyncio.run(A.apply_cut(wf, root, parent, plan))
            moves = [p for _, v, p in wf.calls if v == "move"]
            self.assertEqual([p["parent_handle"] for p in moves], ["dock", "earlier"])
            self.assertTrue(all(p["position"] == "bottom" for p in moves))
            self.assertEqual(sum(v == "dock.create" for _, v, _ in wf.calls), 0 if resume else 1)
            self.assertFalse(any(v in ("edit", "export", "delete", "cache.refresh") for _, v, _ in wf.calls))
            self.assertIn('"archive_name": "Program · earlier record, cut at -003"', out.getvalue())
            if not resume:
                create = next(p for _, v, p in wf.calls if v == "dock.create")
                self.assertEqual(create["extra_tags"], ["#session"])
                self.assertIn("[ap:ROOT]", create["description"])
        wf, err = WF(resume=True, fail=True), io.StringIO()
        with patch.object(A, "read_move_evidence", new=eligible), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err), self.assertRaises(RuntimeError):
            asyncio.run(A.apply_cut(wf, root, parent, plan))
        self.assertIn("1 confirmed moves", err.getvalue())

    def test_dry_run_never_writes(self):
        root = {"uuid": "root"}
        async def facts_reader(wf, program, root, rows, interface=None):
            return ripe_facts([])
        class WF:
            async def __aenter__(self): return self
            async def __aexit__(self, *exc): pass
        with patch.object(A, "Workflowy", WF), patch.object(A, "read_program", return_value=(root, {}, [], {})), patch.object(A, "read_facts", new=facts_reader), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(asyncio.run(A.run(argparse.Namespace(program="root", apply=False, list=False,
                                                                  move_root_to="session"))), 0)

    def test_apply_then_move_root(self):
        root = {"uuid": "root", "name": "Program", "ap_id": "[ap:ROOT]", "tags": []}
        parent = {"id": "parent", "name": "Manager-Session-001"}
        rows, facts = [node(1, "old #frozen", parent="root")], ripe_facts([uid(1)])
        calls = []
        class WF:
            async def __aenter__(self): return self
            async def __aexit__(self, *exc): pass
            async def call(self, family, verb, params):
                calls.append((verb, params))
                detail = ({"root_node_ids": ["dock"]} if verb == "dock.create" else
                          {"ap_id": "[ap:DOCK]"} if verb == "point.assign_id" else
                          {"root_node_ids": ["earlier"]} if verb == "etch" else {})
                return json.dumps({"success": True, "rows": [], "detail": detail})
        async def facts_reader(wf, program, root, rows, interface=None):
            return facts
        with patch.object(A, "Workflowy", WF), patch.object(A, "read_program", return_value=(root, parent, rows, {})), patch.object(A, "read_facts", new=facts_reader), patch.object(A, "read_move_evidence", new=eligible), contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(A.run(argparse.Namespace(program="root", apply=True, list=False, move_root_to="session")))
        moves = [p for v, p in calls if v == "move"]
        self.assertEqual([(p["node_handle"], p["parent_handle"]) for p in moves],
                         [(uid(1), "dock"), ("root", "session")])


class ExportFolderTests(unittest.TestCase):
    def printed_export(self, library):
        settings = argparse.Namespace(library_dir=library)
        out = io.StringIO()
        with patch.object(A.oc_history_settings, "load", return_value=settings), contextlib.redirect_stdout(out):
            A.print_next_calls({"title": "Builder — stage 3", "ap_id": "[ap:ABC123]", "uuid": "u" * 36}, "dock", "name", 7)
        line = next(l for l in out.getvalue().splitlines() if "verb='export'" in l)
        return json.loads(line.split("params=", 1)[1].rstrip(")"))["output_file"]

    def test_export_default_follows_the_manager_library_workflowy_folder(self):
        self.assertEqual(self.printed_export("/mnt/e/__daniel347x/__Files/ManagerLibrary"),
                         r"E:\__daniel347x\__Files\ManagerLibrary\workflowy\builder-ABC123-earlier-record-007.json")
        self.assertEqual(self.printed_export("/mnt/d/Library"), r"D:\Library\workflowy\builder-ABC123-earlier-record-007.json")


class SignalHandlerTests(unittest.TestCase):
    def test_main_restores_the_callers_sigterm_and_sighup_handlers(self):
        """main() runs in-process in other tests and the daily: a leaked handler turned every later SIGTERM
        in the same process into a KeyboardInterrupt."""
        def callers(signum, frame):
            pass
        saved = {s: signal.signal(s, callers) for s in (signal.SIGTERM, signal.SIGHUP)}
        self.addCleanup(lambda: [signal.signal(s, signal.SIG_DFL if h is None else h) for s, h in saved.items()])

        async def cut_returns(args):
            self.assertIsNot(signal.getsignal(signal.SIGTERM), callers)  # the cut's own handler while it runs
            return 0

        async def cut_fails(args):
            raise ValueError("no such program")

        for fake, code in ((cut_returns, 0), (cut_fails, 1)):
            with patch.object(A, "run", fake), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(A.main(["[ap:ROOT]"]), code)
            self.assertIs(signal.getsignal(signal.SIGTERM), callers)
            self.assertIs(signal.getsignal(signal.SIGHUP), callers)


class PlacementReceiptTests(unittest.TestCase):
    """WO2-2 as amended ([ap:CJ00F8]): the cut receipt keeps each moved root's original parent and
    order anchors, and the ledger gains one append-only placement event type."""

    def test_plan_cut_records_document_order_anchors(self):
        rows = [node(2, "kept", parent=ROOT_ID), node(1, "old #frozen", parent=ROOT_ID),
                node(3, "younger", parent=ROOT_ID)]
        plan = A.plan_cut(ROOT, rows, ripe_facts([uid(1)]))
        piece = next(e for e in plan["program"] if e["row"]["id"] == uid(1))
        self.assertEqual(piece["after"], uid(2))  # document order, every program sibling
        self.assertEqual(piece["before"], uid(3))
        self.assertEqual(piece["original_parent"], ROOT_ID)
        # a staying candidate carries the same anchors
        facts = ripe_facts([uid(4), uid(1)], verified={uid(4): "changed", uid(1): "equal"})
        rows = [node(4, "stays #frozen", parent=ROOT_ID), node(1, "old #frozen", parent=ROOT_ID),
                node(2, "kept", parent=ROOT_ID)]
        plan = A.plan_cut(ROOT, rows, facts)
        stays = next(e for e in plan["stays"] if e["row"]["id"] == uid(4))
        self.assertIsNone(stays["after"])
        self.assertEqual(stays["before"], uid(1))
        # first child: null before it; last child: null after it
        rows = [node(1, "old #frozen", parent=ROOT_ID), node(2, "kept", parent=ROOT_ID)]
        plan = A.plan_cut(ROOT, rows, ripe_facts([uid(1)]))
        piece = next(e for e in plan["program"] if e["row"]["id"] == uid(1))
        self.assertIsNone(piece["after"])
        self.assertEqual(piece["before"], uid(2))

    def test_record_cut_keeps_old_fields_and_adds_placements_in_move_order(self):
        root = {"uuid": "root", "name": "[ap:ROOT] Program", "ap_id": "[ap:ROOT]", "tags": []}
        dock = {"uuid": "dock", "ap_id": "[ap:DOCK]"}
        first, second, legacy = row(1, "first"), row(2, "second"), row(3, "legacy")
        moved = [{"row": first, "level": "program", "nodes": 1, "bytes": 10,
                  "original_parent": "root", "after": None, "before": second["uuid"]},
                 {"row": second, "level": "program", "nodes": 1, "bytes": 10,
                  "original_parent": "root", "after": first["uuid"], "before": None},
                 {"row": legacy, "level": "Working notes", "nodes": 1, "bytes": 10}]
        receipt = A.record_cut(root, {"number": 4}, dock, "name", "path.json", moved, dock_nodes=5)
        self.assertEqual([p["root"] for p in receipt["placements"]], [first["uuid"], second["uuid"]])
        self.assertEqual(receipt["placements"][0], {"root": first["uuid"], "original_parent": "root",
                                                    "after": None, "before": second["uuid"]})
        self.assertEqual(receipt["placements"][1], {"root": second["uuid"], "original_parent": "root",
                                                    "after": first["uuid"], "before": None})
        self.assertEqual(receipt["frozen_roots"], [first["uuid"], second["uuid"], legacy["uuid"]])
        for field in ("event", "program", "root", "program_title", "dock", "dock_ap", "name", "file",
                      "number", "moved", "nodes", "bytes", "working_lane", "frozen_roots", "stopped",
                      "dock_nodes"):
            self.assertIn(field, receipt)
        self.assertEqual(A.ledger_read()[-1]["placements"], receipt["placements"])
        # the signal-stopped receipt carries the same field
        stopped = A.record_cut(root, {"number": 4}, dock, "name", "path.json", moved[:1],
                               stopped=True, dock_nodes=5)
        self.assertTrue(stopped["stopped"])
        self.assertEqual([p["root"] for p in stopped["placements"]], [first["uuid"]])

    def test_record_cut_without_anchors_has_empty_placements(self):
        root = {"uuid": "root", "name": "[ap:ROOT] Program", "ap_id": "[ap:ROOT]", "tags": []}
        moved = [{"row": row(1, "old"), "level": "program", "nodes": 1, "bytes": 10}]
        receipt = A.record_cut(root, {"number": 1}, {"uuid": "dock"}, "name", "path.json", moved)
        self.assertEqual(receipt["placements"], [])

    def test_pending_cuts_ignores_the_placement_event_and_the_new_field(self):
        import oc_archive_daily as D
        cut = {"event": "cut", "program": "[ap:P]", "root": "root", "dock": "dock", "moved": 1,
               "nodes": 2, "bytes": 20, "working_lane": 0, "frozen_roots": ["a"],
               "placements": [{"root": "a", "original_parent": "root", "after": None, "before": "b"}]}
        placement = {"event": "placement", "program": "[ap:P]", "root": "root", "dock": "dock",
                     "placements": [{"root": "a", "original_parent": "root", "after": None, "before": None}],
                     "unplaced": [], "evidence": {}}
        self.assertEqual(D.pending_cuts([placement]), [])
        self.assertEqual(D.pending_cuts([cut, placement]), D.pending_cuts([cut]))
        old = {key: value for key, value in cut.items() if key != "placements"}
        merged_new, merged_old = D.pending_cuts([cut])[0], D.pending_cuts([old])[0]
        for field in ("dock", "event", "nodes", "moved", "bytes", "working_lane", "frozen_roots"):
            self.assertEqual(merged_new[field], merged_old[field])


class AttestationTests(unittest.TestCase):
    """The older-cut route: an explicit, dry-run-by-default, append-only attestation built only from a
    retained pre-cut inventory snapshot."""

    def snap(self, *, stamp="2026-11-20T00:00:00Z", complete=True,
             priority_order=((2, 0), (1, 1), (3, 2))):
        rows = [{"id": ROOT_ID, "parent_id": "vault", "priority": None, "name": ROOT["name"], "note": "",
                 "created_at": 1, "modified_at": 1}]
        rows += [{"id": uid(n), "parent_id": ROOT_ID, "priority": p, "name": f"node {n}", "note": "",
                  "created_at": 1, "modified_at": 1} for n, p in priority_order]
        return {"snapshot_timestamp": stamp, "inventory_complete": complete, "read_warnings": [],
                "nodes_export": {"nodes": rows}}

    def test_present_root_gets_exactly_the_planner_placement(self):
        event = A.attest_placements(self.snap(), "[ap:PROGRM]", "dock", [uid(1)],
                                    cut_ats=["2026-11-21T19:00:00+00:00"])
        self.assertEqual(event["event"], "placement")
        self.assertEqual(event["program"], "[ap:PROGRM]")
        self.assertEqual(event["root"], ROOT_ID)
        self.assertEqual(event["dock"], "dock")
        self.assertEqual(event["placements"], [{"root": uid(1), "original_parent": ROOT_ID,
                                                "after": uid(2), "before": uid(3)}])
        self.assertEqual(event["unplaced"], [])
        self.assertEqual(event["evidence"]["snapshot_timestamp"], "2026-11-20T00:00:00Z")
        self.assertEqual(event["evidence"]["placement_as_of"], "2026-11-20T00:00:00Z")
        self.assertEqual(event["evidence"]["cut_at"], "2026-11-21T19:00:00+00:00")

    def test_absent_root_goes_to_unplaced(self):
        event = A.attest_placements(self.snap(), "[ap:PROGRM]", "dock", [uid(9), uid(1)],
                                    cut_ats=["2026-11-21T19:00:00+00:00"])
        self.assertEqual(event["unplaced"], [{"root": uid(9), "why": "absent from the snapshot"}])
        self.assertEqual(len(event["placements"]), 1)

    def test_snapshot_at_or_after_the_cut_is_refused(self):
        for stamp, at in (("2026-11-21T00:00:00Z", "2026-11-20T19:00:00Z"),
                          ("2026-11-20T00:00:00Z", "2026-11-20T00:00:00Z")):
            with self.assertRaises(ValueError) as raised:
                A.attest_placements(self.snap(stamp=stamp), "[ap:PROGRM]", "dock", [uid(1)], cut_ats=[at])
            self.assertIn("proves nothing", str(raised.exception))

    def test_other_program_snapshot_is_refused(self):
        with self.assertRaises(ValueError) as raised:
            A.attest_placements(self.snap(), "[ap:OTHER]", "dock", [uid(1)])
        self.assertIn("refused", str(raised.exception))

    def test_incomplete_snapshot_is_refused(self):
        with self.assertRaises(ValueError) as raised:
            A.attest_placements(self.snap(complete=False), "[ap:PROGRM]", "dock", [uid(1)])
        self.assertIn("inventory_complete", str(raised.exception))

    def test_parent_cycle_snapshot_is_refused(self):
        snap = self.snap()
        snap["nodes_export"]["nodes"][1]["parent_id"] = uid(3)
        snap["nodes_export"]["nodes"][3]["parent_id"] = uid(2)
        with self.assertRaises(ValueError) as raised:
            A.attest_placements(snap, "[ap:PROGRM]", "dock", [uid(1)])
        self.assertIn("parent-pointer cycle", str(raised.exception))

    def test_refuses_a_dock_no_cut_receipt_names(self):
        with self.assertRaises(ValueError) as raised:
            args = argparse.Namespace(program="[ap:PROGRM]", attest_snapshot="unused.json",
                                      attest_dock="dock", attest_apply=False)
            A.run_attestation(args)
        self.assertIn("no cut receipt", str(raised.exception))

    def test_dry_run_writes_nothing_and_apply_appends_one_event(self):
        A.ledger_append({"event": "cut", "program": "[ap:PROGRM]", "root": ROOT_ID, "dock": "dock",
                         "frozen_roots": [uid(1)], "at": "2026-11-21T19:00:00+00:00"})
        before = A.ledger_path().read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "inventory.json"
            path.write_text(json.dumps(self.snap()), encoding="utf-8")
            args = argparse.Namespace(program="[ap:PROGRM]", attest_snapshot=str(path),
                                      attest_dock="dock", attest_apply=False)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(asyncio.run(A.run(args)), 0)
            self.assertIn("unobserved", out.getvalue())
            self.assertIn('"event": "placement"', out.getvalue())
            self.assertEqual(A.ledger_path().read_bytes(), before)  # the dry run wrote nothing
            args.attest_apply = True
            with contextlib.redirect_stdout(io.StringIO()):
                asyncio.run(A.run(args))
        lines = A.ledger_path().read_bytes().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], before.splitlines()[0])  # the original receipt is byte-identical
        events = A.ledger_read()
        self.assertEqual(events[-1]["event"], "placement")
        self.assertIn("placement_as_of", events[-1]["evidence"])
        by_root, dock_order = A.recorded_placements(events, ROOT_ID, "[ap:PROGRM]")
        self.assertEqual(by_root[uid(1)][0]["placement"]["original_parent"], ROOT_ID)
        self.assertEqual(by_root[uid(1)][0]["source"], "placement")
        self.assertEqual(dock_order.get("dock"), [uid(1)])

    def test_attest_flags_need_the_snapshot(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            A.main(["[ap:PROGRM]", "--attest-dock", "dock"])
