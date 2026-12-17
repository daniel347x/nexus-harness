"""Explicit archive cut pure paths: CLI signal handling, export target helpers, offline placement attestation."""
import argparse
import contextlib
import io
import json
from pathlib import Path, PureWindowsPath
import signal
import unittest
from unittest.mock import patch

import oc_archive_cut as A


ROOT_ID = "00000000-0000-4000-8000-000000000000"


def uid(n):
    return f"{n:08x}-1111-4111-8111-111111111111"


ROOT = {"id": ROOT_ID, "uuid": ROOT_ID, "name": "[ap:PROGRM] 🧊 PROGRAM · Test — long title #prog-root", "note": "",
        "parent_id": "vault"}


class ExportFolderTests(unittest.TestCase):
    def test_export_default_follows_the_manager_library_workflowy_folder(self):
        self.assertEqual(A.workflowy_folder("/mnt/e/__daniel347x/__Files/ManagerLibrary"),
                         PureWindowsPath(r"E:\__daniel347x\__Files\ManagerLibrary\workflowy"))
        self.assertEqual(A.workflowy_folder("/mnt/d/Library"), PureWindowsPath(r"D:\Library\workflowy"))

    def test_archive_target_numbered_piece_lands_in_the_workflowy_folder(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            base, win, local = A.archive_target(
                {"title": "Builder — stage 3", "ap_id": "[ap:ABC123]", "uuid": "u" * 36},
                7, library_dir=tmp)
            self.assertEqual(base, "Builder · earlier record, cut at -007")
            self.assertEqual(win.name, "builder-ABC123-earlier-record-007.json")
            self.assertEqual(local, Path(tmp) / "workflowy" / "builder-ABC123-earlier-record-007.json")
            self.assertEqual(win.parts[-2:], ("workflowy", "builder-ABC123-earlier-record-007.json"))


class SignalHandlerTests(unittest.TestCase):
    def test_main_restores_the_callers_sigterm_and_sighup_handlers(self):
        """main() runs in-process in other tests and the daily: a leaked handler turned every later SIGTERM
        in the same process into a KeyboardInterrupt."""
        def callers(signum, frame):
            pass
        saved = {s: signal.signal(s, callers) for s in (signal.SIGTERM, signal.SIGHUP)}
        self.addCleanup(lambda: [signal.signal(s, signal.SIG_DFL if h is None else h) for s, h in saved.items()])
        seen = []

        class Parser:
            def __init__(self, fail=False):
                self.fail = fail

            def parse_args(self, argv):
                seen.append((signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP)))
                if self.fail:
                    raise ValueError("no such dock")
                return argparse.Namespace(dock="u-dock", apply=False, ledger=None, library_dir=None)

        class FakeWFClient:
            async def __aenter__(self):
                return object()

            async def __aexit__(self, exc_type, exc, tb):
                return False

        async def fake_export_cut_dock(*_args, **_kwargs):
            return {"ok": True}

        with patch.object(A, "_build_export_parser", lambda: Parser()), \
                patch.object(A, "_workflowy_client", FakeWFClient), \
                patch.object(A, "export_cut_dock", fake_export_cut_dock), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(A.main(["export", "u-dock"]), 0)
        self.assertIsNot(seen[-1][0], callers)
        self.assertIsNot(seen[-1][1], callers)
        self.assertIs(signal.getsignal(signal.SIGTERM), callers)
        self.assertIs(signal.getsignal(signal.SIGHUP), callers)

        with patch.object(A, "_build_export_parser", lambda: Parser(fail=True)), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(A.main(["export", "u-dock"]), 1)
        self.assertIs(signal.getsignal(signal.SIGTERM), callers)
        self.assertIs(signal.getsignal(signal.SIGHUP), callers)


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

    def test_present_root_gets_exactly_the_expected_placement(self):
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
            self.assertIn("not earlier than", str(raised.exception))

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
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            args = argparse.Namespace(program="[ap:PROGRM]", attest_snapshot="unused.json",
                                      attest_dock="dock", attest_apply=False)
            with self.assertRaises(ValueError) as raised:
                A.run_attestation(args, ledger=Path(tmp) / "cuts.jsonl")
        self.assertIn("no cut receipt", str(raised.exception))

    def test_dry_run_writes_nothing_and_apply_appends_one_event(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "cuts.jsonl"
            A.ledger_append({"event": "cut", "program": "[ap:PROGRM]", "root": ROOT_ID, "dock": "dock",
                             "frozen_roots": [uid(1)], "at": "2026-11-21T19:00:00+00:00"}, path=ledger)
            before = ledger.read_bytes()
            path = Path(tmp) / "inventory.json"
            path.write_text(json.dumps(self.snap()), encoding="utf-8")
            args = argparse.Namespace(program="[ap:PROGRM]", attest_snapshot=str(path),
                                      attest_dock="dock", attest_apply=False)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(A.run_attestation(args, ledger=ledger), 0)
            self.assertIn("DRY RUN: nothing written", out.getvalue())
            self.assertIn('"event": "placement"', out.getvalue())
            self.assertEqual(ledger.read_bytes(), before)  # the dry run wrote nothing
            args.attest_apply = True
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(A.run_attestation(args, ledger=ledger), 0)
            lines = ledger.read_bytes().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(lines[0], before.splitlines()[0])  # the original receipt is byte-identical
            events = A.ledger_read(ledger)
            self.assertEqual(events[-1]["event"], "placement")
            self.assertIn("placement_as_of", events[-1]["evidence"])
            by_root, dock_order = A.recorded_placements(events, ROOT_ID, "[ap:PROGRM]")
            self.assertEqual(by_root[uid(1)][0]["placement"]["original_parent"], ROOT_ID)
            self.assertEqual(by_root[uid(1)][0]["source"], "placement")
            self.assertEqual(dock_order.get("dock"), [uid(1)])

    def test_attest_snapshot_requires_attest_dock(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(A.main(["[ap:PROGRM]", "--attest-snapshot", "unused.json"]), 2)
        self.assertIn("--attest-dock", err.getvalue())
