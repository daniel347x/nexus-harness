"""Missing disposable registry data is reported, not migrated. Offline; no real files/state/network changed."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_registry as R
import oc_pack as P
import oc_seat as S
import oc_seatbases as B
import oc_sessions as V
import oc_measure as M
import oc_ask as A

NOTICE = "costs, sizes and cache information may be missing"


def data():
    return {"packages": {"pkg": {"name": "test", "path": "unused", "bytes": 100,
            "est_tokens": 25, "sections": [], "warm": {"agent|model": {
            "prefix_tokens": 30, "hits": 1, "misses": 0, "last_warm": {"cost": .1}}}}},
            "seat_bases": {"sb-test": {"id": "sb-test", "agent": "agent", "model": "model",
            "program": "[ap:PROGRM]", "package": "pkg"}}}


def turn():
    return {"info": {"role": "assistant", "time": {"created": 210, "completed": 211},
                    "cost": .25, "tokens": {"cache": {"read": 30, "write": 0}, "output": 1}},
            "parts": [{"type": "text", "text": "done"}]}


class RegistryNotices(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "registry.json"
        self.out, self.err = io.StringIO(), io.StringIO()
        self.enterContext(patch.object(P, "REGISTRY", self.path))
        self.enterContext(patch.object(B, "REGISTRY", self.path))
        self.enterContext(contextlib.redirect_stdout(self.out))
        self.enterContext(contextlib.redirect_stderr(self.err))

    def put(self, reg):
        self.path.write_text(json.dumps(reg), encoding="utf-8")

    def test_missing_registry_load_warns_without_recreating(self):
        self.assertEqual(P.load_registry(), {"packages": {}, "seat_bases": {}})
        self.assertIn(NOTICE, self.err.getvalue())
        self.assertFalse(self.path.exists())

    def test_broken_registry_load_warns_without_overwriting(self):
        self.path.write_text("{broken", encoding="utf-8")
        self.assertEqual(P.load_registry()["packages"], {})
        self.assertIn("unreadable", self.err.getvalue())
        self.assertEqual(self.path.read_text(), "{broken")

    def test_wrong_shape_is_unavailable_not_traceback(self):
        for reg in ([], None, {"packages": [], "seat_bases": {"bad": 1}}):
            with self.subTest(reg=reg):
                self.put(reg)
                _, notices = R.read_registry(self.path)
                self.assertTrue(notices)

    def test_missing_registry_visible_in_cli_and_boom_block(self):
        report = "\n".join(B.block("[ap:PROGRM]"))
        self.assertIn(NOTICE, report)
        self.assertNotIn("$0.00", report)

    def test_individually_deleted_base_reported_beside_surviving_base(self):
        self.put(data())
        report = "\n".join(B.block("[ap:PROGRM]", expected_bases=["sb-test", "sb-deleted"]))
        self.assertIn("sb-deleted", report)
        self.assertIn(NOTICE, report)
        self.assertIn("$0.10", report)

    def test_missing_package_entry_has_unknowns_not_zero_cost(self):
        reg = data(); reg["packages"].clear(); self.put(reg)
        rows, notices = B.diagnostics("[ap:PROGRM]")
        self.assertTrue(notices)
        self.assertIsNone(rows[0]["warm_cost"])
        self.assertIsNone(rows[0]["hits"])
        self.assertIsNone(rows[0]["sections"])
        self.assertIn("? / ?", "\n".join(B.table(rows)))

    def test_missing_warm_entry_keeps_sizes_and_warns(self):
        reg = data(); reg["packages"]["pkg"]["warm"].clear(); self.put(reg)
        rows, notices = B.diagnostics()
        self.assertEqual(rows[0]["bytes"], 100)
        self.assertIsNone(rows[0]["warm_cost"])
        self.assertIn("warm-up", " ".join(notices))

    def test_workflowy_snapshot_contains_warning_and_session_total(self):
        p = V.Program("PROGRM")
        p.conductors[1] = V.Node({"id": "ses_c", "title": "test", "cost": 2.5,
                                 "time": {"created": 100, "updated": 200}}, "conductor")
        tree = V.to_tree(p, {})
        self.assertIn("$2.50", tree["name"])
        self.assertIn(NOTICE, json.dumps(tree, ensure_ascii=False))
        self.assertEqual(V.total_tracked([p], []), 2.5)
        self.assertFalse(self.path.exists())

    def test_pack_status_and_seat_list_report_missing_data(self):
        self.assertEqual(P.cmd_status(argparse.Namespace()), 0)
        self.assertEqual(S.cmd_list(argparse.Namespace(program=None)), 0)
        self.assertGreaterEqual(self.out.getvalue().count(NOTICE), 2)

    def test_missing_package_refuses_runtime_use_before_paid_call(self):
        with patch.object(P, "create_session") as create:
            with self.assertRaisesRegex(SystemExit, NOTICE):
                P.do_warm({"packages": {}}, "gone", "agent", "model")
            create.assert_not_called()
        with self.assertRaisesRegex(SystemExit, NOTICE):
            P.resolve_pkg({"packages": {}}, "gone")

    def test_missing_render_file_refuses_before_paid_call(self):
        reg = data(); reg["packages"]["pkg"]["path"] = str(self.path.parent / "gone.md")
        with patch.object(P, "create_session") as create, self.assertRaisesRegex(SystemExit, NOTICE):
            P.do_warm(reg, "pkg", "agent", "model")
        create.assert_not_called()

    def test_record_hit_does_not_resurrect_deleted_registry(self):
        stale = data()
        with patch.object(P, "save_registry") as save:
            self.assertEqual(P.record_hit(stale, "pkg", "agent|model", turn(), 30), "unavailable")
            save.assert_not_called()
        self.assertIn(NOTICE, self.err.getvalue())
        self.assertFalse(self.path.exists())

    def test_record_hit_missing_warm_is_unavailable(self):
        reg = data(); reg["packages"]["pkg"]["warm"].clear(); self.put(reg)
        with patch.object(P, "save_registry") as save:
            self.assertEqual(P.record_hit(reg, "pkg", "agent|model", turn(), 30), "unavailable")
            save.assert_not_called()

    def test_record_hit_still_updates_an_available_entry(self):
        reg = data(); self.put(reg)
        self.assertEqual(P.record_hit(reg, "pkg", "agent|model", turn(), 30), "hit")
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["packages"]["pkg"]["warm"]["agent|model"]["hits"], 2)

    def test_wait_reports_session_cost_when_base_or_package_is_missing(self):
        s = {"id": "ses_test", "time": {"created": 200},
             "metadata": {"kind": "seat", "seat_base": "sb-test", "package": "pkg"}}
        for reg in ({"packages": {}, "seat_bases": {}},
                    {"packages": {}, "seat_bases": data()["seat_bases"]}):
            with self.subTest(reg=reg), patch.object(S, "poll_done", return_value=(True, [turn()])), \
                 patch.object(S, "oc_request", return_value=(200, s)), patch.object(S.time, "sleep"), \
                 patch.object(S, "reg_lock", contextlib.nullcontext), patch.object(S, "load_registry", return_value=reg):
                self.assertEqual(S.do_wait("ses_test", 1), 0)
        self.assertEqual(self.out.getvalue().count("1 turn(s) · $0.2500"), 2)
        self.assertGreaterEqual(self.out.getvalue().count(NOTICE), 2)

    def test_run_with_missing_base_does_not_fork(self):
        with patch.object(S, "reg_lock", contextlib.nullcontext), patch.object(S, "fork_session") as fork, \
             self.assertRaisesRegex(SystemExit, NOTICE):
            S.cmd_run(argparse.Namespace(base="gone"))
        fork.assert_not_called()

    def test_missing_package_does_not_warm(self):
        reg = data(); reg["packages"].clear(); self.put(reg)
        with patch.object(S, "reg_lock", contextlib.nullcontext), patch.object(S, "do_warm") as warm, \
             self.assertRaisesRegex(SystemExit, NOTICE):
            S.ensure_warm("sb-test")
        warm.assert_not_called()

    def test_missing_lease_release_is_reported_noop(self):
        with patch.object(S, "reg_lock", contextlib.nullcontext), patch.object(S, "save_registry") as save:
            self.assertEqual(S.cmd_release(argparse.Namespace(base="gone")), 0)
            save.assert_not_called()
        self.assertIn(NOTICE, self.out.getvalue())

    def test_keeper_does_not_recreate_absent_registry(self):
        with patch.object(S, "reg_lock", contextlib.nullcontext), patch.object(S, "save_registry") as save:
            self.assertEqual(S.cmd_keeper(argparse.Namespace()), 0)
            save.assert_not_called()

    def test_helper_base_missing_reports_fallback(self):
        with patch.object(S, "reg_lock", contextlib.nullcontext):
            self.assertIsNone(S.ensure_helper_base("gone", "agent", "model", set()))
        self.assertIn(NOTICE, self.err.getvalue())

    def test_measure_without_registry_warns_and_still_estimates(self):
        with patch.object(M, "agent_model", return_value="model"), \
             patch.object(M, "_run", new=AsyncMock(return_value=(["measurement available"], 0))):
            self.assertEqual(M.main(["--symbols", "some_symbol", "--agent", "opus55"]), 0)
        self.assertIn(NOTICE, self.err.getvalue())
        self.assertIn("labelled estimate", self.err.getvalue())
        self.assertIn("measurement available", self.out.getvalue())

    def test_ask_missing_feedback_still_reports_own_cost(self):
        reg = data()
        s = {"id": "ses_test", "time": {"created": 200}, "metadata": {"kind": "seat"}}
        with contextlib.ExitStack() as stack:
            for name, value in {"load_registry": reg, "resolve_pkg": ("pkg", reg["packages"]["pkg"]),
                                "warm_state": ("warm", {"sid": "ses_warm", "prefix_tokens": 30}),
                                "load_config": {}, "fork_session": "ses_test", "wait_idle": [turn()],
                                "oc_request": (200, s), "send_parts": None, "record_hit": "unavailable"}.items():
                stack.enter_context(patch.object(A, name, return_value=value))
            stack.enter_context(patch.object(sys, "argv", ["oc_ask", "--package", "pkg", "--delta-text", "task", "--keep"]))
            self.assertEqual(A.main(), 0)
        self.assertIn("seat total $0.2500", self.out.getvalue())
        self.assertIn(NOTICE, self.out.getvalue())


if __name__ == "__main__":
    unittest.main()
