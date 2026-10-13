"""CF-05: Send acceptance provenance must begin strictly after the durable
helper-clock operation-start boundary, exactly as the direct native controls do.

Focused offline regression for the late-terminal-prompt ordering hole: the same
prose typed in the released terminal (its stored record and its UserPromptSubmit
hook delayed past a later pane Send) must never confirm that Send, including
after a controller restart, while a genuinely post-operation hook still resolves
the original NEW exact record without any resend.

The real reader/journal/operation engine run here; only native process/input/
qualification are the shared harness doubles from test_claude_controller.
"""
import hashlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_controller as cc
import test_claude_controller as harness  # reuse its real reader/engine harness WITHOUT collecting it here
from test_claude_reader import uid


class SendOrderingTests(unittest.TestCase):
    def setUp(self):
        self.h = harness.BrowserOperationTests()
        self.h.setUp()

    def tearDown(self):
        self.h.tearDown()

    def start_send(self, operation_id):
        text = "literal 🌈\n\n`$; quotes 'tail'"
        terminal_entry = cc.time.monotonic_ns()  # released-terminal helper starts BEFORE this Send
        request = self.h.arm(text, operation_id=operation_id)
        self.assertEqual(self.h.controller.browser_request("send", request)["state"], "pending")
        journal = self.h.controller._read_operation(self.h.controller._operation_path(operation_id))
        self.assertGreater(journal["entryBoundary"], terminal_entry,
                           "the journal must durably bound this Send, not only the last observed helper")
        return text, terminal_entry, request, journal

    def hook(self, digest, entry):
        return self.h.event("UserPromptSubmit", entryAt=entry, promptHash=digest)

    def test_pre_operation_identical_terminal_prompt_cannot_confirm_current_send(self):
        h = self.h
        text, terminal_entry, request, journal = self.start_send("delayed-terminal")
        digest = hashlib.sha256(text.encode()).hexdigest()
        # The terminal's identical record lands after the Send boundary...
        h.append_user(text)
        # ...and its late hook invocation really began BEFORE that boundary.
        self.assertTrue(h.controller.observe(self.hook(digest, terminal_entry)))
        self.assertIsNone(h.controller.turn.get("browserOperation"),
                          "a pre-operation helper is never bound to this Send")
        receipt = h.status("delayed-terminal")
        self.assertEqual(receipt["state"], "pending", "a pre-operation helper cannot confirm the current Send")
        self.assertIsNone(receipt["evidence"])
        self.assertEqual(h.controller._active_operation()["operationId"], "delayed-terminal")
        # A truly post-operation invocation still confirms the same NEW exact record.
        new_entry = cc.time.monotonic_ns()
        self.assertGreater(new_entry, journal["entryBoundary"])
        self.assertTrue(h.controller.observe(self.hook(digest, new_entry)))
        confirmed = h.status("delayed-terminal")
        self.assertEqual(confirmed["state"], "confirmed")
        self.assertEqual(confirmed["evidence"]["uuid"], uid(3))
        self.assertEqual(confirmed["evidence"]["textHash"], digest)
        self.assertEqual(confirmed["evidence"]["fileEpoch"], journal["boundary"]["fileEpoch"])
        self.assertIsNone(h.controller._active_operation())
        self.assertEqual(sum("paste-buffer" in argv for argv, _ in h.commands), 1)
        self.assertEqual(sum("send-keys" in argv for argv, _ in h.commands), 1)

    def test_pre_operation_hook_reobserved_after_restart_never_confirms_current_send(self):
        h = self.h
        text, terminal_entry, request, journal = self.start_send("restart-delayed")
        digest = hashlib.sha256(text.encode()).hexdigest()
        # Server/controller restart before the terminal record/hook land. The
        # durable journal boundary must keep guarding the reloaded generation.
        h.controller = c = h.new_controller()
        self.assertEqual(c._read_operation(c._operation_path("restart-delayed"))["entryBoundary"],
                         journal["entryBoundary"])
        self.assertEqual(h.status("restart-delayed")["state"], "uncertain",
                         "restart recovers possible input; never a resend")
        h.append_user(text)
        self.assertTrue(c.observe(self.hook(digest, terminal_entry)))
        receipt = h.status("restart-delayed")
        self.assertNotEqual(receipt["state"], "confirmed",
                            "restart must not revive a pre-operation helper as acceptance")
        self.assertIsNone(receipt["evidence"])
        self.assertEqual(c._active_operation()["operationId"], "restart-delayed")
        self.assertEqual(sum("paste-buffer" in argv for argv, _ in h.commands), 1)
        self.assertEqual(sum("send-keys" in argv for argv, _ in h.commands), 1)
        # Genuinely post-operation evidence still resolves the ORIGINAL, never a resend.
        new_entry = cc.time.monotonic_ns()
        self.assertTrue(c.observe(self.hook(digest, new_entry)))
        resolved = h.status("restart-delayed")
        self.assertEqual(resolved["state"], "confirmed")
        self.assertEqual(c._read_operation(c._operation_path("restart-delayed"))["entryBoundary"],
                         journal["entryBoundary"])
        self.assertIsNone(c._active_operation())
        self.assertEqual(sum("paste-buffer" in argv for argv, _ in h.commands), 1)

    def test_send_confirmation_refuses_invalid_or_equal_entry_boundaries(self):
        for defect in ("cutoff-equality", "unknown", "boolean", "zero"):
            with self.subTest(defect=defect):
                self.h.tearDown()
                self.h.setUp()
                h = self.h
                text, terminal_entry, request, journal = self.start_send("defect-" + defect)
                digest = hashlib.sha256(text.encode()).hexdigest()
                h.append_user(text)
                if defect == "cutoff-equality":
                    entry = journal["entryBoundary"]  # equality is not strictly-after evidence
                else:
                    journal["entryBoundary"] = {"unknown": None, "boolean": True, "zero": 0}[defect]
                    h.controller._save_operation(journal)
                    entry = cc.time.monotonic_ns()
                self.assertTrue(h.controller.observe(self.hook(digest, entry)))
                receipt = h.status("defect-" + defect)
                self.assertNotEqual(receipt["state"], "confirmed")
                self.assertIsNone(receipt["evidence"])
                self.assertEqual(h.controller._active_operation()["operationId"], "defect-" + defect)
                self.assertEqual(sum("paste-buffer" in argv for argv, _ in h.commands), 1)


if __name__ == "__main__":
    unittest.main()
