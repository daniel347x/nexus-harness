"""Archive cut's pure planner and mocked sequential move protocol; never touches Workflowy."""
import argparse
import asyncio
import contextlib
import io
import json
import signal
import unittest
from unittest.mock import patch

import oc_archive_cut as A
from test_oc_archive_frozen import node, ripe_facts, uid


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
                    detail = {"root_node_ids": ["dock"]}
                if verb == "point.assign_id":
                    detail = {"ap_id": "[ap:DOCK]"}
                if verb == "etch":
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
