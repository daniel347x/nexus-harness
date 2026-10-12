import json
from argparse import Namespace
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_controller as cc
from test_claude_reader import SESSION


class ControllerTests(unittest.TestCase):
    def setUp(self):
        cc.PRIVATE_ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.temp = tempfile.TemporaryDirectory(dir=cc.PRIVATE_ROOT)
        self.directory = Path(self.temp.name)
        self.meta = {"generation": "generation-1", "session": SESSION,
                     "root": str(self.directory / "projects"), "cwd": str(self.directory),
                     "model": "claude-opus-5-5", "effort": "xhigh", "pane": "%9",
                     "socket": str(self.directory / "socket"), "native": [123, "start"], "server": [124, "start"]}
        cc.write_private(self.directory / "launch.json", self.meta)
        self.observed = {"pane": "%9", "socket": self.meta["socket"], "generation": "generation-1",
                         "native": [123, "start"], "server": [124, "start"], "dead": False,
                         "writableClients": False, "bracketed": True}
        self.commands = []
        self.callback = None

        def run(argv, data=None):
            self.commands.append((argv, data))
            if self.callback:
                self.callback(argv)
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        self.run = run
        self.controller = cc.ClaudeController(self.directory, run=run, probe=lambda: self.observed)
        self.controller.observe(self.event(1, "SessionStart"))
        self.controller.observe(self.event(2, "Stop"))

    def tearDown(self):
        self.temp.cleanup()

    def event(self, sequence, kind="Stop", **extra):
        return {"sequence": sequence, "kind": kind, "generation": self.meta["generation"],
                "session": SESSION, "transcript": str(Path(self.meta["root"]) / (SESSION + ".jsonl")), **extra}

    def armed(self, text="literal 🌈\n\n`$; quotes 'tail'", **assertion):
        self.controller.own(attended=True)
        self.controller.arm(text, attended=True, normal_empty_prompt=assertion.get("normal_empty_prompt", True))
        return text

    def test_fixed_argv_literal_multiline_buffer_and_no_ack_acceptance(self):
        text = self.armed()
        result = self.controller.transport(text)
        self.assertEqual(result["delivery"], "pending")
        self.assertFalse(result["confirmed"])
        load = [r for r in self.commands if "load-buffer" in r[0]][0]
        self.assertEqual(load[1], text.encode())
        for argv, _ in self.commands:
            self.assertIsInstance(argv, list)
            self.assertNotIn(text, argv)
            self.assertEqual(argv[:3], ["tmux", "-S", self.meta["socket"]])
        paste = [r[0] for r in self.commands if "paste-buffer" in r[0]][0]
        for flag in ("-d", "-p", "-r"):
            self.assertIn(flag, paste)
        self.assertEqual(paste[-1], "%9")
        self.assertEqual([r[0] for r in self.commands if "send-keys" in r[0]][0][-1], "Enter")

    def test_control_prefix_and_controls_refused(self):
        for text in (" /model x", "\n!echo x", "x\x00", "x\x1b", "x\r", "x\x7f"):
            with self.assertRaises(cc.ControllerError):
                cc.prose_bytes(text)
        self.assertEqual(cc.prose_bytes("\tordinary\n$;`"), b"\tordinary\n$;`")

    def test_empty_prompt_assertion_not_inferred_from_attended(self):
        self.controller.own(attended=True)
        with self.assertRaises(cc.ControllerError):
            self.controller.arm("hello", attended=True, normal_empty_prompt=False)
        self.assertEqual(self.commands, [])

    def test_stop_is_only_candidate_never_arm(self):
        self.assertEqual(self.controller.activity, "idle-candidate")
        self.assertIsNone(self.controller.arm_state)
        with self.assertRaises(cc.ControllerError):
            self.controller.transport("hello")

    def test_known_blocked_activity(self):
        for activity in ("starting", "busy", "permission", "dialog", "error", "unknown", "dead"):
            self.controller.activity = activity
            self.controller.ownership = "owned"
            with self.assertRaises(cc.ControllerError):
                self.controller.arm("hello", attended=True, normal_empty_prompt=True)
        self.assertEqual(self.commands, [])

    def test_missing_bracketed_mode_and_writable_client(self):
        for key in ("bracketed", "writableClients"):
            self.observed[key] = False if key == "bracketed" else True
            self.controller.ownership = "owned"
            with self.assertRaises(cc.ControllerError):
                self.controller.arm("hello", attended=True, normal_empty_prompt=True)
            self.observed[key] = True if key == "bracketed" else False

    def test_process_server_pane_generation_mismatch(self):
        for key, value in (("native", [123, "reused"]), ("server", [124, "reused"]), ("pane", "%8"),
                           ("generation", "old"), ("socket", "/other"), ("dead", True)):
            with self.subTest(key=key):
                saved = self.observed[key]
                self.observed[key] = value
                self.assertFalse(self.controller._same_process(self.observed))
                self.observed[key] = saved

    def test_old_out_of_order_hooks_no_restore(self):
        self.controller.observe(self.event(3, "PermissionRequest"))
        self.assertFalse(self.controller.observe(self.event(2, "Stop")))
        self.assertFalse(self.controller.observe(self.event(4, "Stop", generation="old")))
        self.assertEqual(self.controller.activity, "permission")

    def test_changed_path_uuid_invalidates_and_no_auto_rebind(self):
        self.armed()
        self.controller.observe(self.event(3, "statusLine", session="different"))
        self.assertEqual(self.controller.binding, "invalid")
        self.assertIsNone(self.controller.arm_state)
        self.controller.observe(self.event(4, "SessionStart"))
        self.assertEqual(self.controller.binding, "invalid")

    def test_release_disarms(self):
        text = self.armed()
        self.controller.release()
        with self.assertRaises(cc.ControllerError):
            self.controller.transport(text)
        self.assertEqual(self.commands, [])

    def test_activity_between_arm_and_load_blocks(self):
        text = self.armed()
        self.controller.observe(self.event(3, "PermissionRequest"))
        with self.assertRaises(cc.ControllerError):
            self.controller.transport(text)
        self.assertFalse(any("paste-buffer" in r[0] for r in self.commands))

    def test_activity_between_load_and_paste_blocks(self):
        text = self.armed()
        self.callback = lambda argv: self.controller.observe(self.event(3, "PermissionRequest")) if "load-buffer" in argv else None
        with self.assertRaises(cc.ControllerError):
            self.controller.transport(text)
        self.assertEqual(self.controller.delivery, "not-sent")
        self.assertFalse(any("paste-buffer" in r[0] for r in self.commands))

    def test_activity_between_paste_and_enter_uncertain_no_repeat(self):
        text = self.armed()
        self.callback = lambda argv: self.controller.observe(self.event(3, "PermissionRequest")) if "paste-buffer" in argv else None
        with self.assertRaises(cc.ControllerError):
            self.controller.transport(text)
        self.assertEqual(self.controller.delivery, "uncertain")
        self.assertFalse(any("send-keys" in r[0] for r in self.commands))
        with self.assertRaises(cc.ControllerError):
            self.controller.transport(text)
        self.assertEqual(sum("paste-buffer" in r[0] for r in self.commands), 1)
        recovered = cc.ClaudeController(self.directory, run=self.run, probe=lambda: self.observed)
        self.assertEqual(recovered.delivery, "uncertain")

    def test_edited_operation_consumes_arm(self):
        self.armed()
        with self.assertRaises(cc.ControllerError):
            self.controller.transport("different")
        self.assertIsNone(self.controller.arm_state)

    def test_os_writer_lock(self):
        lock = cc.WriterLock(self.directory, SESSION)
        try:
            with self.assertRaises(cc.ControllerError):
                cc.WriterLock(self.directory, SESSION)
        finally:
            lock.close()
        second = cc.WriterLock(self.directory, SESSION)
        second.close()

    def test_bounded_hash_only_telemetry_private_files(self):
        prompt = "PRIVATE full prompt"
        cc.emit_telemetry(self.directory, "UserPromptSubmit", json.dumps({"session_id": SESSION,
            "transcript_path": str(Path(self.meta["root"]) / (SESSION + ".jsonl")), "prompt": prompt}).encode())
        raw = (self.directory / "telemetry.jsonl").read_bytes()
        self.assertNotIn(prompt.encode(), raw)
        self.assertIn(b"promptHash", raw)
        self.assertLessEqual(len(raw), cc.HOOK_EVENT)
        self.assertEqual((self.directory / "telemetry.jsonl").stat().st_mode & 0o077, 0)
        cc.emit_telemetry(self.directory, "Stop", b"x" * (cc.HOOK_INPUT + 1))
        self.assertIn(b'"status": "unknown"', (self.directory / "telemetry.jsonl").read_bytes())

    def test_native_exec_is_execve_no_shell_fallback(self):
        meta = {**self.meta, "argv": [str(cc.CLAUDE), "--session-id", SESSION]}
        cc.write_private(self.directory / "launch.json", meta)
        original = Path.cwd()
        try:
            with patch.object(cc.os, "execve", side_effect=OSError("native exited")) as execute:
                with self.assertRaises(OSError):
                    cc.native_exec(self.directory)
                self.assertEqual(execute.call_args.args[0], str(cc.CLAUDE))
                self.assertEqual(execute.call_args.args[1], meta["argv"])
        finally:
            os.chdir(original)

    def test_preflight_missing_grant_refused_before_native(self):
        with patch.object(cc, "fixed_run") as native:
            self.assertEqual(cc.main(["launch", "--model", "claude-opus-5-5", "--effort", "xhigh",
                                      "--cwd", str(self.directory), "--run-name", "test", "--state-dir", str(self.directory)]), 2)
            native.assert_not_called()

    def test_launch_fake_native_private_argv_prompt_and_no_remote(self):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            if "auth" in argv:
                out = b'{"loggedIn":true,"authMethod":"oauth"}'
            elif "--help" in argv:
                out = b'--append-system-prompt <prompt>'
            elif "new-session" in argv:
                out = b'%9\t123\t124\n'
            else:
                out = b''
            return subprocess.CompletedProcess(argv, 0, out, b'')
        launch_dir = self.directory / "launch"
        args = Namespace(attended=True, allow_inference=True, effort="xhigh", permission="default",
                         model="claude-opus-5-5", run_name="U1-test", resume=None,
                         state_dir=str(launch_dir), cwd=str(self.directory), root=str(self.directory / "projects"))
        token = unittest.mock.Mock()
        token.read_text.return_value = "FAKE_TEST_TOKEN"
        with patch.object(cc, "fixed_run", run), patch.object(cc, "TOKEN_FILE", token), \
                patch.object(cc.urllib.request, "urlopen"), \
                patch.object(cc, "process_identity", side_effect=[(123, "native"), (124, "server"), None]):
            cc.launch_managed(args)
        meta = cc.read_private(launch_dir / "launch.json", cc.LAUNCH_METADATA_LIMIT)
        self.assertIn("WSL/Linux", meta["argv"][meta["argv"].index("--append-system-prompt") + 1])
        self.assertFalse(meta["remoteControl"])
        self.assertNotIn("--remote-control", meta["argv"])
        self.assertFalse((launch_dir / "mcp.json").exists())
        self.assertNotIn("FAKE_TEST_TOKEN", json.dumps(meta))
        self.assertLessEqual(len(json.dumps(meta).encode()), cc.LAUNCH_METADATA_LIMIT)
        launch = next(argv for argv in calls if "new-session" in argv)
        self.assertEqual(launch[-3:-1], ["native-exec", "--state-dir"])
        self.assertNotIn("sh", launch)
        self.assertNotIn("-c", launch[-5:])
        self.assertEqual((launch_dir / "launch.json").stat().st_mode & 0o077, 0)


if __name__ == "__main__":
    unittest.main()
