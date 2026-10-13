"""Real receipt/proof/reader/journal/engine; native/source/input/attendance are doubles.

Every new private receipt and production pointer is under this test's temp root.
No installed Claude, token, daemon, tmux or paid inference is contacted.
"""
import copy
import hashlib
import json
import os
from argparse import Namespace
from contextlib import ExitStack
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_claude_controller as fixture
from test_claude_reader import uid

cc = fixture.cc


class PerBuildTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.stack = ExitStack()
        self.private = Path(self.temp.name) / "state"
        self.private.mkdir(mode=0o700)
        self.stack.enter_context(patch.object(cc, "PRIVATE_ROOT", self.private))
        self.stack.enter_context(patch.object(cc, "claude_trusts", return_value=True))  # temp cwd; trust tested separately
        original_record = fixture.record
        self.stack.enter_context(patch.object(fixture, "record", side_effect=lambda *a, **kw:
            original_record(*a, **{**kw, "version": kw.get("version", "2.1.296")})))
        self.q = fixture.QualificationTests()
        self.q.native_version = "2.1.296"
        self.q.setUp()
        self.f = self.q.f
        self.final = self.q.complete_final_proof()
        self.link = cc.publish_build_qualification(self.q.c)
        self.writers = []

    def tearDown(self):
        for writer in self.writers:
            writer.close()
        self.q.tearDown()
        self.stack.close()
        self.temp.cleanup()

    def new_run(self, version="2.1.296", session=None, rows=None, bare=False):
        session = session or uid(900 + len(self.writers))
        directory = self.private / ("production-" + session)
        directory.mkdir(mode=0o700)
        root = self.private / "production-projects"
        root.mkdir(exist_ok=True)
        path = root / (session + ".jsonl")
        if rows is not None:
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        meta = {"schemaVersion": 1, "generation": "generation-" + session, "session": session,
                "root": str(root), "cwd": str(self.f.directory), "model": "claude-opus-5-5", "effort": "xhigh",
                "permission": "default", "pane": "%9", "socket": str(directory / "tmux.sock"),
                "native": [123, "start"], "server": [124, "start"], "cliVersion": version,
                "supervisor": list(cc.process_identity(os.getpid())), "production": True,
                "argv": [str(cc.CLAUDE), "--strict-mcp-config", "--mcp-config", str(directory / "mcp.json"),
                         "--settings", str(directory / "settings.json")], "resumePromptSnapshot": "fresh-session"}
        cc.write_private(directory / "launch.json", meta)
        cc.write_private(directory / "settings.json", cc.launch_settings(directory))
        cc.write_private(directory / "mcp.json", {"mcpServers": {"workflowy": {"type": "http", "url": cc.WORKFLOWY_URL,
            "headers": {"Authorization": "Bearer OFFLINE_DOUBLE"}}}})
        build = copy.deepcopy(self.final["build"])
        build["version"] = version if bare else version + " (double)"
        cc.write_private(directory / "build.json", build)
        cc.write_private(directory / "build-receipt.json", self.link)
        self.add_writer(directory, meta, session)
        observed = {**self.f.observed, "dead": False, "socket": meta["socket"], "generation": meta["generation"]}
        controller = cc.ClaudeController(directory, run=self.f.run_native, probe=lambda: observed,
                                         journal_root=self.q.c.journal_root)
        controller._test_observed = observed
        controller._test_path = path
        self.hook(controller, "SessionStart")
        self.hook(controller, "statusLine", model="claude-opus-5-5", effort="xhigh")
        return controller

    def add_writer(self, directory, meta, session):
        self.writers.append(cc.WriterLock(meta["root"], session))
        path = directory / "writer.json"
        sessions = cc.read_private(path)["sessions"] if path.exists() else []
        cc.write_private(path, {"generation": meta["generation"], "supervisor": meta["supervisor"],
                               "sessions": sessions + [session]})

    def hook(self, c, kind, **extra):
        event = {"generation": c.meta["generation"], "session": c.session, "cwd": c.meta["cwd"],
                 "transcript": str(c._test_path), "kind": kind, "sequence": c.seq + 1,
                 "entryAt": max(cc.time.monotonic_ns(), c.entry_at + 1), **extra}
        # Use the real telemetry stream and consume it, not a boolean qualification substitute.
        with (c.directory / "telemetry.jsonl").open("a") as stream:
            stream.write(json.dumps(event) + "\n")
        with c._authority():
            c.refresh()
        return event

    def test_completed_n3_receipt_survives_original_process_death_and_new_empty_launch(self):
        self.q.c._invalidate("offline original process exited", "dead")
        self.f.observed["dead"] = True
        before = len(self.f.commands)
        # This changes ONLY the old process double; the fresh process has its own corroboration.
        c = self.new_run()
        c._test_observed["dead"] = False
        state = c.state()
        self.assertTrue(state["capabilities"]["productionQualified"])
        self.assertEqual(state["capabilities"]["qualificationScope"], "qualified-build")
        self.assertEqual(state["capabilities"]["nativeControls"]["effort"], ["low", "medium", "high", "xhigh", "max"])
        self.assertEqual(state["activity"], "idle-candidate")
        self.assertIsNone(state["managedTarget"]["leafUuid"])
        self.assertFalse(c._test_path.exists(), "self-check never creates or repairs the native transcript")
        launch = cc.read_private(c.directory / "launch-qualification.json", cc.LAUNCH_METADATA_LIMIT)
        self.assertEqual(launch["build"]["version"], "2.1.296 (double)")
        self.assertFalse(any("send-keys" in argv for argv, _ in self.f.commands[before:]))

    def test_receipt_survives_claude_code_deleting_the_old_qualification_transcript(self):
        # Claude Code deletes transcripts older than cleanupPeriodDays (default 30) at startup;
        # the sealed private evidence must not expire with it (no monthly re-qualification).
        self.q.c._invalidate("offline original process exited", "dead")
        self.f.observed["dead"] = True
        original = Path(self.final["boundary"]["transcript"])
        self.assertTrue(original.exists())
        original.unlink()
        c = self.new_run()
        c._test_observed["dead"] = False
        self.assertTrue(c.state()["capabilities"]["productionQualified"])

    def test_same_major_update_adopted_major_change_and_config_source_mismatch_refused(self):
        c = self.new_run("2.9.1")
        self.assertTrue(c.state()["capabilities"]["productionQualified"])
        self.assertEqual(cc.read_private(c.directory / "launch-qualification.json", cc.LAUNCH_METADATA_LIMIT)["build"]["version"], "2.9.1 (double)")
        bare = self.new_run("2.9.2", bare=True)
        self.assertTrue(bare.state()["capabilities"]["productionQualified"])
        for version, source, model, permission, changed in (
                ("3.0.0", self.q.source, "claude-opus-5-5", "default", "major version"),
                ("2.9.1", {**self.q.source, "companion": {**self.q.source["companion"], "blobs": {"source": "0" * 64}}}, "claude-opus-5-5", "default", "source tree"),
                ("2.9.1", self.q.source, "claude-sonnet-5", "default", "launch model family"),
                ("2.9.1", self.q.source, "claude-opus-5-5", "plan", "permission")):
            with self.subTest(changed=changed):
                build = {**self.final["build"], "version": version + " (double)"}
                with self.assertRaises(cc.QualificationMismatch) as mismatch:
                    cc.matching_build_receipt(source, build, {**c.meta, "model": model, "permission": permission})
                self.assertIn(changed, str(mismatch.exception))
                self.assertIn("--qualify-build", str(mismatch.exception))
        c = self.new_run("3.0.0")
        self.assertFalse(c.state()["capabilities"]["nativeInput"])

    def test_corrupt_attended_receipt_or_older_send_provenance_cannot_qualify_new_launch(self):
        c = self.new_run()
        self.assertTrue(c.state()["capabilities"]["productionQualified"])
        path = self.q.c._operation_path("n3-first")
        row = self.q.c._read_operation(path)
        row["evidence"]["promptEntryAt"] = row["entryBoundary"]
        self.q.c._save_operation(row)
        self.assertFalse(c.state()["capabilities"]["nativeInput"])

    def test_clear_and_resume_rebind_same_process_drop_old_target_epoch_and_arms(self):
        c = self.new_run()
        for index, command in enumerate(("clear", "resume", "resume-same-id")):
            old = c.state()
            old_target, old_epoch = old["managedTarget"]["targetRef"], old["managedTarget"]["fileEpoch"]
            c.arm_state = ("must not survive",)
            c.browser_arm = {"armId": "must not survive"}
            self.hook(c, "SessionEnd")
            self.assertFalse(c.state()["capabilities"]["nativeInput"])
            session = c.session if command == "resume-same-id" else uid(950 + index)
            c._test_path = Path(c.meta["root"]) / (session + ".jsonl")
            if command == "resume":
                rows = [fixture.record(701, content="resumed prompt", sessionId=session, cwd=c.meta["cwd"], version="2.1.100"),
                        fixture.record(702, 701, "assistant", [{"type": "text", "text": "resumed answer"}], sessionId=session, cwd=c.meta["cwd"], version="2.1.100")]
                rows[-1]["message"]["stop_reason"] = "end_turn"
                c._test_path.write_text("".join(json.dumps(r) + "\n" for r in rows))
            self.hook(c, "SessionStart", session=session)
            self.assertFalse(c.state()["capabilities"]["nativeInput"], "no writer/statusLine yet")
            if command != "resume-same-id": self.add_writer(c.directory, c.meta, session)
            self.hook(c, "statusLine", model="claude-opus-5-5", effort="xhigh")
            new = c.state()
            self.assertTrue(new["capabilities"]["productionQualified"], command)
            self.assertEqual(new["identity"]["session"], session)
            self.assertEqual(new["identity"]["generation"], old["identity"]["generation"])
            self.assertNotEqual(new["managedTarget"]["targetRef"], old_target)
            self.assertNotEqual(new["managedTarget"]["fileEpoch"], old_epoch)
            self.assertIsNone(c.arm_state)
            self.assertIsNone(c.browser_arm)
            self.assertIsNone(c.turn)
            self.assertEqual(c.ownership, "released")

    def test_process_server_start_and_writer_loss_are_sticky_invalidations(self):
        for index, defect in enumerate(("dead", "server", "native", "pane", "writer")):
            with self.subTest(defect=defect):
                c = self.new_run(session=uid(980 + index))
                self.assertTrue(c.state()["capabilities"]["productionQualified"])
                if defect == "writer":
                    self.writers[-1].close()
                elif defect in ("server", "native"):
                    c._test_observed[defect] = [123, "different-start"]
                else:
                    c._test_observed[defect] = True if defect == "dead" else "%8"
                self.assertFalse(c.state()["capabilities"]["nativeInput"])
                self.assertEqual(c.binding, "invalid")
                self.hook(c, "SessionStart")
                self.assertEqual(c.binding, "invalid")

    def test_zero_inference_selfcheck_requires_correlated_hooks_and_private_mcp_layout(self):
        for index, defect in enumerate(("status", "session", "order", "mcp", "settings")):
            with self.subTest(defect=defect):
                c = self.new_run(session=uid(1000 + index))
                self.assertTrue(c.state()["capabilities"]["productionQualified"])
                if defect == "status": c.status_line = None
                elif defect == "session": c.status_line["session"] = uid(1234)
                elif defect == "order": c.status_line["entryAt"] = c.session_start["entryAt"]
                else: cc.write_private(c.directory / (defect + ".json"), {})
                with self.assertRaises(cc.ControllerError): c._launch_self_check()
                self.assertIsNone(c._qualification())

    def test_fresh_empty_target_first_send_requires_new_record_and_post_start_provenance(self):
        c = self.new_run()
        state = c.state()
        page = c.reader.events(targetRef=state["managedTarget"]["targetRef"])
        self.assertEqual(page["events"], [])
        self.assertEqual(page["status"], "complete")
        f = self.f
        saved = f.controller, f.reader, f.target, f.meta, f.path
        f.controller, f.reader, f.target, f.meta, f.path = c, c.reader, page["targetRef"], c.meta, c._test_path
        try:
            request = f.arm("first fresh conversation prompt", operation_id="fresh-first")
            self.assertEqual(c.browser_request("send", request)["state"], "pending")
            self.assertEqual(c.browser_request("delivery", {"deliveryId": "fresh-first"})["state"], "pending")
            row = fixture.record(801, content=request["text"], sessionId=c.session, cwd=c.meta["cwd"])
            c._test_path.write_text(json.dumps(row) + "\n")
            self.hook(c, "UserPromptSubmit", promptHash=hashlib.sha256(request["text"].encode()).hexdigest())
            result = c.browser_request("delivery", {"deliveryId": "fresh-first"})
            self.assertEqual(result["state"], "confirmed")
            self.assertEqual(result["evidence"]["uuid"], uid(801))
            self.assertEqual(result["evidence"]["fileEpoch"], page["fileEpoch"])
            context = c.reader.context(page["targetRef"], 1)
            self.assertIn(request["text"], context["text"])
            self.assertIsNone(context["leafUuid"], "managed root identity stays pinned while its unique prose extension is read")
        finally:
            f.controller, f.reader, f.target, f.meta, f.path = saved

    def test_production_launch_real_path_adopts_receipt_publishes_and_sends_no_input(self):
        calls, captured = [], []
        directory = self.private / "ordinary-launch"
        root = self.private / "launcher-projects"
        root.mkdir()
        args = Namespace(production=True, attended=False, allow_inference=False, resume=None,
            model="claude-opus-5-5", effort="xhigh", permission="default", run_name="ordinary-launch",
            cwd=str(self.f.directory), state_dir=str(directory), root=str(root))
        real_identity, publish = cc.process_identity, cc.publish_production_run
        def identity(pid):
            if int(pid) == 888888:
                return None if (self.private / "current-production.json").exists() else (888888, "native")
            if int(pid) == 888889: return (888889, "server")
            return real_identity(pid)
        def run(argv, **kw):
            calls.append(argv)
            out = (b'{"loggedIn":true,"authMethod":"claude.ai","apiProvider":"firstParty"}' if "auth" in argv else
                   b'--append-system-prompt <prompt>' if "--help" in argv else
                   b'2.1.296 (double)' if "--version" in argv else
                   b'%9\t888888\t888889\n' if "new-session" in argv else b'')
            if "set-option" in argv:
                meta = cc.read_private(directory / "launch.json", cc.LAUNCH_METADATA_LIMIT)
                payload = {"session_id": meta["session"], "transcript_path": str(root / (meta["session"] + ".jsonl")),
                           "cwd": meta["cwd"], "model": "claude-opus-5-5", "effort": "xhigh"}
                cc.emit_telemetry(directory, "SessionStart", json.dumps(payload).encode())
                cc.emit_telemetry(directory, "statusLine", json.dumps(payload).encode())
            return subprocess.CompletedProcess(argv, 0, out, b'')
        def probe(c):
            return {**self.f.observed, "dead": False, "native": c.meta["native"], "execNative": c.meta["native"],
                    "server": c.meta["server"], "socket": c.meta["socket"], "generation": c.meta["generation"]}
        token = self.private / "offline-token-double"
        token.write_text("OFFLINE_DOUBLE")
        def publishing(c):
            captured.append(c.state())
            publish(c)
        with patch.object(cc, "fixed_run", side_effect=run), patch.object(cc, "TOKEN_FILE", token), \
                patch.object(cc.urllib.request, "urlopen"), patch.object(cc, "process_identity", side_effect=identity), \
                patch.object(cc.ClaudeController, "_probe", probe), \
                patch.object(cc, "qualification_build", return_value=self.final["build"]), \
                patch.object(cc, "publish_production_run", side_effect=publishing):
            cc.launch_managed(args)
        self.assertTrue(captured[0]["capabilities"]["productionQualified"])
        self.assertEqual(cc.published_production_run()["directory"], str(directory))
        self.assertFalse(any(any(action in argv for action in ("load-buffer", "paste-buffer", "send-keys")) for argv in calls))
        self.assertFalse((directory / "mcp.json").exists(), "normal owned exit cleans transient token config")

    def test_different_build_refused_before_native_launch_or_auth_and_safe_command_printed(self):
        build = {**self.final["build"], "version": "3.0.0 (double)"}
        args = Namespace(production=True, attended=False, allow_inference=False, resume=None,
            model="claude-opus-5-5", effort="xhigh", permission="default", run_name="refused-launch",
            cwd=str(self.f.directory), state_dir=str(self.private / "refused-launch"), root=str(self.f.root))
        with patch.object(cc, "qualification_build", return_value=build), patch.object(cc, "fixed_run") as run:
            with self.assertRaises(cc.QualificationMismatch) as blocked: cc.launch_managed(args)
            self.assertIn("--qualify-build", str(blocked.exception))
            run.assert_not_called()
        self.assertFalse(Path(args.state_dir).exists())

    def test_distinct_reader_reissues_handles_without_copying_old_empty_epoch(self):
        c = self.new_run()
        first = c.state()["managedTarget"]
        consumer = cc.ClaudeController(c.directory, reader=cc.ClaudeReader([
            {"id": "native", "root": c.meta["root"], "native": True}]), probe=c.probe,
            journal_root=c.journal_root)
        new = consumer.state()
        self.assertTrue(new["capabilities"]["productionQualified"])
        self.assertNotEqual(first["targetRef"], new["managedTarget"]["targetRef"])
        self.assertNotEqual(first["fileEpoch"], new["managedTarget"]["fileEpoch"])
        with self.assertRaises(cc.ReaderError): consumer.reader.validate_target(first["targetRef"])

    def test_pane_adopts_two_published_runs_on_status_reads_no_restart_and_bad_pointer_refuses(self):
        import server
        import threading
        import urllib.request
        first, second = self.new_run(), self.new_run()
        observed = {c.meta["generation"]: c._test_observed for c in (first, second)}
        reader = cc.ClaudeReader([{"id": "native", "root": first.meta["root"], "native": True}])
        http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        http.claude_reader = reader
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        origin = "http://127.0.0.1:" + str(http.server_address[1])
        try:
            with patch.dict(os.environ, {}, clear=True), patch.object(server, "_claude_controller", None), \
                    patch.object(cc.ClaudeController, "_probe", lambda c: observed[c.meta["generation"]]):
                cc.publish_production_run(first)
                with urllib.request.urlopen(origin + "/api/claude/binding", timeout=5) as response:
                    first_state = json.load(response)
                adopted_first = server._claude_controller
                self.assertEqual(first_state["identity"]["generation"], first.meta["generation"])
                self.assertTrue(first_state["capabilities"]["productionQualified"])
                adopted_first.browser_arm = {"armId": "old arm must not survive publication"}
                cc.publish_production_run(second)
                with urllib.request.urlopen(origin + "/api/claude/binding", timeout=5) as response:
                    second_state = json.load(response)
                adopted_second = server._claude_controller
                self.assertEqual(second_state["identity"]["generation"], second.meta["generation"])
                self.assertTrue(second_state["capabilities"]["productionQualified"])
                self.assertIsNone(adopted_first.browser_arm)
                self.assertIsNot(adopted_first, adopted_second)
                cc.write_private(self.private / "current-production.json", {"directory": str(first.directory), "generation": "wrong"})
                with urllib.request.urlopen(origin + "/api/claude/binding", timeout=5) as response:
                    unchanged = json.load(response)
                self.assertIs(server._claude_controller, adopted_second)
                self.assertEqual(unchanged["identity"]["generation"], second.meta["generation"])
                # The endpoint also validates fresh empty targetInfo through the real reader.
                ref = second_state["managedTarget"]["targetRef"]
                with urllib.request.urlopen(origin + "/api/claude/events?targetRef=" + ref, timeout=5) as response:
                    target = json.load(response)
                self.assertIsNone(target["targetInfo"]["leafUuid"])
                self.assertEqual(target["targetInfo"]["uuid"], second.session)
        finally:
            http.shutdown(); http.server_close(); thread.join(5)

    def test_explicit_controller_run_remains_fixed_override_and_unresolved_journal_not_erased(self):
        import server
        first, second = self.new_run(), self.new_run()
        cc.publish_production_run(second)
        reader = cc.ClaudeReader([{"id": "native", "root": first.meta["root"], "native": True}])
        with patch.dict(os.environ, {"CLAUDE_CONTROLLER_RUN": str(first.directory)}, clear=True), \
                patch.object(cc.ClaudeController, "_probe", lambda _: first._test_observed):
            override = server.configured_claude_controller(reader)
            with patch.object(server, "_claude_controller", override):
                self.assertIs(server.production_claude_controller(reader), override)
                self.assertTrue(override.state()["capabilities"]["productionQualified"])
        # Journal refusal is global even after a new production run is published.
        cc.write_private(self.q.c.journal_root / "active.json", {"operationId": "missing-uncertain-receipt"})
        with self.assertRaises((cc.ReaderError, OSError, cc.ControllerError)):
            second.state()
        self.assertEqual(cc.read_private(self.q.c.journal_root / "active.json")["operationId"], "missing-uncertain-receipt")

    def test_max_launch_needs_no_separate_proof(self):
        # --effort is "Effort level for the current session"; max is never written as a default.
        args = Namespace(production=True, attended=False, allow_inference=False, resume=None,
            model="claude-opus-5-5", effort="max", permission="default", run_name="max-allowed",
            cwd=str(self.f.directory), state_dir=str(self.private / "max-allowed"), root=str(self.f.root))
        class Reached(Exception):
            pass
        with patch.object(cc, "qualification_build", return_value=self.final["build"]), \
                patch.object(cc, "fixed_run", side_effect=Reached) as run:
            with self.assertRaises(Reached): cc.launch_managed(args)  # past the receipt, at native auth
            self.assertEqual(run.call_args.args[0][1:], ["auth", "status"])

    def test_real_n3_coordinator_seals_build_before_default_owned_exit(self):
        q = fixture.QualificationTests()
        q.native_version = "2.1.296"
        q.setUp()
        try:
            result = q.run_n3_double()
            self.assertEqual(q.c.binding, "invalid", "default smoke does not retain its native process")
            self.assertIn("build receipt durable", result["qualificationAfterExit"])
            link = cc.read_private(q.c.directory / "build-receipt.json")
            receipt, proof = cc.ClaudeController._verified_build_receipt(Path(link["path"]))
            self.assertEqual(receipt["key"]["claudeMajor"], 2)
            self.assertEqual(proof["controls"]["effort"], ["low", "medium", "high", "xhigh", "max"])
            raw = cc.read_private(q.c.directory / "build-evidence.json", cc.LAUNCH_METADATA_LIMIT)
            self.assertEqual(raw["controls"]["effort"], ["high"], "durable evidence keeps only the actually exercised value")
        finally:
            q.tearDown()

    def test_reboot_pid_start_reuse_cannot_revoke_sealed_historical_exit_evidence(self):
        prior = self.final["exitWitness"]["binding"]["native"]
        real_identity = cc.process_identity
        with patch.object(cc, "process_identity", side_effect=lambda pid:
                          tuple(prior) if int(pid) == prior[0] else real_identity(pid)):
            c = self.new_run()
            self.assertTrue(c.state()["capabilities"]["productionQualified"])

    def test_rewriting_correlated_launch_telemetry_cannot_keep_input_qualified(self):
        c = self.new_run()
        self.assertTrue(c.state()["capabilities"]["productionQualified"])
        path = c.directory / "telemetry.jsonl"
        original = path.read_bytes()
        # Same file/incarnation/length: change an old helper witness behind its read offset.
        changed = original.replace(b'"kind": "SessionStart"', b'"kind": "SessionStArt"')
        self.assertEqual(len(changed), len(original))
        path.write_bytes(changed)
        self.assertFalse(c.state()["capabilities"]["nativeInput"])

    def test_pending_empty_root_send_and_control_survive_reader_restart_without_copying_old_epoch(self):
        for index, kind in enumerate(("send", "effort")):
            with self.subTest(kind=kind):
                c = self.new_run(session=uid(1300 + index))
                original = c.state()["managedTarget"]
                f = self.f
                saved = f.controller, f.reader, f.target, f.meta, f.path
                f.controller, f.reader, f.target, f.meta, f.path = c, c.reader, original["targetRef"], c.meta, c._test_path
                before = len(f.commands)
                try:
                    operation = "restart-empty-" + kind
                    request = f.arm("empty-root restart text", kind=kind, operation_id=operation, value="high")
                    action = "send" if kind == "send" else "control"
                    c.browser_request(action, request)
                    reader = cc.ClaudeReader([{"id": "native", "root": c.meta["root"], "native": True}])
                    new = cc.ClaudeController(c.directory, reader=reader, run=f.run_native, probe=c.probe, journal_root=c.journal_root)
                    new._test_path, new._test_observed = c._test_path, c._test_observed
                    state = new.state()
                    epoch = state["managedTarget"]["fileEpoch"]
                    self.assertNotEqual(epoch, original["fileEpoch"])
                    self.assertIsNotNone(state["unresolved"])
                    self.assertTrue(state["capabilities"]["productionQualified"])
                    if kind == "send":
                        row = fixture.record(1401, content=request["text"], sessionId=c.session, cwd=c.meta["cwd"])
                        c._test_path.write_text(json.dumps(row) + "\n")
                        self.hook(new, "UserPromptSubmit", promptHash=hashlib.sha256(request["text"].encode()).hexdigest())
                        receipt = new.browser_request("delivery", {"deliveryId": operation})
                        self.assertEqual(receipt["state"], "confirmed")
                    else:
                        self.hook(new, "statusLine", model="claude-opus-5-5", effort="high")
                        receipt = new.browser_request("control", request)  # same-ID lookup only, never new input
                        self.assertEqual(receipt["status"], "applied")
                    self.assertIsNone(new.state()["unresolved"])
                    self.assertTrue(new.state()["capabilities"]["productionQualified"])
                    self.assertEqual(new.state()["managedTarget"]["fileEpoch"], epoch)
                    self.assertEqual(receipt["evidence"]["fileEpoch"] if kind == "send" else receipt["identity"]["fileEpoch"], original["fileEpoch"])
                    self.assertEqual(sum("paste-buffer" in argv for argv, _ in f.commands[before:]), 1)
                    with self.assertRaises(cc.ReaderError): reader.validate_target(original["targetRef"])
                finally:
                    f.controller, f.reader, f.target, f.meta, f.path = saved


if __name__ == "__main__":
    unittest.main()
