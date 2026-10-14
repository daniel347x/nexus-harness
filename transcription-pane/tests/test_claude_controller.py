import json
import hashlib
from argparse import Namespace
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_controller as cc
import cockpit_terminal as ct
from test_claude_reader import SESSION, record, uid


def browser_body(action="arm", kind="send"):
    text = "literal 🌈\n\n'$;` tail"
    data = {"schemaVersion": 1, "bindingRef": "B"*32, "targetRef": "T"*32,
            "targetRevision": 1, "activityRevision": 2, "controlRevision": 3}
    digest = hashlib.sha256(text.encode()).hexdigest()
    if action == "delivery":
        return {"deliveryId": "operation-1"}
    if action == "release":
        return {k:v for k,v in {**data, "operationHash":None}.items() if k not in ("targetRef", "targetRevision")}
    if action == "send":
        return {**data, "deliveryId":"operation-1", "armId":"arm-1", "operationHash":digest, "text":text}
    if kind != "send":
        data.update(value="claude-opus-5-5" if kind == "model" else "xhigh", persistenceConsent=True)
        digest = cc.control_operation_hash(kind, data["value"], True)
    if action == "control":
        return {**data, "requestId":"operation-1", "armId":"arm-1", "operationHash":digest, "kind":kind}
    return {**data, "operation":{"kind":kind, "operationId":"operation-1", "operationHash":digest}, "attendedEmptyPrompt":True}


class BrowserSchemaTests(unittest.TestCase):
    def test_all_exact_operation_envelopes_validate_without_qualifying_or_input(self):
        detached = object.__new__(cc.ClaudeController)
        detached.transport = Mock(side_effect=AssertionError("no native input"))
        for action, kind in (("arm","send"),("arm","model"),("arm","effort"),("send","send"),
                             ("control","model"),("control","effort"),("release","send"),("delivery","send")):
            body = browser_body(action,kind)
            self.assertEqual(cc.validate_browser_request(action,body),body)
            with self.assertRaises(cc.OperationError) as caught:
                detached.browser_request(action,body)
            self.assertEqual((caught.exception.code,caught.exception.status),(409,"unqualified"))
        detached.transport.assert_not_called()

    def test_arm_control_A_top_level_only_and_send_forbids_control_fields(self):
        for kind in ("model", "effort"):
            body = browser_body("arm",kind)
            dual = json.loads(json.dumps(body))
            dual["operation"]["value"] = body["value"]
            with self.assertRaises(cc.OperationError): cc.validate_browser_request("arm",dual)
            nested = json.loads(json.dumps(body))
            for key in ("value", "persistenceConsent"):
                nested["operation"][key] = nested.pop(key)
            with self.assertRaises(cc.OperationError):
                cc.validate_browser_request("arm",nested)
            for field in ("value", "persistenceConsent"):
                missing = {k:v for k,v in body.items() if k != field}
                with self.assertRaises(cc.OperationError): cc.validate_browser_request("arm",missing)
        for field, value in (("value","xhigh"),("persistenceConsent",True)):
            with self.assertRaises(cc.OperationError):
                cc.validate_browser_request("arm",{**browser_body(),field:value})

    def test_required_unknown_and_wrong_types_are_closed_at_both_levels(self):
        for action,kind in (("arm","send"),("arm","model"),("send","send"),("control","effort"),("release","send"),("delivery","send")):
            body = browser_body(action,kind)
            for key in body:
                with self.assertRaises(cc.OperationError): cc.validate_browser_request(action,{k:v for k,v in body.items() if k != key})
            with self.assertRaises(cc.OperationError): cc.validate_browser_request(action,{**body,"extra":"no"})
        for key,value in (("schemaVersion",True),("targetRevision",True),("activityRevision",-1),
                          ("controlRevision",2**53),("targetRef","/path"),("bindingRef",None),
                          ("attendedEmptyPrompt",False),("operation",[])):
            with self.assertRaises(cc.OperationError): cc.validate_browser_request("arm",{**browser_body(),key:value})
        with self.assertRaises(cc.OperationError):
            cc.validate_browser_request("arm",{**browser_body(),"operation":{**browser_body()["operation"],"extra":1}})

    def test_unknown_top_level_field_never_validates_any_operation(self):
        for action,kind in (("arm","send"),("arm","model"),("send","send"),("control","effort"),("release","send"),("delivery","send")):
            with self.assertRaises(cc.OperationError):
                cc.validate_browser_request(action,{**browser_body(action,kind),"unknown":1})

    def test_exact_control_hash_consent_and_candidate_allowlist_not_requested_effective(self):
        expected = hashlib.sha256(b'{"kind":"effort","persistenceConsent":true,"value":"xhigh"}').hexdigest()
        self.assertEqual(cc.control_operation_hash("effort","xhigh",True),expected)
        body=browser_body("control","effort")
        for key,value in (("value","/effort xhigh\nEnter"),("value",1),("persistenceConsent","true")):
            with self.assertRaises(cc.OperationError): cc.validate_browser_request("control",{**body,key:value})
        with self.assertRaises(cc.OperationError) as caught:
            cc.validate_browser_request("control",{**body,"persistenceConsent":False})
        self.assertEqual(caught.exception.status,"payload-mismatch")
        body.update(persistenceConsent=False,operationHash=cc.control_operation_hash("effort","xhigh",False))
        self.assertEqual(cc.validate_browser_request("control",body)["persistenceConsent"],False)
        # Correct hash with false consent is NOT authorization; current gate always refuses.
        with self.assertRaises(cc.OperationError): object.__new__(cc.ClaudeController).browser_request("control",body)

    def test_send_exact_UTF8_hash_no_normalization_and_reserved_encoding_control_refusal(self):
        body=browser_body("send")
        self.assertEqual(cc.validate_browser_request("send",body)["text"],body["text"])
        for text in (" /model x", "\n!echo x", "x\r", "x\x1b", "x\x85", "x\ud800"):
            with self.assertRaises(cc.OperationError): cc.validate_browser_request("send",{**body,"text":text})
        with self.assertRaises(cc.OperationError) as caught:
            cc.validate_browser_request("send",{**body,"text":body["text"]+" "})
        self.assertEqual(caught.exception.status,"payload-mismatch")
        text="😀\n"*40000+"TAIL";body.update(text=text,operationHash=hashlib.sha256(text.encode()).hexdigest())
        self.assertEqual(cc.validate_browser_request("send",body)["text"],text)


class BrowserOperationTests(unittest.TestCase):
    """Real reader/journal/engine, only native process/input/qualification are doubles."""
    def setUp(self):
        cc.PRIVATE_ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.temp = tempfile.TemporaryDirectory(dir=cc.PRIVATE_ROOT)
        self.directory = Path(self.temp.name)
        self.root = self.directory / "projects"
        self.root.mkdir()
        self.path = self.root / (SESSION + ".jsonl")
        self.rows = [record(1, content="old prompt", cwd=str(self.directory)),
                     record(2, 1, "assistant", [{"type":"text", "text":"old answer"}], cwd=str(self.directory))]
        self.rows[-1]["message"]["stop_reason"] = "end_turn"
        self.write_rows()
        self.reader = cc.ClaudeReader([{"id":"native", "root":str(self.root), "native":True}])
        self.target = self.current_target()
        self.meta = {"generation":"generation-1", "session":SESSION, "root":str(self.root),
                     "cwd":str(self.directory), "model":"claude-opus-5-5", "effort":"xhigh",
                     "pane":"%9", "socket":str(self.directory/"socket"), "native":[123,"start"], "server":[124,"start"]}
        cc.write_private(self.directory / "launch.json", self.meta)
        (self.directory / "telemetry.jsonl").touch(mode=0o600)
        self.observed = {"pane":"%9", "socket":self.meta["socket"], "generation":"generation-1", "native":[123,"start"],
                         "server":[124,"start"], "dead":False, "writableClients":False, "bracketed":True,
                         "paneMode":False, "cwd":self.meta["cwd"], "executable":str(cc.CLAUDE.resolve()), "execNative":self.meta["native"], "execExecutable":str(cc.CLAUDE.resolve())}
        self.commands, self.callback = [], None
        self.controller = self.new_controller()
        self.controller.observe(self.event("SessionStart"))
        self.controller.turn = {"hash":hashlib.sha256(b"old prompt").hexdigest(), "sequence":1, "entryAt":100, "minimumPosition":0}
        self.controller.observe(self.event("Stop", lastAssistantHash=hashlib.sha256(b"old answer").hexdigest()))

    def tearDown(self):
        self.temp.cleanup()

    def run_native(self, argv, data=None):
        self.commands.append((argv, data))
        if self.callback:
            self.callback(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    def new_controller(self):
        value = cc.ClaudeController(self.directory, run=self.run_native, probe=lambda:self.observed,
                                   reader=self.reader, journal_root=self.directory/"journal")
        value._browser_qualified = lambda:True  # test instance ONLY; no wire/config production override
        value._control_supported = lambda kind, value: "user model default may persist" if kind == "model" else "per-model effort default may persist"
        return value

    def write_rows(self):
        self.path.write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in self.rows))

    def current_target(self):
        for _ in range(20):
            session = self.reader.sessions()["sessions"][0]
            if session["status"] == "complete":break
        scope = next(r["scopeRef"] for r in session["scopes"] if r["label"] == "main")
        return self.reader.events(sessionRef=session["sessionRef"], scopeRef=scope)["targetRef"]

    def event(self, kind, **extra):
        return {"sequence":self.controller.seq+1, "entryAt":max(cc.time.monotonic_ns(), self.controller.entry_at+1),
                "kind":kind, "generation":self.meta["generation"], "session":SESSION,
                "cwd":self.meta["cwd"], "transcript":str(self.path), **extra}

    def arm(self, text="literal 🌈\n\n`$; quotes 'tail'", kind="send", consent=True, operation_id="delivery-1", value=None):
        c = self.controller
        digest = hashlib.sha256(text.encode()).hexdigest() if kind == "send" else cc.control_operation_hash(kind, value or "high", consent)
        body = {"schemaVersion":1, "bindingRef":self.meta["generation"], "targetRef":self.target,
                "targetRevision":1, "activityRevision":c.revision, "controlRevision":c.control_revision,
                "operation":{"kind":kind, "operationId":operation_id, "operationHash":digest}, "attendedEmptyPrompt":True}
        if kind != "send": body.update(value=value or "high", persistenceConsent=consent)
        ack = c.browser_request("arm", body)
        request = {k:body[k] for k in ("schemaVersion", "bindingRef", "targetRef", "targetRevision", "controlRevision")}
        request.update(activityRevision=ack["activityRevision"], armId=ack["armId"], operationHash=digest)
        if kind == "send": request.update(deliveryId=operation_id, text=text)
        else: request.update(requestId=operation_id, kind=kind, value=value or "high", persistenceConsent=consent)
        return request

    def status(self, operation_id="delivery-1"):
        return self.controller.browser_request("delivery", {"deliveryId":operation_id})

    def append_user(self, text, n=3, parent=2, **extra):
        self.rows.append(record(n, parent, content=text, cwd=self.meta["cwd"], **extra))
        with self.path.open("a") as f: f.write(json.dumps(self.rows[-1], ensure_ascii=False)+"\n")

    def submit_hook(self, text):
        self.controller.observe(self.event("UserPromptSubmit", promptHash=hashlib.sha256(text.encode()).hexdigest()))

    def test_actual_engine_literal_large_text_journal_before_paste_and_idempotent_lookup(self):
        for size in (25000, 200000):
            with self.subTest(size=size):
                text = "😀\n\n$`; ' " + "x"*size + "TAIL"
                request = self.arm(text, operation_id="d"+str(size))
                def inside(argv):
                    if "paste-buffer" in argv:
                        journal = cc.read_private(self.controller._operation_path(request["deliveryId"]), cc.OPERATION_LIMIT)
                        self.assertEqual((journal["text"],journal["stage"]),(text,"possible-input"))
                        self.assertEqual(journal["boundary"]["chain"][-1][0],uid(2))
                self.callback=inside
                ack = self.controller.browser_request("send",request)
                self.assertEqual(ack["state"],"pending")
                self.assertEqual([data for argv,data in self.commands if "load-buffer" in argv][-1],text.encode())
                self.assertEqual(self.controller.browser_request("send",request)["state"],"pending")
                self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.commands),1)
                self.callback=None
                # Exact new record PLUS newer hook, never paste/HTTP ACK.
                self.append_user(text);self.submit_hook(text)
                self.assertEqual(self.status(request["deliveryId"])["state"],"confirmed")
                self.assertEqual(self.status(request["deliveryId"])["evidence"]["uuid"],uid(3))
                # Next subcase is a separate isolated fixture, not automatic resend.
                if size == 25000:
                    self.tearDown();self.setUp()

    def test_old_identical_record_hook_alone_queue_and_tool_results_never_confirm(self):
        request=self.arm("old prompt")
        self.controller.browser_request("send",request)
        self.assertEqual(self.status()["state"],"pending")
        self.submit_hook("old prompt")
        self.assertEqual(self.status()["state"],"pending")
        self.append_user("old prompt",promptSource="queued")
        self.assertEqual(self.status()["state"],"pending")
        self.append_user([{"type":"tool_result","tool_use_id":"tool-1","content":"old prompt"}],4,3)
        self.assertEqual(self.status()["state"],"pending")

    def test_new_record_without_hook_then_late_provenance_confirms_only_original(self):
        request=self.arm();self.controller.browser_request("send",request)
        self.append_user(request["text"])
        self.assertEqual(self.status()["state"],"pending")
        self.submit_hook(request["text"])
        self.assertEqual(self.status()["state"],"confirmed")
        changed={**request,"targetRevision":2}
        with self.assertRaises(cc.OperationError):self.controller.browser_request("send",changed)
        self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.commands),1)

    def test_global_unresolved_blocks_new_id_control_and_new_generation_after_restart(self):
        request=self.arm();self.controller.browser_request("send",request)
        self.controller=self.new_controller()
        self.assertEqual(self.status()["state"],"uncertain")
        with self.assertRaises(cc.OperationError):self.arm(operation_id="new-id")
        with self.assertRaises(cc.OperationError):self.arm(kind="effort",operation_id="control-1")
        self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.commands),1)
        # A fresh run must still see the SAME cockpit-global active marker.
        newdir=self.directory/"other-run";newdir.mkdir(mode=0o700)
        cc.write_private(newdir/"launch.json",{**self.meta,"generation":"generation-2"})
        (newdir/"telemetry.jsonl").touch(mode=0o600)
        other=cc.ClaudeController(newdir,run=self.run_native,probe=lambda:self.observed,reader=self.reader,journal_root=self.directory/"journal")
        self.assertEqual(other.browser_request("delivery",{"deliveryId":"delivery-1"})["state"],"uncertain")
        self.assertIsNotNone(other.state()["unresolved"])

    def test_deadline_keeps_global_lock_and_late_original_evidence_can_resolve(self):
        request=self.arm();self.controller.browser_request("send",request)
        with patch.object(cc.time,"time",return_value=10**12):self.assertEqual(self.status()["state"],"uncertain")
        with self.assertRaises(cc.OperationError):self.arm(operation_id="new-id")
        self.append_user(request["text"]);self.submit_hook(request["text"])
        self.assertEqual(self.status()["state"],"confirmed")

    def test_wrong_text_multiple_candidates_file_epoch_and_branch_are_uncertain(self):
        for defect in ("text","multiple","epoch","branch"):
            with self.subTest(defect=defect):
                if defect!="text":self.tearDown();self.setUp()
                request=self.arm();self.controller.browser_request("send",request)
                self.append_user("wrong" if defect=="text" else request["text"])
                if defect=="multiple":self.append_user(request["text"],4,3)
                if defect=="branch":self.append_user(request["text"],4,2)
                if defect=="epoch":
                    replacement=self.path.with_suffix(".replacement");replacement.write_bytes(self.path.read_bytes());os.replace(replacement,self.path)
                self.submit_hook(request["text"])
                self.assertEqual(self.status()["state"],"uncertain")

    def test_activity_client_process_and_records_inside_input_stage_consume_arm(self):
        for stage in ("load-buffer","paste-buffer"):
            for defect in ("permission","client","exit","records"):
                with self.subTest(stage=stage,defect=defect):
                    if self.commands:self.tearDown();self.setUp()
                    request=self.arm()
                    def inside(argv):
                        if stage in argv:
                            if defect=="permission":self.controller.observe(self.event("PermissionRequest"))
                            elif defect=="client":self.observed["writableClients"]=True
                            elif defect=="exit":self.observed["dead"]=True
                            else:self.append_user("intervening actor")
                    self.callback=inside
                    ack=self.controller.browser_request("send",request)
                    self.assertEqual(ack["state"],"not-sent" if stage=="load-buffer" else "uncertain")
                    self.assertFalse(any("send-keys" in argv for argv,_ in self.commands))
                    self.assertIsNone(self.controller.browser_arm)
                    before=len(self.commands);self.controller.browser_request("send",request);self.assertEqual(len(self.commands),before)

    def test_journal_failure_and_malformed_attempt_have_zero_input_and_consume_arm(self):
        request=self.arm()
        with self.assertRaises(cc.OperationError):self.controller.browser_request("send",{**request,"unknown":True})
        self.assertIsNone(self.controller.browser_arm)
        self.assertFalse(self.commands)
        request=self.arm(operation_id="d2")
        with patch.object(self.controller,"_save_operation",side_effect=OSError("quota")):
            self.assertEqual(self.controller.browser_request("send",request)["state"],"not-sent")
        self.assertFalse(self.commands)

    def test_transport_failure_after_possible_input_and_crash_never_repastes(self):
        request=self.arm()
        def crash(argv):
            if "paste-buffer" in argv:raise SystemExit("synthetic abrupt process death")
        self.callback=crash
        with self.assertRaises(SystemExit):self.controller.browser_request("send",request)
        self.callback=None;self.controller=self.new_controller()
        self.assertEqual(self.status()["state"],"uncertain")
        self.assertEqual(self.controller.browser_request("send",request)["state"],"uncertain")
        self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.commands),1)

    def test_controls_require_actual_consent_and_post_operation_changed_effective_evidence(self):
        with self.assertRaises(cc.OperationError):self.arm(kind="effort",consent=False)
        self.assertFalse(self.commands)
        self.controller.observe(self.event("statusLine",model="claude-opus-5-5",effort="xhigh"))
        request=self.arm(kind="effort",operation_id="control-1")
        self.assertEqual(self.controller.browser_request("control",request)["status"],"pending")
        self.assertEqual(self.controller.browser_request("control",request)["status"],"pending")
        self.controller.observe(self.event("statusLine",model="claude-opus-5-5",effort="xhigh"))
        self.assertEqual(self.controller.browser_request("control",request)["status"],"pending")
        self.controller.observe(self.event("statusLine",model="claude-opus-5-5",effort="medium"))
        receipt=self.controller.browser_request("control",request)
        self.assertEqual((receipt["status"],receipt["effective"]["effort"]),("fallback","medium"))
        self.assertIn("per-model",receipt["persistence"])
        self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.commands),1)
        self.assertEqual([data for argv,data in self.commands if "load-buffer" in argv],[b"/effort high"])

    def test_effort_becoming_equal_after_arm_or_inside_load_is_zero_input_not_applied(self):
        for stage in ("after-arm", "load-buffer"):
            with self.subTest(stage=stage):
                if stage != "after-arm":self.tearDown();self.setUp()
                request=self.arm(kind="effort",value="high")
                if stage == "after-arm":
                    self.controller.effective["effort"]="high"
                    with self.assertRaises(cc.OperationError) as caught:self.controller.browser_request("control",request)
                    self.assertEqual(caught.exception.status,"no-op")
                    self.assertFalse(self.controller._operation_path(request["requestId"]).exists())
                else:
                    def changed(argv):
                        if "load-buffer" in argv:self.controller.effective["effort"]="high"
                    self.callback=changed
                    result=self.controller.browser_request("control",request)
                    self.assertEqual(result["status"],"error");self.assertIsNone(result["evidence"])
                self.assertFalse(any("paste-buffer" in argv or "send-keys" in argv for argv,_ in self.commands))
                self.assertIsNone(self.controller._active_operation());self.assertIsNone(self.controller.browser_arm)

    def test_delayed_picker_before_arm_failed_paste_cannot_ack_control(self):
        c = self.controller
        c.observe(self.event("statusLine", model="claude-opus-5-5", effort="xhigh"))
        c.release()
        picker_entry = cc.time.monotonic_ns()  # helper starts during released session-only picker
        arm_started = cc.time.monotonic_ns()
        request = self.arm(kind="effort", value="high", operation_id="older-picker-failed-paste")
        original_run = c.run
        def failed_paste(argv, data=None):
            if "paste-buffer" in argv:
                raise cc.ControllerError("transport double: failed before processing paste")
            return original_run(argv, data=data)
        c.run = failed_paste
        initial = c.browser_request("control", request)
        self.assertEqual(initial["status"], "blocked")
        self.assertTrue(c.observe(self.event("statusLine", entryAt=picker_entry,
                                            model="claude-opus-5-5", effort="high")))
        c.state()  # delayed append is NEW, but its helper invocation predates Arm
        receipt = c.browser_request("control", request)
        self.assertEqual(receipt["status"], "blocked", "older picker must not acknowledge zero successful input")
        self.assertIsNone(receipt["evidence"])
        self.assertEqual(c._active_operation()["operationId"], request["requestId"])
        self.assertEqual(sum("paste-buffer" in argv for argv, _ in self.commands), 0)
        self.assertEqual(sum("send-keys" in argv for argv, _ in self.commands), 0)
        self.assertLessEqual(picker_entry, arm_started)
        with self.assertRaises(cc.OperationError) as caught:
            self.arm(kind="effort", value="medium", operation_id="cannot-bypass-failed-paste")
        self.assertEqual(caught.exception.status, "unresolved")

    def test_delayed_picker_before_arm_successful_transport_cannot_apply_or_fallback(self):
        cases = (("effort", "high", "high", "statusLine"),
                 ("effort", "high", "medium", "statusLine"),
                 ("model", "claude-sonnet-5", "claude-sonnet-5", "statusLine"),
                 ("model", "claude-sonnet-5", "claude-sonnet-5", "PostModelSwitch"))
        for index, (kind, requested, actual, hook) in enumerate(cases):
            with self.subTest(kind=kind, actual=actual, hook=hook):
                if index:
                    self.tearDown(); self.setUp()
                c = self.controller
                c.observe(self.event("statusLine", model="claude-opus-5-5", effort="xhigh"))
                c.release()
                picker_entry = cc.time.monotonic_ns()
                request = self.arm(kind=kind, value=requested, operation_id="older-picker-transport")
                self.assertEqual(c.browser_request("control", request)["status"], "pending")
                effective = {"model": "claude-opus-5-5", "effort": "xhigh", kind: actual}
                self.assertTrue(c.observe(self.event(hook, entryAt=picker_entry, **effective)))
                receipt = c.browser_request("control", request)
                self.assertEqual(receipt["status"], "pending", "old helper is neither applied nor fallback evidence")
                self.assertIsNone(receipt["evidence"])
                self.assertEqual(c._active_operation()["operationId"], request["requestId"])
                self.assertEqual(sum("paste-buffer" in argv for argv, _ in self.commands), 1)
                self.assertEqual(sum("send-keys" in argv for argv, _ in self.commands), 1)

    def test_new_post_operation_helper_resolves_original_late_without_second_input(self):
        c = self.controller
        c.observe(self.event("statusLine", model="claude-opus-5-5", effort="xhigh"))
        c.release()
        picker_entry = cc.time.monotonic_ns()
        request = self.arm(kind="effort", value="high", operation_id="late-original-control")
        self.assertEqual(c.browser_request("control", request)["status"], "pending")
        path = c._operation_path(request["requestId"])
        original = c._read_operation(path)
        self.assertTrue(c.observe(self.event("statusLine", entryAt=picker_entry,
                                            model="claude-opus-5-5", effort="high")))
        self.assertEqual(c.browser_request("control", request)["status"], "pending", "wait for a genuinely new helper")
        with patch.object(cc.time, "time", return_value=original["createdAt"] + cc.CONFIRMATION_SECONDS + 1):
            self.assertEqual(c.browser_request("control", request)["status"], "blocked")
        with self.assertRaises(cc.OperationError) as caught:
            self.arm(kind="effort", value="medium", operation_id="cannot-bypass-late-control")
        self.assertEqual(caught.exception.status, "unresolved")
        new_entry = cc.time.monotonic_ns()
        self.assertGreater(new_entry, original["entryBoundary"])
        self.assertTrue(c.observe(self.event("statusLine", entryAt=new_entry,
                                            model="claude-opus-5-5", effort="high")))
        c._browser_qualified = lambda: False  # late original receipt/replay needs no new input grant
        receipt = c.browser_request("control", request)
        self.assertEqual((receipt["status"], receipt["evidence"]["entryAt"]), ("applied", new_entry))
        self.assertEqual(c._read_operation(path)["entryBoundary"], original["entryBoundary"])
        self.assertIsNone(c._active_operation())
        self.assertIsNone(c.browser_arm)
        self.assertEqual(c.browser_request("control", request)["status"], "applied")
        self.assertEqual(sum("paste-buffer" in argv for argv, _ in self.commands), 1)
        self.assertEqual(sum("send-keys" in argv for argv, _ in self.commands), 1)

    def test_control_start_boundary_preserves_generation_and_out_of_order_refusals(self):
        for index, defect in enumerate(("generation", "sequence", "gap", "entry", "cutoff-equality",
                                        "unknown-cutoff", "boolean-cutoff", "zero-cutoff")):
            with self.subTest(defect=defect):
                if index:
                    self.tearDown(); self.setUp()
                c = self.controller
                request = self.arm(kind="effort", value="high", operation_id="control-order-check")
                operation_started = cc.time.monotonic_ns()
                self.assertEqual(c.browser_request("control", request)["status"], "pending")
                journal = c._read_operation(c._operation_path(request["requestId"]))
                self.assertGreaterEqual(journal["entryBoundary"], operation_started,
                                        "journal must bound this operation, not only the last observed helper")
                event = self.event("statusLine", model="claude-opus-5-5", effort="high")
                if defect == "generation": event["generation"] = "other-generation"
                elif defect == "sequence": event["sequence"] = c.seq
                elif defect == "gap": event["sequence"] = c.seq + 2
                elif defect == "entry": event["entryAt"] = c.entry_at
                elif defect == "cutoff-equality": event["entryAt"] = journal["entryBoundary"]
                else:
                    journal["entryBoundary"] = {"unknown-cutoff": None, "boolean-cutoff": True, "zero-cutoff": 0}[defect]
                    c._save_operation(journal)
                self.assertEqual(c.observe(event), defect.endswith("cutoff") or defect == "cutoff-equality")
                receipt = c.browser_request("control", request)
                self.assertNotIn(receipt["status"], ("applied", "fallback"))
                self.assertIsNone(receipt["evidence"])
                self.assertEqual(c._active_operation()["operationId"], request["requestId"])
                self.assertEqual(sum("paste-buffer" in argv for argv, _ in self.commands), 1)
                self.assertEqual(sum("send-keys" in argv for argv, _ in self.commands), 1)

    def test_control_start_boundary_survives_restart_and_replay_never_retypes(self):
        c = self.controller
        c.observe(self.event("statusLine", model="claude-opus-5-5", effort="xhigh"))
        c.release()
        picker_entry = cc.time.monotonic_ns()
        request = self.arm(kind="effort", value="high", operation_id="reload-control-boundary")
        self.assertEqual(c.browser_request("control", request)["status"], "pending")
        path = c._operation_path(request["requestId"])
        original = c._read_operation(path)
        self.controller = c = self.new_controller()
        self.assertEqual(c._read_operation(path)["entryBoundary"], original["entryBoundary"])
        self.assertEqual(c.browser_request("control", request)["status"], "blocked")
        self.assertTrue(c.observe(self.event("statusLine", entryAt=picker_entry,
                                            model="claude-opus-5-5", effort="high")))
        receipt = c.browser_request("control", request)
        self.assertEqual(receipt["status"], "blocked", "reload must preserve the operation-specific cutoff")
        self.assertIsNone(receipt["evidence"])
        self.assertEqual(c._active_operation()["operationId"], request["requestId"])
        with self.assertRaises(cc.OperationError) as caught:
            self.arm(kind="effort", value="medium", operation_id="new-id-after-reload")
        self.assertEqual(caught.exception.status, "unresolved")
        self.assertTrue(c.observe(self.event("statusLine", model="claude-opus-5-5", effort="high")))
        self.assertEqual(c.browser_request("control", request)["status"], "applied")
        self.assertEqual(c._read_operation(path)["entryBoundary"], original["entryBoundary"])
        self.assertIsNone(c._active_operation())
        self.assertIsNone(c.browser_arm)
        self.assertEqual(c.browser_request("control", request)["status"], "applied")
        self.assertEqual(sum("paste-buffer" in argv for argv, _ in self.commands), 1)
        self.assertEqual(sum("send-keys" in argv for argv, _ in self.commands), 1)

    def test_control_modal_pending_blocks_send_and_release_never_abandons(self):
        request=self.arm(kind="effort",operation_id="control-1")
        self.controller.browser_request("control",request)
        self.controller.observe(self.event("PermissionRequest"))
        self.assertEqual(self.controller.browser_request("control",request)["status"],"blocked")
        c=self.controller
        release={"schemaVersion":1,"bindingRef":self.meta["generation"],"activityRevision":c.revision,
                 "controlRevision":c.control_revision,"operationHash":request["operationHash"]}
        c.browser_request("release",release)
        self.assertEqual(c.state()["ownership"],"released")
        with self.assertRaises(cc.OperationError):self.arm(operation_id="new-send")
        self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.commands),1)

    def test_actual_production_gate_cannot_be_enabled_by_launch_metadata_or_arm(self):
        self.controller._browser_qualified = cc.ClaudeController._browser_qualified.__get__(self.controller)
        self.assertFalse(self.controller.state()["capabilities"]["nativeInput"])
        with self.assertRaises(cc.OperationError) as caught:self.arm()
        self.assertEqual(caught.exception.status,"unqualified")
        self.assertFalse(self.commands)

    def test_long_history_and_large_full_acceptance_do_not_use_small_preflight_limits(self):
        self.rows=[record(n,n-1 if n>1 else None,"assistant",[{"type":"text","text":"turn"}],cwd=self.meta["cwd"]) for n in range(1,1202)]
        self.rows[-1]["message"]["stop_reason"]="end_turn"
        self.write_rows();self.target=self.current_target();self.controller.turn=None
        text="😀\n"*100000+"TAIL"
        request=self.arm(text);self.controller.browser_request("send",request)
        self.append_user(text,1202,1201);self.submit_hook(text)
        self.assertEqual(self.status()["state"],"confirmed")
        witness=cc.read_private(self.controller._operation_path("delivery-1"),cc.OPERATION_LIMIT)
        self.assertEqual((witness["boundary"]["count"],witness["evidence"]["position"]),(1201,1201))

    def test_duplicate_prompt_provenance_and_conflicting_writer_cannot_confirm(self):
        request=self.arm();self.controller.browser_request("send",request)
        self.append_user(request["text"]);self.submit_hook(request["text"]);self.submit_hook(request["text"])
        self.assertEqual(self.status()["state"],"pending")
        self.observed["writableClients"]=True
        self.assertEqual(self.status()["state"],"uncertain")
        self.observed["writableClients"]=False
        self.assertEqual(self.status()["state"],"uncertain")

    def test_confirmed_receipt_survives_late_runtime_error_without_retry(self):
        request=self.arm();self.controller.browser_request("send",request)
        self.append_user(request["text"]);self.submit_hook(request["text"])
        self.assertEqual(self.status()["state"],"confirmed")
        self.controller.observe(self.event("StopFailure"))
        result=self.status()
        self.assertEqual(result["state"],"confirmed");self.assertIn("AFTER acceptance",result["runtimeError"])
        self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.commands),1)

    def test_global_lock_serializes_actual_second_process_inside_paste_window(self):
        request=self.arm()
        outcomes=[]
        def inside(argv):
            if "paste-buffer" not in argv:return
            program="import os,fcntl,sys; f=os.open(sys.argv[1],os.O_RDWR);\ntry: fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)\nexcept BlockingIOError: sys.exit(42)\nsys.exit(0)"
            result=subprocess.run([sys.executable,"-c",program,str(self.directory/"journal/cockpit.lock")],timeout=10,capture_output=True)
            outcomes.append(result.returncode)
        self.callback=inside
        self.assertEqual(self.controller.browser_request("send",request)["state"],"pending")
        self.assertEqual(outcomes,[42])

    def test_control_same_value_timer_not_ack_new_postmodelswitch_can_ack(self):
        self.controller.observe(self.event("statusLine",model="claude-opus-5-5",effort="xhigh"))
        request=self.arm(kind="model",operation_id="model-1",value="claude-opus-5-5")
        self.controller.browser_request("control",request)
        self.controller.observe(self.event("statusLine",model="claude-opus-5-5",effort="xhigh"))
        self.assertEqual(self.controller.browser_request("control",request)["status"],"pending")
        self.controller.observe(self.event("PostModelSwitch",model="claude-opus-5-5"))
        self.assertEqual(self.controller.browser_request("control",request)["status"],"applied")
        # Gate revocation still permits the known-ID read-existing result.
        self.controller._browser_qualified=lambda:False
        self.assertEqual(self.controller.browser_request("control",request)["status"],"applied")
        self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.commands),1)

    def test_reader_and_controller_restart_restore_only_exact_private_incarnation_prefix(self):
        request=self.arm();self.controller.browser_request("send",request)
        self.append_user(request["text"])
        self.assertEqual(self.status()["state"],"pending")
        self.reader=cc.ClaudeReader([{"id":"native","root":str(self.root),"native":True}])
        self.controller=self.new_controller()
        self.assertEqual(self.status()["state"],"uncertain")
        self.submit_hook(request["text"])
        self.assertEqual(self.status()["state"],"confirmed")
        self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.commands),1)

    def test_same_length_candidate_rewrite_after_observation_cannot_recover_by_equality(self):
        request=self.arm();self.controller.browser_request("send",request)
        self.append_user(request["text"])
        self.assertEqual(self.status()["state"],"pending")
        before=self.path.read_bytes();self.path.write_bytes(before.replace(b'"uuid": "'+uid(3).encode()+b'"',b'"uuid": "'+uid(4).encode()+b'"'))
        self.reader=cc.ClaudeReader([{"id":"native","root":str(self.root),"native":True}])
        self.controller=self.new_controller()
        self.assertEqual(self.status()["state"],"uncertain")
        self.submit_hook(request["text"])
        self.assertEqual(self.status()["state"],"uncertain")

    def test_restart_never_restores_a_live_browser_arm_or_allows_preflight_bypass(self):
        request=self.arm()
        self.controller=self.new_controller()
        self.assertEqual(self.controller.state()["arm"],"none")
        with self.assertRaises(cc.OperationError):self.controller.browser_request("send",request)
        self.assertFalse(self.commands)
        request=self.arm(operation_id="d2");self.controller.browser_request("send",request)
        with self.assertRaises(cc.ControllerError):self.controller.arm("other",attended=True,normal_empty_prompt=True)
        self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.commands),1)

    def test_corrupt_journal_marker_payload_or_false_receipt_blocks_without_retry(self):
        request=self.arm();self.controller.browser_request("send",request)
        path=self.controller._operation_path("delivery-1")
        original=cc.read_private(path,cc.OPERATION_LIMIT)
        for damaged in ({**original,"state":"confirmed","evidence":None},{**original,"text":"changed bytes"}, {"kind":"send"}):
            cc.write_private(path,damaged)
            with self.assertRaises(cc.ControllerError):self.status()
            with self.assertRaises(cc.ControllerError):self.arm(operation_id="new-id")
        cc.write_private(path,original)
        cc.write_private(self.directory/"journal/active.json",[])
        with self.assertRaises(cc.ControllerError):self.controller.state()
        with self.assertRaises(cc.ControllerError):self.arm(operation_id="new-id")
        self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.commands),1)

    def test_stage_and_confirmation_persistence_failures_are_states_not_retryable_transport_errors(self):
        original=self.controller._save_operation
        request=self.arm()
        def no_possible(record):
            if record['stage']=='possible-input':raise OSError('quota before paste')
            return original(record)
        with patch.object(self.controller,'_save_operation',side_effect=no_possible):
            self.assertEqual(self.controller.browser_request('send',request)['state'],'not-sent')
        self.assertFalse(any('paste-buffer' in argv for argv,_ in self.commands))
        request=self.arm(operation_id='after-quota')
        def no_entered(record):
            if record['stage']=='entered':raise OSError('quota after Enter')
            return original(record)
        with patch.object(self.controller,'_save_operation',side_effect=no_entered):
            self.assertEqual(self.controller.browser_request('send',request)['state'],'uncertain')
        self.assertIsNotNone(self.controller._active_operation())
        self.append_user(request['text']);self.submit_hook(request['text'])
        def no_confirmation(record):
            if record['state']=='confirmed':raise OSError('confirmation persistence failed')
            return original(record)
        with patch.object(self.controller,'_save_operation',side_effect=no_confirmation):
            receipt=self.status('after-quota')
            self.assertEqual(receipt['state'],'uncertain');self.assertIsNone(receipt['evidence'])
            with self.assertRaises(cc.OperationError):self.arm(operation_id='new-id')
        self.assertEqual(self.status('after-quota')['state'],'confirmed')
        self.assertEqual(sum('paste-buffer' in argv for argv,_ in self.commands),1)

    def test_post_model_switch_helper_projects_actual_to_model_not_requested_value(self):
        payload={'session_id':SESSION,'transcript_path':str(self.path),'cwd':self.meta['cwd'],
                 'from_model':'claude-opus-5-5','to_model':'claude-sonnet-5'}
        cc.emit_telemetry(self.directory,'PostModelSwitch',json.dumps(payload).encode(),entry_at=10000)
        observed=json.loads((self.directory/'telemetry.jsonl').read_text().splitlines()[-1])
        self.assertEqual(observed['model'],'claude-sonnet-5');self.assertNotIn('effort',observed)
        self.assertNotIn('prompt',observed)

    def test_abrupt_death_before_input_after_enter_and_before_after_confirmation_persist(self):
        for point in ('before-input','after-enter','before-confirm','after-confirm'):
            with self.subTest(point=point):
                if point!='before-input': self.tearDown(); self.setUp()
                request = self.arm()
                if point in ('before-input','after-enter'):
                    def crash(argv):
                        if ('load-buffer' if point=='before-input' else 'send-keys') in argv:
                            raise SystemExit('isolated abrupt-death double')
                    self.callback = crash
                    with self.assertRaises(SystemExit): self.controller.browser_request('send',request)
                    self.callback = None; self.controller = self.new_controller()
                    expected = 'not-sent' if point=='before-input' else 'uncertain'
                    self.assertEqual(self.controller.browser_request('send',request)['state'],expected)
                    self.assertEqual(sum('paste-buffer' in argv for argv,_ in self.commands),0 if point=='before-input' else 1)
                else:
                    self.controller.browser_request('send',request)
                    self.append_user(request['text']); self.submit_hook(request['text'])
                    original = self.controller._save_operation
                    def crash(record):
                        if record['state']=='confirmed':
                            if point=='after-confirm': original(record)
                            raise SystemExit('isolated confirmation-persist death')
                        return original(record)
                    with patch.object(self.controller,'_save_operation',side_effect=crash):
                        with self.assertRaises(SystemExit): self.status()
                    durable = cc.read_private(self.controller._operation_path('delivery-1'),cc.OPERATION_LIMIT)
                    self.assertEqual(durable['state'],'confirmed' if point=='after-confirm' else 'pending')
                    self.assertEqual(durable['evidence'] is not None,point=='after-confirm')
                    self.controller = self.new_controller()
                    self.assertEqual(self.status()['state'],'confirmed')
                    self.assertEqual(self.controller.browser_request('send',request)['state'],'confirmed')
                    self.assertEqual(sum('paste-buffer' in argv for argv,_ in self.commands),1)
                self.assertIsNone(self.controller.browser_arm)


class QualificationTests(unittest.TestCase):
    """Real proof/reader/engine; explicit source/build/native/attendee DOUBLES only."""
    def setUp(self):
        import copy
        self.copy = copy.deepcopy
        self.f = BrowserOperationTests()
        self.f.setUp()
        self.c = self.f.controller
        self.c.__dict__.pop("_browser_qualified")
        self.c.__dict__.pop("_control_supported")
        self.c.meta["cliVersion"] = getattr(self, "native_version", "synthetic-v1")
        self.c.reader.probe_version = self.c.meta["cliVersion"]
        if hasattr(self, "native_version"):
            self.c.reader.qualify_native_source(self.c.reader.native_checkpoint(str(self.f.path), SESSION), self.native_version)
            self.c._correlate_stop()
        cc.write_private(self.c.directory / "launch.json", self.c.meta)
        self.binary = self.c.directory / "native-build"
        self.binary.write_bytes(b"explicit offline native binary double")
        self.binary_patch = patch.object(cc, "CLAUDE", self.binary)
        self.binary_patch.start()
        self.f.observed["executable"] = self.f.observed["execExecutable"] = str(self.binary)
        # Offline double of /proc/PID/exe: the file the "running" native process executes.
        self.running_patch = patch.object(cc, "running_binary", side_effect=lambda native: (lambda st: {
            "path": str(self.binary), "file": [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]})(self.binary.stat()))
        self.running_patch.start()
        self.source = {"companion": {"commit": "a"*40, "tree": "b"*40, "blobs": {"source": "c"*64}},
                       "secondary": {"commit": "d"*40, "tree": "e"*40, "blobs": {"runtime": "f"*64}}}
        self.source_patch = patch.object(cc, "qualification_source", return_value=self.copy(self.source))
        self.source_mock = self.source_patch.start()
        # These are synthetic hash-only hook records, NOT native observations.
        prompt = {"generation": self.c.meta["generation"], "session": SESSION, "transcript": str(self.f.path),
                  "kind": "UserPromptSubmit", "sequence": 2, "entryAt": 200,
                  "promptHash": hashlib.sha256(b"old prompt").hexdigest()}
        modal = {**prompt, "kind": "Notification", "sequence": 3, "entryAt": 300}
        raw = b"".join(json.dumps(e).encode()+b"\n" for e in (prompt, modal))
        (self.c.directory / "telemetry.jsonl").write_bytes(raw)
        self.c.telemetry_offset = len(raw)
        self.c.seq, self.c.entry_at = 3, 300
        self.c.pending_stop = None
        self.c.effective = {"model": "claude-opus-5-5", "effort": "xhigh"}
        boundary = self.c.reader.operation_checkpoint(self.f.target, str(self.f.path), SESSION)
        record = {**boundary["eligible"][0], "generation": self.c.meta["generation"], "fileEpoch": boundary["fileEpoch"],
                  "promptSequence":2,"promptEntryAt":200}
        stat = self.binary.stat()
        self.proof = {"schemaVersion": 1, "scope": "isolated-N3-attempt", "binding": self.c._qualification_binding(),
                      "source": self.copy(self.source), "build": {"path": str(self.binary),
                      "file": [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns],
                       "sha256": hashlib.sha256(self.binary.read_bytes()).hexdigest(), "version": self.c.meta["cliVersion"] + " (double)"},
                      "boundary": boundary, "controls": {"model": ["claude-opus-5-5"], "effort": ["high"]},
                      "maxPersistence": None, "telemetry": {"offset":len(raw), "prefixHash":hashlib.sha256(raw).hexdigest(),
                      "prompt":prompt, "modal":modal}, "gates": {
                      "N1": {"record":record,"promptSequence":2,"effective":dict(self.c.effective),"workflowyPair":[{
                          "name":"mcp__workflowy__system","verb":"ping","emptyParams":True,"status":"stored","resultUuid":uid(2)}]},
                      "N2": {"modalBefore":1,"modalAfter":2,"staleArmRefused":True,"busyRefusal":True,
                             "attendedBoundary":"normal-empty-prompt; detected modal invalidates; no unattended claim"},
                      "N3":"IN PROGRESS; isolated attended test only"}}
        prior=self.c.directory/"prior-exit"
        prior.mkdir(mode=0o700)
        cc.write_private(prior/"preflight-evidence.json",{"source":self.copy(self.source),"build":self.proof["build"],
                         "N1":"PASS; synthetic prior identity double","noShellExit":"PASS; owned pane dead",
                         "generation":"prior-generation","session":SESSION,
                         "exitBinding":{"native":[99999999,"ended"],"generation":"prior-generation","session":SESSION}})
        self.proof["exitWitness"]=cc.qualification_exit(prior,self.source,self.proof["build"])

    def test_exit_evidence_ignores_an_unrelated_commit_between_stages_but_not_a_source_change(self):
        prior=self.c.directory/"prior-exit"
        moved=self.copy(self.source);moved["companion"]["commit"]="9"*40;moved["companion"]["tree"]="8"*40
        self.assertEqual(cc.qualification_exit(prior,moved,self.proof["build"]),self.proof["exitWitness"])
        changed=self.copy(self.source);changed["companion"]["blobs"]["source"]="0"*64
        with self.assertRaises(cc.ControllerError):cc.qualification_exit(prior,changed,self.proof["build"])
        with self.assertRaises(cc.ControllerError):cc.qualification_exit(prior,{"bad":"shape"},self.proof["build"])

    def tearDown(self):
        self.source_patch.stop(); self.binary_patch.stop(); self.running_patch.stop(); self.f.tearDown()

    def enable_attempt(self):
        self.c.qualification_attempt = self.copy(self.proof)
        self.assertTrue(self.c._browser_qualified())

    def complete_send(self, number, operation_id):
        text = "small 🌈\n\nLiteral `$; tail. Reply in at most 128 tokens."
        request = self.f.arm(text, operation_id=operation_id)
        self.assertEqual(self.c.browser_request("send", request)["state"], "pending")
        self.f.append_user(text, number, number-1)
        self.f.submit_hook(text)
        self.assertEqual(self.f.status(operation_id)["state"], "confirmed")
        answer = record(number+1, number, "assistant", [{"type":"text","text":"small answer " + str(number)}],cwd=self.c.meta["cwd"])
        answer["message"]["stop_reason"] = "end_turn"
        self.f.rows.append(answer)
        with self.f.path.open("a") as stream: stream.write(json.dumps(answer)+"\n")
        self.c.observe(self.f.event("Stop",lastAssistantHash=hashlib.sha256(("small answer "+str(number)).encode()).hexdigest()))
        return self.c._read_operation(self.c._operation_path(operation_id))

    def test_no_boolean_or_persisted_attempt_enable_and_capability_scope_is_explicit(self):
        self.assertFalse(self.c._browser_qualified())
        cc.write_private(self.c.directory/"qualification.json", {"qualified":True,"N1":"PASS","N2":"PASS","N3":"PASS"})
        self.assertFalse(self.c._browser_qualified())
        cc.write_private(self.c.directory/"qualification.json",self.proof)
        self.assertFalse(self.c._browser_qualified())
        self.enable_attempt()
        capability = self.c.state()["capabilities"]
        self.assertTrue(capability["nativeInput"])
        self.assertFalse(capability["productionQualified"])
        self.assertEqual(capability["nativeControls"],self.proof["controls"])
        self.c.qualification_attempt=None
        self.assertFalse(self.c._browser_qualified())

    def test_every_source_build_process_record_and_native_telemetry_witness_is_required(self):
        self.enable_attempt()
        mutations = [("binding", "generation", "other"), ("build", "sha256", "not-a-hash"),
                     ("telemetry", "prefixHash", "0"*64), ("boundary", "fileEpoch", "wrong-epoch"),
                     ("exitWitness", "hash", "0"*64)]
        for parent,key,value in mutations:
            self.c.qualification_attempt=self.copy(self.proof)
            self.c.qualification_attempt[parent][key]=value
            self.assertFalse(self.c._browser_qualified(),parent)
        self.c.qualification_attempt=self.copy(self.proof)
        self.c.qualification_attempt["gates"]["N1"]["record"]["hash"]="0"*64
        self.assertFalse(self.c._browser_qualified())
        self.c.qualification_attempt=self.copy(self.proof)
        self.source_mock.return_value={"different":"committed source"}
        self.assertFalse(self.c._browser_qualified())
        self.source_mock.return_value=self.copy(self.source)
        moved=self.copy(self.source);moved["companion"]["commit"]="9"*40;moved["companion"]["tree"]="8"*40
        self.source_mock.return_value=moved  # an unrelated commit moves HEAD, not the covered bytes
        self.assertTrue(self.c._browser_qualified())
        self.source_mock.return_value=self.copy(self.source)
        self.f.observed["native"]=[123,"new-start"]
        self.assertFalse(self.c._browser_qualified())
        self.f.observed["native"]=self.c.meta["native"]
        self.binary.write_bytes(b"changed native executable")
        self.assertFalse(self.c._browser_qualified())
        self.assertEqual(self.f.commands,[])

    def test_control_support_is_authoritative_before_arm_and_inside_load_to_paste(self):
        self.enable_attempt()
        for kind,value in (("effort","max"),("effort","xhigh"),("model","claude-sonnet-5")):
            with self.assertRaises(cc.OperationError):self.f.arm(kind=kind,value=value)
        self.assertEqual(self.f.commands,[])
        request=self.f.arm(kind="effort",value="high")
        def change(argv):
            if "load-buffer" in argv:self.c.qualification_attempt["controls"]["effort"]=["xhigh"]
        self.f.callback=change
        result=self.c.browser_request("control",request)
        self.assertEqual(result["status"],"error")
        self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.f.commands),0)
        self.assertIsNone(self.c.browser_arm)

    def test_two_small_attempt_bound_and_final_proof_requires_actual_durable_receipts(self):
        self.enable_attempt()
        with self.assertRaises(cc.OperationError):
            request=self.f.arm("large"*600+"128 tokens",operation_id="large")
            self.c.browser_request("send",request)
        deliveries=[self.complete_send(3,"n3-first"),self.complete_send(5,"n3-second")]
        with self.assertRaises(cc.OperationError):
            request=self.f.arm("third Reply in at most 128 tokens.",operation_id="n3-third")
            self.c.browser_request("send",request)
        receipts=[]
        for kind,value,event in (("model","claude-opus-5-5","PostModelSwitch"),("effort","high","statusLine")):
            request=self.f.arm(kind=kind,value=value,operation_id="n3-"+kind)
            self.assertEqual(self.c.browser_request("control",request)["status"],"pending")
            self.c.observe(self.f.event(event,model="claude-opus-5-5",effort=value if kind=="effort" else "xhigh"))
            self.c.state()
            receipts.append(self.c._read_operation(self.c._operation_path("n3-"+kind)))
            self.assertEqual(receipts[-1]["state"],"applied")
        final=self.copy(self.c.qualification_attempt)
        final["scope"]="qualified-generation"
        summary=lambda r:{k:r[k] for k in ("operationId","hash","state","evidence")}
        final["gates"]["N3"]={"deliveries":list(map(summary,deliveries)),"controls":list(map(summary,receipts)),
                             "cockpit":"observed context/refine/history/held-inspector/unchanged-and-retained-draft"}
        self.c.qualification_attempt=None
        cc.write_private(self.c.directory/"qualification.json",final)
        self.assertTrue(self.c._browser_qualified())
        self.assertTrue(self.c.state()["capabilities"]["productionQualified"])
        record_path=self.c._operation_path("n3-effort")
        saved=cc.read_private(record_path,cc.OPERATION_LIMIT)
        saved["evidence"]["sequence"]=0
        cc.write_private(record_path,saved)
        self.assertFalse(self.c._browser_qualified())

    def complete_final_proof(self):
        """Real proof checker/reader/journals/engine; source/build/input are doubles."""
        self.enable_attempt()
        deliveries = [self.complete_send(3, "n3-first"), self.complete_send(5, "n3-second")]
        controls = []
        for kind, value, event in (("model", "claude-opus-5-5", "PostModelSwitch"), ("effort", "high", "statusLine")):
            request = self.f.arm(kind=kind, value=value, operation_id="n3-" + kind)
            self.assertEqual(self.c.browser_request("control", request)["status"], "pending")
            self.c.observe(self.f.event(event, model="claude-opus-5-5", effort=value if kind == "effort" else "xhigh"))
            self.c.state()
            controls.append(self.c._read_operation(self.c._operation_path("n3-" + kind)))
            self.assertEqual(controls[-1]["state"], "applied")
        final = self.copy(self.c.qualification_attempt)
        summary = lambda r: {k: r[k] for k in ("operationId", "hash", "state", "evidence")}
        final.update(scope="qualified-generation", boundary=self.c.reader.operation_checkpoint(
            self.f.target, str(self.f.path), SESSION))
        final["gates"]["N3"] = {"deliveries": list(map(summary, deliveries)), "controls": list(map(summary, controls)),
            "cockpit": "observed context/refine/history/held-inspector/unchanged-and-retained-draft"}
        self.c.qualification_attempt = None
        cc.write_private(self.c.directory / "qualification.json", final)
        self.assertTrue(self.c._browser_qualified())
        return final

    def test_final_effort_mechanism_all_levels_session_only_max_production_and_noop_refusal(self):
        final=self.complete_final_proof()
        self.assertEqual(final["controls"]["effort"],["high"],"proof records exercised command, not inferred observations")
        self.c.release()
        reader,c=self.production_controller();state=c.state()
        self.assertEqual(state["effective"]["effort"],"high")
        self.assertEqual(state["capabilities"]["nativeControls"]["effort"],["low","medium","high","xhigh","max"])
        self.assertEqual(state["capabilities"]["maxPersistence"],cc.MAX_SESSION_ONLY)
        self.assertEqual(state["capabilities"]["nativeControls"]["model"],["claude-opus-5-5"])
        session=reader.sessions()["sessions"][0]
        scope=next(x["scopeRef"] for x in session["scopes"] if x["label"]=="main")
        page=reader.events(sessionRef=session["sessionRef"],scopeRef=scope)
        self.f.controller=c;self.f.reader=reader;self.f.target=page["targetRef"]
        before=len(self.f.commands)
        with self.assertRaises(cc.OperationError) as refused:self.f.arm(kind="effort",value="high",operation_id="same")
        self.assertEqual(refused.exception.status,"no-op")
        self.assertFalse(c._operation_path("same").exists());self.assertIsNone(c._active_operation())
        self.assertEqual(len(self.f.commands),before)
        for value in ("low","medium","xhigh","max","high"):
            request=self.f.arm(kind="effort",value=value,operation_id="ordinary-"+value)
            self.assertEqual(c.browser_request("control",request)["status"],"pending")
            # Prior value, request echo and unchanged timer are NOT acknowledgment.
            c.observe(self.f.event("statusLine",model="claude-opus-5-5",effort=c.effective["effort"]))
            self.assertEqual(c.browser_request("control",request)["status"],"pending")
            c.observe(self.f.event("statusLine",model="claude-opus-5-5",effort=value))
            applied=c.browser_request("control",request)
            self.assertEqual((applied["status"],applied["effective"]["effort"]),("applied",value))
            self.assertGreater(applied["evidence"]["sequence"],c._read_operation(c._operation_path(request["requestId"]))["telemetryBoundary"])
            self.assertIsNone(c._active_operation())
        with self.assertRaises(cc.OperationError):self.f.arm(kind="effort",value="low",consent=False,operation_id="no-consent")
        with self.assertRaises(cc.OperationError):self.f.arm(kind="model",value="claude-sonnet-5",operation_id="model-unproved")
        self.assertIn("armId",c.browser_arm or self.f.controller.browser_request("arm",{
            **browser_body(),"bindingRef":c.meta["generation"],"targetRef":self.f.target,
            "activityRevision":c.revision,"controlRevision":c.control_revision}))
        self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.f.commands)-sum("paste-buffer" in argv for argv,_ in self.f.commands[:before]),5)

    def test_effort_mechanism_needs_new_correlated_direct_receipt_and_generation(self):
        final=self.complete_final_proof()
        operation=self.c._operation_path("n3-effort");original=cc.read_private(operation,cc.OPERATION_LIMIT)
        for defect in ("timer","sequence","entry","generation","kind","unacknowledged","max"):
            with self.subTest(defect=defect):
                proof=self.copy(final);receipt=self.copy(original)
                if defect=="timer":receipt["priorEffective"]["effort"]="high"
                elif defect=="sequence":receipt["evidence"]["sequence"]=receipt["telemetryBoundary"]
                elif defect=="entry":receipt["evidence"]["entryAt"]=receipt["entryBoundary"]
                elif defect=="generation":receipt["evidence"]["generation"]="other-generation"
                elif defect=="kind":receipt["evidence"]["kind"]="PostModelSwitch"
                elif defect=="unacknowledged":receipt["state"]="pending";receipt["evidence"]=None
                else:proof["controls"]["effort"]=["max"]
                proof["gates"]["N3"]["controls"][1].update(state=receipt["state"],evidence=receipt["evidence"])
                cc.write_private(operation,receipt);cc.write_private(self.c.directory/"qualification.json",proof)
                self.assertFalse(self.c._browser_qualified())
        cc.write_private(operation,original);cc.write_private(self.c.directory/"qualification.json",final)
        self.assertTrue(self.c._browser_qualified())
        self.f.observed["generation"]="changed"
        self.assertFalse(self.c._browser_qualified())

    def test_final_qualification_rejects_pre_operation_direct_effort_receipt(self):
        entries = []
        original_request = self.c.browser_request
        def capture_picker_entry(action, data):
            if action == "arm" and data["operation"]["kind"] == "effort":
                entries.append(cc.time.monotonic_ns())
            return original_request(action, data)
        with patch.object(self.c, "browser_request", side_effect=capture_picker_entry):
            final = self.complete_final_proof()
        self.assertEqual(len(entries), 1)
        operation = self.c._operation_path("n3-effort")
        original = self.c._read_operation(operation)
        self.assertGreater(original["evidence"]["sequence"], original["telemetryBoundary"])
        self.assertEqual(original["evidence"]["effective"]["effort"], original["value"])
        self.assertNotEqual(original["value"], original["priorEffective"]["effort"])
        for entry in (entries[0], original["entryBoundary"], None, True):
            with self.subTest(entry=entry):
                receipt, proof = self.copy(original), self.copy(final)
                receipt["evidence"]["entryAt"] = entry
                proof["gates"]["N3"]["controls"][1]["evidence"] = self.copy(receipt["evidence"])
                cc.write_private(operation, receipt)
                cc.write_private(self.c.directory / "qualification.json", proof)
                self.assertIsNone(self.c._qualification(), "new sequence/changed value cannot bless a pre-operation helper")
                _, consumer = self.production_controller()
                self.assertFalse(consumer.state()["capabilities"]["productionQualified"])
        cc.write_private(operation, original)
        cc.write_private(self.c.directory / "qualification.json", final)
        self.assertTrue(self.c._browser_qualified(), "genuinely post-operation receipt still qualifies non-max effort")

    def production_controller(self, *, root=None):
        import server
        with patch.dict(os.environ, {"CLAUDE_HISTORY_ROOT": str(root or self.f.root),
                                     "CLAUDE_CONTROLLER_RUN": str(self.c.directory)}, clear=False), \
                patch.object(cc.ClaudeController, "_probe", return_value=self.f.observed):
            reader = server.configured_claude_reader()
            # Exercise ordinary server configured-reader/controller construction.
            # The audited server spelled this exact construction inline; retain
            # executable baseline comparison rather than failing on a new helper.
            factory = getattr(server, "configured_claude_controller", lambda r:
                server.ClaudeController(os.environ["CLAUDE_CONTROLLER_RUN"], reader=r))
            controller = factory(reader)
        controller.run = self.f.run_native
        controller.journal_root = self.c.journal_root  # only PRIVATE test namespace injection
        return reader, controller

    def test_distinct_production_reader_consumes_real_final_proof_and_guarded_http_operation(self):
        import server
        import urllib.request
        import threading
        self.complete_final_proof()
        old_target, old_epoch = self.f.target, self.proof["boundary"]["fileEpoch"]
        old_page = self.c.reader.events(targetRef=old_target)
        old_arm = self.f.arm("stale browser arm", operation_id="stale-browser")
        self.c.release()
        reader, c = self.production_controller()
        self.assertIsNone(reader.probe_version)
        self.assertIsNot(reader, self.c.reader)
        self.assertEqual(reader.files, {})
        state = c.state()
        # On 64f8872 THIS assertion fails by False, not import/missing-method error.
        self.assertTrue(state["capabilities"]["productionQualified"])
        self.assertTrue(state["capabilities"]["nativeInput"])
        self.assertIsNone(c.browser_arm)
        self.assertEqual(state["ownership"], "released")
        with self.assertRaises(cc.ReaderError): reader.validate_target(old_target)
        with self.assertRaises(cc.ReaderError): reader.events(targetRef=old_target, cursor=old_page["deltaCursor"])
        with self.assertRaises(cc.OperationError): c.browser_request("send", old_arm)
        session = reader.sessions()["sessions"][0]
        scope = next(x["scopeRef"] for x in session["scopes"] if x["label"] == "main")
        page = reader.events(sessionRef=session["sessionRef"], scopeRef=scope)
        self.assertNotEqual(page["fileEpoch"], old_epoch)
        self.assertNotEqual(page["targetRef"], old_target)
        # No inherited browser IDs/arms; newly issued target goes through REAL Handler.
        old = server._claude_reader, server._claude_controller
        server._claude_reader, server._claude_controller = reader, c
        http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        thread = threading.Thread(target=http.serve_forever, daemon=True); thread.start()
        origin = "http://127.0.0.1:" + str(http.server_address[1])
        def post(route, body):
            request = urllib.request.Request(origin + "/api/claude/" + route, data=json.dumps(body).encode(),
                headers={"Origin": origin, "Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=5) as response: return json.load(response)
        try:
            text = "Production continuation 🌈\n\nLiteral `$; tail"
            digest = hashlib.sha256(text.encode()).hexdigest()
            body = {"schemaVersion": 1, "bindingRef": c.meta["generation"], "targetRef": page["targetRef"],
                    "targetRevision": 7, "activityRevision": c.revision, "controlRevision": c.control_revision,
                    "operation": {"kind": "send", "operationId": "production-first", "operationHash": digest},
                    "attendedEmptyPrompt": True}
            ack = post("arm", body)
            request = {k: body[k] for k in ("schemaVersion", "bindingRef", "targetRef", "targetRevision", "controlRevision")}
            request.update(activityRevision=ack["activityRevision"], armId=ack["armId"], operationHash=digest,
                           deliveryId="production-first", text=text)
            self.assertEqual(post("send", request)["state"], "pending")
            self.f.append_user(text, 7, 6)
            c.observe({**self.f.event("UserPromptSubmit"), "sequence": c.seq + 1,
                       "entryAt": max(cc.time.monotonic_ns(), c.entry_at + 1), "promptHash": digest})
            with urllib.request.urlopen(origin + "/api/claude/delivery?deliveryId=production-first", timeout=5) as response:
                receipt = json.load(response)
            self.assertEqual(receipt["state"], "confirmed")
            self.assertEqual(receipt["identity"]["targetRef"], page["targetRef"])
            self.assertEqual(receipt["evidence"]["fileEpoch"], page["fileEpoch"])
            self.assertEqual(sum("paste-buffer" in argv for argv, _ in self.f.commands), 5)
        finally:
            http.shutdown(); http.server_close(); thread.join(5)
            server._claude_reader, server._claude_controller = old

    def test_distinct_reader_adoption_refuses_source_version_store_prefix_and_generation_changes(self):
        final = self.complete_final_proof()
        raw = self.f.path.read_bytes()
        for key, value in (("storeKey", "wrong"), ("storeRoot", str(self.f.directory)),
                           ("chainHash", "0"*64), ("fileEpoch", "corrupt-private-epoch"), ("session", uid(99)),
                           ("transcript", str(self.f.root / (uid(99)+".jsonl")))):
            with self.subTest(key=key):
                bad = self.copy(final); bad["boundary"][key] = value
                cc.write_private(self.c.directory / "qualification.json", bad)
                _, consumer = self.production_controller()
                self.assertFalse(consumer.state()["capabilities"]["nativeInput"])
        cc.write_private(self.c.directory / "qualification.json", final)
        for content in (raw[:-1], raw.replace(b"old prompt", b"new prompt"),
                        raw.replace(b"synthetic-v1", b"synthetic-v2"), raw.replace(b"small answer 5", b"small answer X")):
            with self.subTest(content=hashlib.sha256(content).hexdigest()):
                self.f.path.write_bytes(content)
                _, consumer = self.production_controller()
                self.assertFalse(consumer.state()["capabilities"]["productionQualified"])
                self.f.path.write_bytes(raw)
        replacement = self.f.root / "replacement"
        replacement.write_bytes(raw); replacement.replace(self.f.path)
        _, consumer = self.production_controller()
        self.assertFalse(consumer.state()["capabilities"]["nativeInput"])
        self.assertEqual(sum("paste-buffer" in argv for argv, _ in self.f.commands), 4)

    def test_distinct_reader_final_proof_still_blocks_attempt_build_activity_and_unresolved_journal(self):
        final = self.complete_final_proof()
        for parent, key, value in (("binding", "generation", "other"), ("build", "sha256", "bad"),
                                    ("gates", "N3", "IN PROGRESS; isolated attended test only")):
            bad = self.copy(final); bad[parent][key] = value
            cc.write_private(self.c.directory / "qualification.json", bad)
            _, c = self.production_controller()
            self.assertFalse(c.state()["capabilities"]["nativeInput"])
        cc.write_private(self.c.directory / "qualification.json", self.proof)
        _, c = self.production_controller()
        self.assertFalse(c.state()["capabilities"]["nativeInput"])
        cc.write_private(self.c.directory / "qualification.json", final)
        reader, c = self.production_controller()
        self.assertTrue(c.state()["capabilities"]["nativeInput"])
        # Unresolved operation cannot be hidden by adopting into yet another reader.
        session = reader.sessions()["sessions"][0]
        target = reader.events(sessionRef=session["sessionRef"], scopeRef=session["scopes"][0]["scopeRef"])["targetRef"]
        original = self.f.controller, self.f.target
        self.f.controller, self.f.target = c, target
        pending = self.f.arm(operation_id="unresolved-production")
        c.browser_request("send", pending)
        _, new = self.production_controller()
        state = new.state()
        self.assertEqual(state["unresolved"]["state"], "uncertain")
        self.assertIsNone(new.browser_arm)
        with self.assertRaises(cc.OperationError):
            new.browser_request("arm", {"schemaVersion":1, "bindingRef":new.meta["generation"], "targetRef":target,
                "targetRevision":1, "activityRevision":new.revision, "controlRevision":new.control_revision,
                "operation":{"kind":"send","operationId":"new-id","operationHash":hashlib.sha256(b"new").hexdigest()},
                "attendedEmptyPrompt":True})
        self.f.controller, self.f.target = original

    def test_distinct_reader_promotes_only_exact_observed_native_version_not_global_support(self):
        import sys
        original_record = record
        def native_record(*args, **kwargs):
            return original_record(*args, **{**kwargs, "version": "2.1.296"})
        self.f.rows = [native_record(1, content="old prompt", cwd=self.c.meta["cwd"]),
                       native_record(2, 1, "assistant", [{"type":"text","text":"old answer"}], cwd=self.c.meta["cwd"])]
        self.f.rows[-1]["message"]["stop_reason"] = "end_turn"
        self.f.write_rows()
        self.f.reader = cc.ClaudeReader([{"id":"native", "root":str(self.f.root), "native":True}], probe_version="2.1.296")
        self.c.reader = self.f.reader
        cp = self.c.reader.native_checkpoint(str(self.f.path), SESSION)
        self.c.reader.qualify_native_source(cp, "2.1.296")
        self.f.target = self.f.current_target()
        self.c.meta["cliVersion"] = "2.1.296"
        cc.write_private(self.c.directory / "launch.json", self.c.meta)
        self.proof["binding"] = self.c._qualification_binding()
        self.proof["build"]["version"] = "2.1.296 (double)"
        # The prior owned exit must be for this same double build/version too.
        prior = self.c.directory / "prior-exit"
        prior_evidence = cc.read_private(prior / "preflight-evidence.json", cc.LAUNCH_METADATA_LIMIT)
        prior_evidence["build"] = self.proof["build"]
        cc.write_private(prior / "preflight-evidence.json", prior_evidence)
        self.proof["exitWitness"] = cc.qualification_exit(prior, self.source, self.proof["build"])
        boundary = self.c.reader.operation_checkpoint(self.f.target, str(self.f.path), SESSION)
        self.proof["boundary"] = boundary
        self.proof["gates"]["N1"]["record"].update(boundary["eligible"][0], fileEpoch=boundary["fileEpoch"])
        with patch.object(sys.modules[__name__], "record", side_effect=native_record):
            self.complete_final_proof()
        reader, c = self.production_controller()
        self.assertIsNone(reader.probe_version)
        self.assertTrue(c.state()["capabilities"]["productionQualified"])
        target = next(k for k, v in reader.handles.items() if v[0] == "target")
        self.assertIn("old prompt", reader.context(target, 1, 5120)["text"])
        foreign = self.f.root / (uid(88)+".jsonl")
        foreign.write_text(json.dumps(native_record(88, sessionId=uid(88), content="foreign unknown version"))+"\n")
        self.assertNotIn(("native", foreign), {(k[0], k[1]) for k in reader.qualified_sources})

    def test_replacement_inside_private_adoption_window_cannot_copy_epoch_or_accept_equal_bytes(self):
        final = self.complete_final_proof()
        reader, _ = self.production_controller()
        original_index = reader._index
        def replace_at_index(sid, path):
            replacement = self.f.root / "equal-byte-replacement"
            replacement.write_bytes(self.f.path.read_bytes()); replacement.replace(self.f.path)
            return original_index(sid, path)
        with patch.object(reader, "_index", side_effect=replace_at_index):
            with self.assertRaises(cc.ReaderError): reader.adopt_qualified_source(final["boundary"], "synthetic-v1")
        self.assertEqual(reader.qualified_sources, {})

    def test_private_adoption_checks_metadata_byte_prefix_and_actual_record_version(self):
        final = self.complete_final_proof()
        with self.f.path.open("a") as stream:
            stream.write(json.dumps({"type":"ai-title", "aiTitle":"qualification title", "sessionId":SESSION})+"\n")
        final["boundary"] = self.c.reader.operation_checkpoint(self.f.target, str(self.f.path), SESSION)
        cc.write_private(self.c.directory / "qualification.json", final)
        self.assertTrue(self.c._browser_qualified())
        reader, _ = self.production_controller()
        with self.assertRaises(cc.ReaderError): reader.adopt_qualified_source(final["boundary"], "2.1.296")
        # Same incarnation/logical chain/accepted records: ONLY metadata bytes changed.
        self.f.path.write_bytes(self.f.path.read_bytes().replace(b"qualification title", b"qualification TITLE"))
        _, consumer = self.production_controller()
        self.assertFalse(consumer.state()["capabilities"]["nativeInput"])

    def test_final_proof_durable_delivery_witness_must_still_be_in_actual_source(self):
        final = self.complete_final_proof()
        path = self.c._operation_path("n3-first")
        durable = cc.read_private(path, cc.OPERATION_LIMIT)
        durable["evidence"]["hash"] = "0"*64
        cc.write_private(path, durable)
        final["gates"]["N3"]["deliveries"][0]["evidence"] = self.copy(durable["evidence"])
        cc.write_private(self.c.directory / "qualification.json", final)
        _, consumer = self.production_controller()
        self.assertFalse(consumer.state()["capabilities"]["nativeInput"])

    def test_cli_n3_no_attendee_or_persistence_grant_has_zero_native_effects(self):
        from types import SimpleNamespace
        args=SimpleNamespace(resume=None,phase="N3",control_model="claude-opus-5-5",control_effort="high",persistence_consent=False)
        with patch.object(cc.sys.stdin,"isatty",return_value=True),patch.object(cc.sys.stdout,"isatty",return_value=True),patch.object(cc,"launch_managed") as launch:
            with self.assertRaises(cc.ControllerError):cc.preflight(args)
            launch.assert_not_called()
        args.persistence_consent=True
        with patch.object(cc.sys.stdin,"isatty",return_value=False),patch.object(cc,"launch_managed") as launch:
            with self.assertRaises(cc.ControllerError):cc.preflight(args)
            launch.assert_not_called()

    def test_same_coordinator_ephemeral_cockpit_routes_use_same_engine_and_restore_globals(self):
        import server
        import urllib.request
        old=(server._claude_reader,server._claude_controller,server._tools)
        self.enable_attempt()
        with cc.PreflightCoordinator(self.c,ask=lambda *_:False).cockpit() as origin:
            self.assertNotIn(origin.rsplit(":",1)[1],("9911","9899"))
            with urllib.request.urlopen(origin+"/api/claude/binding",timeout=5) as response:
                body=json.load(response)
            self.assertTrue(body["capabilities"]["nativeInput"])
            self.assertFalse(body["capabilities"]["productionQualified"])
            with urllib.request.urlopen(origin+"/sessions",timeout=5) as response:
                self.assertIn(b"sessions.js",response.read())
            self.assertIs(server._claude_controller,self.c)
            with self.assertRaises(urllib.error.HTTPError) as denied:
                urllib.request.urlopen(origin+"/oc/api/session",timeout=5)
            self.assertEqual(denied.exception.code,403)
            foreign=self.f.root/(uid(99)+".jsonl")
            foreign.write_text("PRIVATE FOREIGN HISTORY MUST NOT BE READ")
            self.assertEqual(list(self.c.reader._walk()),[("file",self.c.reader.owned_scope)])
            self.c.reader.inventory[("native",foreign)]={"session":uid(99),"sequence":0,"cwd":"unknown","title":"foreign","status":"indexing"}
            with self.assertRaises(cc.ReaderError):self.c.reader._index("native",foreign)
        self.assertEqual(old,(server._claude_reader,server._claude_controller,server._tools))
        self.assertIsNone(self.c.reader.owned_scope)

    def run_n3_double(self, continue_production=False, decline_continue=False):
        co=cc.PreflightCoordinator(self.c)
        co.evidence.update(prompts=[{"evidence":self.proof["gates"]["N1"]["record"]}],
                           workflowyPair=self.proof["gates"]["N1"]["workflowyPair"],effective=dict(self.c.effective),
                           busyRefusal="PASS; synthetic observed busy refusal",N1="PASS; synthetic native layout")
        emitted=[]
        def hook(kind,**extra):
            event=self.f.event(kind,**extra)
            with (self.c.directory/"telemetry.jsonl").open("a") as stream:stream.write(json.dumps(event)+"\n")
            self.c.observe(event)
            self.c.telemetry_offset=(self.c.directory/"telemetry.jsonl").stat().st_size
            emitted.append(event)
        count=0
        def ask(instruction,assertion):
            nonlocal count
            if assertion.startswith("CONTINUE "):
                import server
                self.assertIsNot(server._claude_controller, self.c, "isolated listener must close BEFORE final retention wait")
                self.assertEqual(self.c.ownership, "released")
                self.assertIsNone(self.c.browser_arm)
            if assertion.startswith("COCKPIT "):
                self.assertEqual(self.c.qualification_attempt["scope"], "isolated-N3-attempt")
            if assertion.startswith("CONTINUE ") and decline_continue:
                return False
            if assertion.startswith("MODAL "):
                hook("Notification")
            elif assertion.startswith("BOUNDARY "):
                answer=record(3,2,"assistant",[{"type":"text","text":"modal closed answer"}],cwd=self.c.meta["cwd"])
                answer["message"]["stop_reason"]="end_turn"
                self.f.rows.append(answer)
                with self.f.path.open("a") as stream:stream.write(json.dumps(answer)+"\n")
                hook("Stop",lastAssistantHash=hashlib.sha256(b"modal closed answer").hexdigest())
            elif assertion.startswith("OBSERVE SEND "):
                number=4 if count==0 else 6
                self.complete_send(number,"browser-"+str(count));count+=1
            elif assertion.startswith("OBSERVE MODEL ") or assertion.startswith("OBSERVE EFFORT "):
                kind="model" if "MODEL" in assertion else "effort"
                value="claude-opus-5-5" if kind=="model" else "high"
                request=self.f.arm(kind=kind,value=value,operation_id="browser-"+kind)
                self.assertEqual(self.c.browser_request("control",request)["status"],"pending")
                hook("PostModelSwitch" if kind=="model" else "statusLine",model="claude-opus-5-5",effort="xhigh" if kind=="model" else "high")
            return True  # ONLY this fixture's explicit synthetic attendee
        co.ask=ask
        self.c.own(attended=True)
        def exit_double():
            self.assertTrue(self.c._browser_qualified())
            self.c._invalidate("synthetic owned exit","dead")
            co.evidence["noShellExit"]="PASS; synthetic owned exit, NOT native"
        co.exit_proof=exit_double
        # This legacy fixture deliberately uses a non-semver synthetic layout;
        # build publication is exercised with real-shaped semver doubles separately.
        from contextlib import nullcontext
        publication = patch.object(cc, "publish_build_qualification") if self.c.meta["cliVersion"] == "synthetic-v1" else nullcontext()
        with publication:
            result=co.run_n3(self.source,self.proof["build"],self.c.checkpoint(),"claude-opus-5-5","high",self.proof["exitWitness"],
                             continue_production=continue_production)
        self.assertTrue(result["N3"].startswith("PASS;"))
        self.assertEqual(len(result["qualification"]["gates"]["N3"]["deliveries"]),2)
        self.assertEqual(len(result["defaultEffects"]),2)
        self.assertEqual(self.c._browser_qualified(), continue_production)
        self.assertIsNone(self.c.qualification_attempt)
        self.assertEqual(sum("paste-buffer" in argv for argv,_ in self.f.commands),4)
        return result

    def test_full_n3_coordinator_real_reader_engine_proofs_with_explicit_native_and_cockpit_doubles(self):
        self.run_n3_double()

    def test_n3_explicit_continuation_retains_only_same_live_generation_released_disarmed(self):
        result = self.run_n3_double(continue_production=True)
        self.assertTrue(result["productionContinuation"])
        self.assertEqual(result["qualification"]["boundary"]["sourceWitness"]["offset"], self.f.path.stat().st_size)
        self.assertEqual(result["qualification"]["boundary"]["count"], len(self.f.rows))
        self.assertEqual(self.c.ownership, "released")
        self.assertIsNone(self.c.browser_arm)
        reader, consumer = self.production_controller()
        self.assertTrue(consumer.state()["capabilities"]["productionQualified"])
        self.assertNotEqual(next(iter(reader.files.values())).epoch, result["qualification"]["boundary"]["fileEpoch"])
        self.f.observed["dead"] = True
        self.assertFalse(consumer.state()["capabilities"]["nativeInput"])

    def test_n3_declined_continuation_revokes_proof_without_repeating_any_operation(self):
        with self.assertRaises(cc.ControllerError):
            self.run_n3_double(continue_production=True, decline_continue=True)
        self.assertFalse((self.c.directory / "qualification.json").exists())
        self.assertIsNone(self.c.qualification_attempt)
        self.assertIsNone(self.c.browser_arm)
        self.assertEqual(self.c.ownership, "released")
        self.assertEqual(sum("paste-buffer" in argv for argv, _ in self.f.commands), 4)

    def test_continuation_flag_without_n3_consent_or_attendee_has_zero_native_effects(self):
        args = Namespace(resume=None, attended=True, allow_inference=True, phase="N1-N2", continue_production=True)
        with patch.object(cc.sys.stdin, "isatty", return_value=True), patch.object(cc.sys.stdout, "isatty", return_value=True), \
                patch.object(cc, "launch_managed") as launch:
            with self.assertRaises(cc.ControllerError): cc.preflight(args)
            launch.assert_not_called()

    def test_n3_absent_modal_or_consent_never_exposes_cockpit_or_retries(self):
        self.c.own(attended=True)
        co=cc.PreflightCoordinator(self.c,ask=lambda *_:False)
        co.evidence["busyRefusal"]="PASS; synthetic observed busy"
        with patch.object(co,"cockpit") as cockpit:
            with self.assertRaises(cc.ControllerError):
                co.run_n3(self.source,self.proof["build"],self.c.checkpoint(),"claude-opus-5-5","high",self.proof["exitWitness"])
            cockpit.assert_not_called()
        self.assertEqual(self.f.commands,[])
        self.assertIsNone(self.c.qualification_attempt)

    def test_build_receipt_covers_only_native_facing_code(self):
        # Pane UI/server, harness, extension and Manager prompt edits must not demand re-qualification.
        self.assertEqual(cc.QUALIFICATION_FILES,("transcription-pane/claude_controller.py","transcription-pane/claude_reader.py"))
        self.assertEqual(cc.QUALIFICATION_SECONDARY,())

    def test_qualification_source_checks_real_committed_blobs_not_only_head(self):
        self.source_patch.stop()
        self.source_patch=patch.object(cc,"qualification_source",wraps=cc.qualification_source)
        self.source_mock=self.source_patch.start()
        repo=self.c.directory/"source-repo";repo.mkdir()
        secondary=self.c.directory/"runtime-repo";secondary.mkdir()
        for root,paths in ((repo,cc.QUALIFICATION_FILES),(secondary,cc.QUALIFICATION_SECONDARY)):
            if not paths:continue
            for path in paths:
                file=root/path;file.parent.mkdir(parents=True,exist_ok=True);file.write_text("offline source "+path)
            subprocess.run(["git","init","-q",str(root)],check=True,timeout=10)
            subprocess.run(["git","-C",str(root),"add","."],check=True,timeout=10)
            subprocess.run(["git","-C",str(root),"-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","offline source"],check=True,timeout=10)
        with patch.object(cc,"COMPANION",repo),patch.object(cc,"SECONDARY",secondary):
            witness=cc.qualification_source()
            self.assertEqual(cc.qualification_source(witness),witness)
            (repo/cc.QUALIFICATION_FILES[0]).write_text("dirty replacement")
            with self.assertRaises(cc.ControllerError):cc.qualification_source()
            with self.assertRaises(cc.ControllerError):cc.qualification_source(witness)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        trusted = patch.object(cc, "claude_trusts", return_value=True)  # temp cwd; trust tested separately
        trusted.start(); self.addCleanup(trusted.stop)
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
                          "writableClients": False, "bracketed": True, "paneMode": False,
                          "cwd": self.meta["cwd"], "executable": str(cc.CLAUDE.resolve()), "execNative": self.meta["native"], "execExecutable": str(cc.CLAUDE.resolve())}
        (self.directory / "telemetry.jsonl").touch(mode=0o600)
        self.cp = {"session": SESSION, "transcript": str(Path(self.meta["root"]) / (SESSION + ".jsonl")),
                   "fileEpoch": "epoch", "count": 2, "chainHash": "prefix", "calls": [], "lastActivityPosition": 1, "cwd": self.meta["cwd"],
                   "prose": [{"uuid": "old-user", "hash": "record-hash", "offset": 0, "position": 0,
                              "kind": "user", "text": "old prompt", "textHash": hashlib.sha256(b"old prompt").hexdigest(), "endTurn": False},
                             {"uuid": "old-assistant", "hash": "record-hash", "offset": 100, "position": 1,
                              "kind": "assistant", "text": "old answer", "textHash": hashlib.sha256(b"old answer").hexdigest(), "endTurn": True}]}
        self.reader = unittest.mock.Mock()
        self.reader.native_checkpoint.side_effect = lambda *a: self.cp
        self.commands = []
        self.callback = None

        def run(argv, data=None):
            self.commands.append((argv, data))
            if self.callback:
                self.callback(argv)
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        self.run = run
        self.controller = cc.ClaudeController(self.directory, run=run, probe=lambda: self.observed, reader=self.reader,
                                             journal_root=self.directory / "journal")
        self.controller.observe(self.event(1, "SessionStart"))
        self.controller.turn = {"hash": self.cp["prose"][0]["textHash"], "sequence": 1, "entryAt": 100, "minimumPosition": 0}
        self.controller.observe(self.event(2, "Stop"))

    def tearDown(self):
        self.temp.cleanup()

    def event(self, sequence, kind="Stop", **extra):
        return {"sequence": sequence, "kind": kind, "generation": self.meta["generation"],
                "entryAt": sequence * 100, "cwd": self.meta["cwd"],
                "lastAssistantHash": hashlib.sha256(b"old answer").hexdigest(),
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
            self.controller.pending_stop = None  # a real new activity hook clears its prior Stop witness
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

    def rejected(self, prompt="write it", marker=4, minimum=None):
        """A typed prompt, its dialog, then the human's No: no Stop hook ever arrives."""
        prompt_hash = hashlib.sha256(prompt.encode()).hexdigest()
        self.controller.observe(self.event(3, "UserPromptSubmit", promptHash=prompt_hash))
        self.controller.turn["minimumPosition"] = minimum
        self.cp = {**self.cp, "count": 4, "lastActivityPosition": 3, "interrupt": None,
                   "prose": self.cp["prose"] + [{"uuid": "new-user", "hash": "h", "offset": 200, "position": 2, "kind": "user",
                                                 "text": prompt, "textHash": prompt_hash, "endTurn": False}]}
        self.controller.observe(self.event(4, "PermissionRequest"))
        self.assertEqual(self.controller.activity, "permission")
        self.cp = {**self.cp, "count": 7, "interrupt": {"callPosition": 3, "resultPosition": 4, "markerPosition": marker,
                                                       "endPosition": 6, "callId": "w", "callUuid": "c", "endUuid": "e"}}

    def test_rejected_tool_call_ends_turn_without_stop(self):
        self.rejected()
        before = self.controller.revision
        self.assertEqual(self.controller.state()["activity"], "idle-candidate")
        self.assertGreater(self.controller.revision, before)
        self.assertIsNone(self.controller.blocked_position)
        # Still only a candidate: input needs a fresh attended Arm.
        with self.assertRaises(cc.ControllerError):
            self.controller.transport("hello")

    def test_rejection_proof_must_belong_to_current_turn_and_dialog(self):
        for number, case in enumerate(("no-interrupt", "older-than-dialog", "other-prompt", "not-last", "answered")):
            with self.subTest(case=case):
                if number:
                    self.tearDown()
                    self.setUp()
                self.rejected(marker=1 if case == "older-than-dialog" else 4)
                if case == "no-interrupt":
                    self.cp["interrupt"] = None
                elif case == "other-prompt":
                    self.controller.turn["hash"] = "0" * 64
                elif case == "not-last":
                    self.cp["count"] = 8
                elif case == "answered":
                    self.cp["prose"] = self.cp["prose"] + [{"uuid": "a", "hash": "h", "offset": 300, "position": 5,
                        "kind": "assistant", "text": "done", "textHash": "x", "endTurn": True}]
                self.assertEqual(self.controller.state()["activity"], "permission")

    def typed_turn(self, prompt_position=2):
        """A prompt typed in the terminal (no Send boundary), answered, then its Stop hook."""
        typed, answer = hashlib.sha256(b"typed").hexdigest(), hashlib.sha256(b"answer").hexdigest()
        self.controller.observe(self.event(3, "UserPromptSubmit", promptHash=typed))
        self.cp = {**self.cp, "count": 4, "lastActivityPosition": 3,
                   "prose": self.cp["prose"] + [
                       {"uuid": "typed", "hash": "h", "offset": 200, "position": prompt_position, "kind": "user",
                        "text": "typed", "textHash": typed, "endTurn": False},
                       {"uuid": "answer", "hash": "h", "offset": 300, "position": 3, "kind": "assistant",
                        "text": "answer", "textHash": answer, "endTurn": True}]}
        self.controller.observe(self.event(4, "Stop", lastAssistantHash=answer))
        return self.controller.state()["activity"]

    def test_arm_survives_a_hook_landing_during_its_own_refresh(self):
        """Run 9: a statusLine right after Stop landed between arm's two reads and failed the guard."""
        self.controller.own(attended=True)
        original, landed = self.controller.refresh, []
        def refresh():
            if not landed and sys._getframe(1).f_code.co_name == "_guard":  # the read the guard compares against
                landed.append(self.controller.observe(self.event(3, "statusLine", model="claude-opus-5-5", effort="xhigh")))
            original()
        self.controller.refresh = refresh
        self.assertTrue(self.controller.arm("hello", attended=True, normal_empty_prompt=True))
        self.assertEqual(landed, [True])

    def test_browser_send_stop_correlates_despite_trailing_system_records(self):
        prompt, answer = hashlib.sha256(b"browser prompt").hexdigest(), hashlib.sha256(b"browser answer").hexdigest()
        self.controller.observe(self.event(3, "UserPromptSubmit", promptHash=prompt))
        self.controller.turn.update(minimumPosition=2, browserTarget="target", browserBoundary={})
        self.reader.operation_checkpoint.return_value = {
            "count": 6, "lastActivityPosition": 3,  # positions 4 and 5: stop_hook_summary, turn_duration
            "eligible": [{"position": 2, "textHash": prompt}], "assistants": [{"position": 3, "textHash": answer, "endTurn": True}]}
        self.controller.observe(self.event(4, "Stop", lastAssistantHash=answer))
        self.assertEqual(self.controller.activity, "idle-candidate")
        self.assertEqual(self.controller.settled_position, 4)

    def test_typed_terminal_turn_returns_to_idle(self):
        self.assertEqual(self.controller.settled_position, 2)  # setUp's correlated Stop ended at position 1
        self.assertEqual(self.typed_turn(), "idle-candidate")
        self.assertEqual(self.controller.turn["minimumPosition"], 2)
        self.assertEqual(self.controller.settled_position, 4)

    def test_typed_turn_never_binds_a_prompt_older_than_the_last_turn_end(self):
        self.assertNotEqual(self.typed_turn(prompt_position=1), "idle-candidate")

    def test_typed_turn_without_any_proven_turn_end_stays_blocked(self):
        self.controller.settled_position = None
        self.assertNotEqual(self.typed_turn(), "idle-candidate")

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
        recovered = cc.ClaudeController(self.directory, run=self.run, probe=lambda: self.observed, journal_root=self.directory / "journal")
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
            "cwd": self.meta["cwd"], "transcript_path": str(Path(self.meta["root"]) / (SESSION + ".jsonl")), "prompt": prompt}).encode())
        raw = (self.directory / "telemetry.jsonl").read_bytes()
        self.assertNotIn(prompt.encode(), raw)
        self.assertIn(b"promptHash", raw)
        self.assertLessEqual(len(raw), cc.HOOK_EVENT)
        self.assertEqual((self.directory / "telemetry.jsonl").stat().st_mode & 0o077, 0)
        cc.emit_telemetry(self.directory, "Stop", b"x" * (cc.HOOK_INPUT + 1))
        self.assertIn(b'"status": "unknown"', (self.directory / "telemetry.jsonl").read_bytes())

    def test_notification_type_recorded_and_idle_reminder_never_blocks(self):
        base = {"session_id": SESSION, "cwd": self.meta["cwd"], "transcript_path": str(Path(self.meta["root"]) / (SESSION + ".jsonl"))}
        for note, kept in (("idle_prompt", "idle_prompt"), ("permission_prompt", "permission_prompt"), ("Bad Type", None), (None, None)):
            cc.emit_telemetry(self.directory, "Notification", json.dumps({**base, "notification_type": note}).encode())
            event = json.loads((self.directory / "telemetry.jsonl").read_bytes().splitlines()[-1])
            self.assertEqual(event.get("notificationType"), kept)
            self.assertNotIn("status", event)
        self.assertEqual(self.controller.activity, "idle-candidate")
        self.controller.observe(self.event(3, "Notification", notificationType="idle_prompt"))
        self.assertEqual(self.controller.activity, "idle-candidate")
        self.assertIsNone(self.controller.blocked_position)
        for sequence, extra in ((4, {"notificationType": "permission_prompt"}), (5, {})):
            self.controller.activity, self.controller.blocked_position = "idle-candidate", None
            self.controller.observe(self.event(sequence, "Notification", **extra))
            self.assertEqual(self.controller.activity, "unknown")
            self.assertIsNotNone(self.controller.blocked_position)

    def test_hook_exact_input_boundary_and_duplicate_metadata_fail_closed(self):
        value = {"session_id": SESSION, "cwd": self.meta["cwd"],
                 "transcript_path": str(Path(self.meta["root"]) / (SESSION + ".jsonl")), "prompt": ""}
        framing = len(json.dumps(value).encode())
        value["prompt"] = "x" * (cc.HOOK_INPUT - framing)
        raw = json.dumps(value).encode()
        self.assertEqual(len(raw), 4 * 1024 * 1024)
        cc.emit_telemetry(self.directory, "UserPromptSubmit", raw)
        events = (self.directory / "telemetry.jsonl").read_bytes().splitlines()
        event = json.loads(events[-1])
        self.assertNotIn("status", event)
        self.assertEqual(event["promptHash"], hashlib.sha256(value["prompt"].encode()).hexdigest())
        self.assertLessEqual(len(events[-1]) + 1, cc.HOOK_EVENT)
        cc.emit_telemetry(self.directory, "UserPromptSubmit", raw + b" ")
        valid = {**value, "prompt": "small"}
        duplicate = json.dumps(valid).replace('"session_id":', '"session_id":"wrong","session_id":').encode()
        cc.emit_telemetry(self.directory, "SessionStart", duplicate)
        events = [json.loads(line) for line in (self.directory / "telemetry.jsonl").read_bytes().splitlines()]
        self.assertEqual([e.get("status") for e in events[-2:]], ["unknown", "unknown"])
        self.assertNotIn(value["prompt"].encode(), (self.directory / "telemetry.jsonl").read_bytes())

    def test_nonobject_or_duplicate_stream_event_invalidates_without_crash(self):
        for raw in (b'[]\n', b'{"sequence":3,"sequence":4}\n'):
            with self.subTest(raw=raw):
                self.controller.binding = "valid"
                self.controller.telemetry_offset = 0
                self.controller.telemetry_signature = None
                (self.directory / "telemetry.jsonl").write_bytes(raw)
                try:
                    self.controller.refresh()
                except AttributeError:
                    self.fail("nonobject telemetry must invalidate, not crash the controller")
                self.assertEqual(self.controller.binding, "invalid")
                self.assertIsNone(self.controller.arm_state)

    def test_prose_exact_transport_bound_and_over_limit_before_effects(self):
        text = "🌈" * (cc.HOOK_INPUT // 4)
        self.assertEqual(len(cc.prose_bytes(text)), 4 * 1024 * 1024)
        with self.assertRaises(cc.ControllerError):
            self.controller.transport(text + "x")
        self.assertEqual(self.commands, [])

    def test_native_exec_is_execve_no_shell_fallback(self):
        meta = {**self.meta, "argv": [str(cc.CLAUDE), "--session-id", SESSION]}
        cc.write_private(self.directory / "launch.json", meta)
        cc.write_private(self.directory / "pipe.json", {"generation": meta["generation"]})
        original = Path.cwd()
        try:
            with patch.object(cc.os, "execve", side_effect=OSError("native exited")) as execute, \
                    patch.object(cc.subprocess, "run") as fallback:
                with self.assertRaises(OSError):
                    cc.native_exec(self.directory)
                self.assertEqual(execute.call_args.args[0], str(cc.CLAUDE))
                self.assertEqual(execute.call_args.args[1], meta["argv"])
                fallback.assert_not_called()
        finally:
            os.chdir(original)

    def test_fixed_run_uses_only_argv_stdin_shell_false_and_bounded_timeout(self):
        argv = ['tmux','-S','private-fixture','load-buffer','-b','owned','-']
        prose = "🌈\n\n'$`; literal tail".encode()
        with patch.object(cc.subprocess,'run',return_value=subprocess.CompletedProcess(argv,0,b'',b'')) as run:
            cc.fixed_run(argv,data=prose)
        run.assert_called_once_with(argv,input=prose,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                    check=True,shell=False,timeout=10)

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
                out = b'{"loggedIn":true,"authMethod":"claude.ai","apiProvider":"firstParty","subscriptionType":"max"}'
            elif "--help" in argv:
                out = b'--append-system-prompt <prompt>'
            elif "--version" in argv:
                out = b'2.1.296 (Claude Code)'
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
                 patch.object(cc, "process_identity", side_effect=[(555, "supervisor"), (123, "native"), (124, "server"), None, (124, "server")]):
            try:
                cc.launch_managed(args)
            except cc.ControllerError:
                self.fail("actual claude.ai/firstParty/Max login must not be rejected by our launcher")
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

    def test_launch_rejects_api_cloud_and_invalid_auth_before_private_effects(self):
        good = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "subscriptionType": "max"}
        args = Namespace(attended=True, allow_inference=True, effort="xhigh", permission="default",
                         model="claude-opus-5-5", run_name="auth-test", resume=None,
                         state_dir=str(self.directory / "auth-launch"), cwd=str(self.directory), root=str(self.directory / "projects"))
        bad = [None, [], {**good, "loggedIn": "true"}, {**good, "loggedIn": False},
               {**good, "authMethod": "apiKey"}, {**good, "authMethod": "console"},
               {**good, "apiProvider": "bedrock"}, {**good, "apiProvider": "vertex"},
               {**good, "apiProvider": None}, {"loggedIn": True, "authMethod": "oauth"}]
        for auth in bad:
            with self.subTest(auth=auth), patch.object(cc, "fixed_run", return_value=subprocess.CompletedProcess([], 0, json.dumps(auth).encode(), b"")) as run, \
                    patch.object(cc, "TOKEN_FILE") as token, patch.object(cc.urllib.request, "urlopen") as network:
                with self.assertRaises(cc.ControllerError):
                    cc.launch_managed(args)
                self.assertEqual(run.call_count, 1)
                token.read_text.assert_not_called()
                network.assert_not_called()
                self.assertFalse(Path(args.state_dir).exists())

    def test_foreground_continuation_keeps_writer_and_private_run_until_same_native_exit(self):
        for retention, qualified in ((False, True), (True, True), (True, False)):
            with self.subTest(retention=retention, qualified=qualified):
                calls = []
                def run(argv, **kwargs):
                    calls.append(argv)
                    out = (b'{"loggedIn":true,"authMethod":"claude.ai","apiProvider":"firstParty"}' if "auth" in argv else
                           b'--append-system-prompt <prompt>' if "--help" in argv else
                           b'2.1.296 (Claude Code)' if "--version" in argv else
                           b'%9\t123\t124\n' if "new-session" in argv else b'')
                    return subprocess.CompletedProcess(argv, 0, out, b'')
                directory = self.directory / ("continuation-" + str(retention) + str(qualified))
                args = Namespace(attended=True, allow_inference=True, effort="xhigh", permission="default",
                    model="claude-opus-5-5", run_name="continuation-test", resume=None, continue_production=retention,
                    state_dir=str(directory), cwd=str(self.directory), root=str(self.directory / "projects"))
                token = unittest.mock.Mock(); token.read_text.return_value = "FAKE_TEST_TOKEN"
                controller = unittest.mock.Mock(); controller.qualification_attempt = None
                controller._browser_qualified.return_value = qualified
                def coordinator(c):
                    self.assertIs(c, controller)
                    self.assertFalse(any("kill-server" in a for a in calls))
                    return {"productionContinuation": True}
                def waiting(_):
                    self.assertTrue((directory / "mcp.json").exists())
                    self.assertFalse(any("kill-server" in a for a in calls))
                    meta = cc.read_private(directory / "launch.json", cc.LAUNCH_METADATA_LIMIT)
                    with self.assertRaises(cc.ControllerError): cc.WriterLock(meta["root"], meta["session"])
                identities = [(555, "supervisor"), (123, "native"), (124, "server")]
                identities += [(123, "native"), None] if retention and qualified else []
                identities += [(124, "server")]
                with patch.object(cc, "fixed_run", run), patch.object(cc, "TOKEN_FILE", token), \
                        patch.object(cc.urllib.request, "urlopen"), patch.object(cc, "ClaudeController", return_value=controller), \
                        patch.object(cc, "process_identity", side_effect=identities), patch.object(cc.time, "sleep", side_effect=waiting) as sleep, \
                        patch.object(cc, "publish_production_run"):
                    if retention and not qualified:
                        with self.assertRaises(cc.ControllerError): cc.launch_managed(args, coordinator=coordinator)
                    else:
                        self.assertEqual(cc.launch_managed(args, coordinator=coordinator), {"productionContinuation":True})
                    self.assertEqual(sleep.call_count, 1 if retention and qualified else 0)
                self.assertEqual(sum("kill-server" in a for a in calls), 1)
                self.assertFalse((directory / "mcp.json").exists())
                meta = cc.read_private(directory / "launch.json", cc.LAUNCH_METADATA_LIMIT)
                writer = cc.WriterLock(meta["root"], meta["session"]); writer.close()

    def append_native_user(self, text, position=2):
        self.cp = {**self.cp, "count": position + 1, "lastActivityPosition": position, "chainHash": "new-prefix", "prose": [*self.cp["prose"],
            {"kind": "user", "text": text, "textHash": hashlib.sha256(text.encode()).hexdigest(),
             "position": position, "uuid": "new-user", "hash": "new-record-hash", "offset": 200, "endTurn": False}]}

    def test_same_generation_late_stop_cannot_idle_identical_new_prompt(self):
        text = self.armed("old prompt")
        self.controller.transport(text)
        self.controller.observe(self.event(3, "UserPromptSubmit", promptHash=hashlib.sha256(text.encode()).hexdigest()))
        # Old Stop starts AFTER the new submit and gets a fresh helper sequence.
        # Old identical human prose / old end-turn are not a NEW current turn.
        self.assertFalse(self.controller.observe(self.event(4, "Stop")))
        self.assertEqual(self.controller.activity, "busy")
        self.assertIsNone(self.controller.arm_state)

    def test_stop_record_lag_resolves_only_its_original_turn(self):
        text = self.armed("new prompt")
        self.controller.transport(text)
        self.controller.observe(self.event(3, "UserPromptSubmit", promptHash=hashlib.sha256(text.encode()).hexdigest()))
        answer_hash = hashlib.sha256(b"new answer").hexdigest()
        self.assertFalse(self.controller.observe(self.event(4, "Stop", lastAssistantHash=answer_hash)))
        self.append_native_user(text)
        self.cp["prose"].append({"kind": "assistant", "textHash": answer_hash, "endTurn": True, "position": 3})
        self.cp["lastActivityPosition"] = 3
        self.controller.state()
        self.assertEqual(self.controller.activity, "idle-candidate")
        self.controller.observe(self.event(5, "PermissionRequest"))
        self.controller.state()
        self.assertEqual(self.controller.activity, "permission")

    def test_overlapping_helper_invocation_and_sequence_gap_fail_closed(self):
        self.assertFalse(self.controller.observe(self.event(3, "Stop", entryAt=150)))
        self.assertEqual(self.controller.binding, "invalid")
        self.assertIsNone(self.controller.arm_state)

    def test_missing_sequence_cannot_restore_binding(self):
        self.assertFalse(self.controller.observe(self.event(4, "SessionStart")))
        self.assertEqual(self.controller.binding, "invalid")
        self.assertFalse(self.controller.observe(self.event(3, "SessionStart")))
        self.assertEqual(self.controller.binding, "invalid")

    def test_missing_truncated_and_replaced_telemetry_fail_closed(self):
        self.controller.state()
        path = self.directory / "telemetry.jsonl"
        path.unlink()
        self.controller.state()
        self.assertEqual(self.controller.binding, "invalid")

    def test_actual_cwd_executable_exec_and_pane_mode_corroboration(self):
        for key, value in (("cwd", "/other"), ("executable", "/bin/bash"), ("execNative", [123, "reused"])):
            with self.subTest(key=key):
                old = self.observed[key]
                self.observed[key] = value
                self.assertFalse(self.controller._same_process(self.observed))
                self.observed[key] = old
        self.armed()
        self.observed["paneMode"] = True
        with self.assertRaises(cc.ControllerError):
            self.controller.transport("literal 🌈\n\n`$; quotes 'tail'")
        self.assertFalse(any("paste-buffer" in a for a, _ in self.commands))

    def test_shared_authority_release_prevents_stale_instance_paste(self):
        text = self.armed()
        other = cc.ClaudeController(self.directory, run=self.run, probe=lambda: self.observed, reader=self.reader,
                                   journal_root=self.directory / "journal")
        other.release()
        with self.assertRaises(cc.ControllerError):
            self.controller.transport(text)
        self.assertFalse(any("paste-buffer" in a for a, _ in self.commands))

    def test_shared_authority_serializes_real_second_process(self):
        text = self.armed()
        script = ("import sys; sys.path.insert(0,sys.argv[1]); from claude_controller import *; "
                  "ClaudeController(sys.argv[2]).release()")
        def callback(argv):
            if "load-buffer" in argv:
                process = subprocess.run([sys.executable, "-c", script, str(Path(cc.__file__).parent), str(self.directory)],
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
                self.assertNotEqual(process.returncode, 0)
                self.assertIn(b"another managed operation", process.stderr)
        self.callback = callback
        self.controller.transport(text)
        self.assertEqual(sum("paste-buffer" in a for a, _ in self.commands), 1)
        subprocess.run([sys.executable, "-c", script, str(Path(cc.__file__).parent), str(self.directory)],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        self.assertEqual(self.controller.state()["ownership"], "released")

    def test_second_instance_cannot_duplicate_possible_input(self):
        text = self.armed()
        self.controller.transport(text)
        other = cc.ClaudeController(self.directory, run=self.run, probe=lambda: self.observed, reader=self.reader,
                                   journal_root=self.directory / "journal")
        with self.assertRaises(cc.ControllerError):
            other.transport(text)
        self.assertEqual(sum("paste-buffer" in a for a, _ in self.commands), 1)

    def test_new_full_record_and_newer_prompt_hook_required_for_confirmation(self):
        text = self.armed()
        sent = self.controller.transport(text)
        self.append_native_user(text)
        self.assertEqual(self.controller.confirm_preflight(sent["operation"], text)["delivery"], "pending")
        self.controller.observe(self.event(3, "UserPromptSubmit", promptHash=hashlib.sha256(text.encode()).hexdigest()))
        receipt = self.controller.confirm_preflight(sent["operation"], text)
        self.assertEqual(receipt["delivery"], "confirmed")
        self.assertEqual(receipt["evidence"]["uuid"], "new-user")
        self.assertEqual(sum("paste-buffer" in a for a, _ in self.commands), 1)

    def test_old_identical_wrong_full_text_and_multiple_new_users_do_not_confirm(self):
        text = self.armed("old prompt")
        sent = self.controller.transport(text)
        self.controller.observe(self.event(3, "UserPromptSubmit", promptHash=hashlib.sha256(text.encode()).hexdigest()))
        self.assertEqual(self.controller.confirm_preflight(sent["operation"], text)["delivery"], "pending")
        self.append_native_user(text + " suffix")
        self.assertEqual(self.controller.confirm_preflight(sent["operation"], text)["delivery"], "pending")
        self.append_native_user(text, 3)
        self.assertEqual(self.controller.confirm_preflight(sent["operation"], text)["delivery"], "pending")

    def test_file_epoch_or_boundary_change_after_paste_is_uncertain(self):
        text = self.armed()
        sent = self.controller.transport(text)
        self.reader.native_checkpoint.side_effect = cc.ReaderError(409, "stale-epoch", "changed")
        self.assertEqual(self.controller.confirm_preflight(sent["operation"], text)["delivery"], "uncertain")
        self.assertEqual(sum("paste-buffer" in a for a, _ in self.commands), 1)

    def test_append_between_load_and_paste_blocks_and_retains_original(self):
        text = self.armed()
        self.callback = lambda argv: self.append_native_user("intervening prompt") if "load-buffer" in argv else None
        with self.assertRaises(cc.ControllerError):
            self.controller.transport(text)
        self.assertEqual(self.controller.delivery, "not-sent")
        self.assertFalse(any("paste-buffer" in a for a, _ in self.commands))

    def test_preflight_actual_attendance_and_cost_bounds(self):
        p = cc.PreflightCoordinator(self.controller, ask=lambda *a: True)
        p.wait = lambda predicate: {"evidence": {}}  # a restored missing guard fails promptly, never waits 90s
        for text in ("x" * 2049 + "128 tokens", "missing response bound"):
            with self.assertRaises(cc.ControllerError):
                p.send_probe(text)
        p.prompts = 3
        with self.assertRaises(cc.ControllerError):
            p.send_probe("small reply in at most 128 tokens")
        with patch.object(cc.sys.stdin, "isatty", return_value=False), patch.object(cc, "launch_managed") as launch:
            with self.assertRaises(cc.ControllerError):
                cc.preflight(Namespace(resume=None))
            launch.assert_not_called()
        self.assertEqual(self.commands, [])

    def test_preflight_owner_refusal_never_types(self):
        p = cc.PreflightCoordinator(self.controller, ask=lambda *a: False)
        with self.assertRaises(cc.ControllerError):
            p.send_probe("small reply in at most 128 tokens")
        self.assertEqual(p.prompts, 0)
        self.assertEqual(self.commands, [])

    def test_native_workflowy_probe_requires_exact_family_envelope_and_result(self):
        good = {"name": "mcp__workflowy__system", "verb": "ping", "emptyParams": True,
                "status": "stored", "resultUuid": "unique-result"}
        self.assertEqual(cc.PreflightCoordinator.workflowy_probe({"calls": [good]}), [good])
        for key, bad in (("name", "mcp__workflowy__workflowy_system"), ("name", "workflowy_system"),
                         ("name", "mcp__workflowy__node"), ("verb", "config.get"),
                         ("emptyParams", False), ("status", "error"), ("status", "ambiguous"), ("resultUuid", None)):
            with self.subTest(key=key, bad=bad), self.assertRaises(cc.ControllerError):
                cc.PreflightCoordinator.workflowy_probe({"calls": [{**good, key: bad}]})

    def test_observed_effective_snapshot_is_not_retroactively_changed(self):
        before = self.controller.state()
        original = dict(before["effective"])
        self.controller.observe(self.event(3, "statusLine", model="claude-opus-5-5", effort="high"))
        self.assertEqual(before["effective"], original)
        self.assertEqual(self.controller.state()["effective"]["effort"], "high")

    def test_status_effective_missing_or_malformed_cannot_acknowledge_prior_value(self):
        self.controller.observe(self.event(3, "statusLine", model="claude-opus-5-5", effort="high"))
        before = self.controller.state()["effective"]
        self.controller.observe(self.event(4, "statusLine", model="claude-opus-5-5"))
        self.assertIsNone(self.controller.state()["effective"]["effort"])
        self.assertEqual(before["effort"], "high")
        self.assertFalse(self.controller.observe(self.event(5, "statusLine", effort={"level": "high"})))
        self.assertEqual(self.controller.binding, "invalid")
        with self.assertRaises(cc.ControllerError):
            self.armed("must not type")

    def test_stream_exact_32kib_and_overflow_never_restores(self):
        event = self.event(3, "statusLine", model="claude-opus-5-5", effort="high")
        raw = json.dumps({**event, "padding": ""}, separators=(",", ":")).encode() + b"\n"
        exact = raw.replace(b'"padding":""', b'"padding":"' + b"x" * (cc.HOOK_EVENT - len(raw)) + b'"')
        self.assertEqual(len(exact), cc.HOOK_EVENT)
        path = self.directory / "telemetry.jsonl"
        path.write_bytes(exact)
        self.assertEqual(self.controller.state()["effective"]["effort"], "high")
        with path.open("ab") as out:
            overflow = json.dumps({**self.event(4, "statusLine"), "padding": "x" * cc.HOOK_EVENT}).encode() + b"\n"
            out.write(overflow)
        self.assertEqual(self.controller.state()["binding"], "invalid")
        # Fresh authority is needed: a later complete event cannot resurrect invalidity.
        path.write_bytes(exact)
        self.assertEqual(self.controller.state()["binding"], "invalid")
        self.assertFalse(any("paste-buffer" in a for a, _ in self.commands))

    def test_stream_100_event_work_bound_blocks_until_continuation(self):
        (self.directory / "authority.json").unlink(missing_ok=True)
        path = self.directory / "telemetry.jsonl"
        path.write_text("".join(json.dumps(self.event(n, "SessionStart" if n == 1 else "statusLine")) + "\n" for n in range(1, 102)))
        fresh = cc.ClaudeController(self.directory, run=self.run, probe=lambda: self.observed, reader=self.reader,
                                   journal_root=self.directory / "journal")
        state = fresh.state()
        self.assertEqual(state["evidenceSequence"], 100)
        self.assertEqual(state["activity"], "unknown")
        self.assertEqual(state["arm"], "none")
        state = fresh.state()
        self.assertEqual(state["evidenceSequence"], 101)
        self.assertEqual(state["activity"], "unknown")
        self.assertIsNone(state["effective"]["effort"])
        self.assertFalse(any("paste-buffer" in a for a, _ in self.commands))

    def test_launch_metadata_overflow_cleans_private_token_before_tmux(self):
        args = Namespace(attended=True, allow_inference=True, effort="xhigh", permission="default",
                         model="claude-opus-5-5", run_name="metadata-test", resume=None,
                         state_dir=str(self.directory / "metadata-launch"), cwd=str(self.directory), root=self.meta["root"])
        def run(argv, **kwargs):
            if "auth" in argv:
                out = b'{"loggedIn":true,"authMethod":"claude.ai","apiProvider":"firstParty"}'
            elif "--help" in argv:
                out = b'--append-system-prompt <prompt>'
            elif "--version" in argv:
                out = b'2.1.296 (Claude Code)'
            else:
                self.fail("oversize launch metadata must refuse before tmux")
            return subprocess.CompletedProcess(argv, 0, out, b'')
        with patch.object(cc, "fixed_run", side_effect=run), patch.object(cc, "TOKEN_FILE") as token, \
                patch.object(cc.urllib.request, "urlopen"), patch.object(cc, "manager_prompt", return_value="x" * cc.LAUNCH_METADATA_LIMIT):
            token.read_text.return_value = "FAKE_TEST_TOKEN"
            with self.assertRaises(cc.ControllerError):
                cc.launch_managed(args)
        self.assertFalse((Path(args.state_dir) / "mcp.json").exists())
        self.assertFalse((Path(args.state_dir) / "launch.json").exists())

    def test_native_exec_waits_for_the_output_monitor_and_refuses_without_it(self):
        with patch.object(cc.time, "monotonic", side_effect=[0, 0, 11]), patch.object(cc.time, "sleep"), \
                patch.object(cc.os, "execve") as execute:
            with self.assertRaises(cc.ControllerError):
                cc.native_exec(self.directory)
        execute.assert_not_called()

    def test_paste_mode_monitor_follows_the_last_switch_even_split_across_reads(self):
        import io
        chunks = [b"start\x1b[?2004", b"l...\x1b[?20", b"04h prompt", b" redraw only", b"\x1b[?2004l editor"]
        states = []
        class Stream:
            def read1(self, n):
                return chunks.pop(0) if chunks else b""
        real = cc.write_private
        with patch.object(cc, "write_private", side_effect=lambda path, value: (states.append(value["bracketed"]), real(path, value))):
            cc.paste_mode_monitor(self.directory, Stream())
        self.assertEqual(states, [False, True, False])
        self.assertFalse(cc.bracketed_paste_on(self.directory))
        cc.write_private(self.directory / "paste-mode.json", {"bracketed": True})
        self.assertTrue(cc.bracketed_paste_on(self.directory))
        (self.directory / "paste-mode.json").unlink()
        self.assertFalse(cc.bracketed_paste_on(self.directory), "no witness: never assume bracketed paste")

    def test_native_exec_cwd_failure_never_invokes_fallback_or_exec(self):
        cc.write_private(self.directory / "pipe.json", {"generation": self.meta["generation"]})
        with patch.object(cc.os, "chdir", side_effect=OSError("test cwd unavailable")), \
                patch.object(cc.os, "execve") as execute, patch.object(cc, "fixed_run") as fallback:
            with self.assertRaises(OSError):
                cc.native_exec(self.directory)
        execute.assert_not_called()
        fallback.assert_not_called()

    def test_hook_malformed_effective_fields_emit_unknown_metadata(self):
        for model, effort in (({"id": 3}, {"level": "high"}), ({"id": "ok"}, {"level": []}), ("ok", "invented")):
            with self.subTest(model=model, effort=effort):
                raw = json.dumps({"session_id": SESSION, "transcript_path": self.cp["transcript"],
                                  "cwd": self.meta["cwd"], "model": model, "effort": effort}).encode()
                cc.emit_telemetry(self.directory, "statusLine", raw)
                event = json.loads((self.directory / "telemetry.jsonl").read_text().splitlines()[-1])
                self.assertEqual(event.get("status"), "unknown")
                self.assertLessEqual(len(json.dumps(event).encode()) + 1, cc.HOOK_EVENT)

    def test_session_only_picker_requires_newer_effective_observation(self):
        ticks = iter(range(1000))
        p = cc.PreflightCoordinator(self.controller, clock=lambda: next(ticks), sleep=lambda t: None)
        state = {"binding": "valid", "evidenceSequence": 5,
                 "effective": {"model": self.meta["model"], "effort": "high"}}
        with patch.object(self.controller, "state", return_value=state), self.assertRaises(cc.ControllerError):
            p.observe_picker("high", 5)
        with patch.object(self.controller, "state", return_value={**state, "evidenceSequence": 6}):
            self.assertEqual(p.observe_picker("high", 5)["effective"]["effort"], "high")
        self.assertEqual(self.commands, [])

    def test_probe_uses_actual_proc_socket_cwd_and_exec_receipt(self):
        cc.write_private(self.directory / "exec.json", {"generation": self.meta["generation"], "native": [123, "start"], "executable": str(cc.CLAUDE.resolve())})
        cc.write_private(self.directory / "paste-mode.json", {"bracketed": True})
        def run(argv, **kwargs):
            if "list-clients" in argv:
                out = b"1\n"
            else:
                out = ("%9\t123\t0\t124\t0\t" + self.meta["socket"] + "\n").encode()
            return subprocess.CompletedProcess(argv, 0, out, b"")
        self.controller.run = run
        with patch.object(cc, "process_details", return_value={"identity": (123, "start"), "cwd": self.meta["cwd"], "executable": str(cc.CLAUDE.resolve())}), \
             patch.object(cc, "process_identity", return_value=(124, "start")):
            self.assertTrue(self.controller._same_process(self.controller._probe()))
        cc.write_private(self.directory / "exec.json", {"generation": "replaced", "native": [123, "start"]})
        with patch.object(cc, "process_details", return_value={"identity": (123, "start"), "cwd": self.meta["cwd"], "executable": str(cc.CLAUDE.resolve())}), \
             patch.object(cc, "process_identity", return_value=(124, "start")):
            self.assertFalse(self.controller._same_process(self.controller._probe()))

    def test_untracked_submission_or_unknown_recorded_cwd_cannot_rearm(self):
        self.controller.turn["minimumPosition"] = None
        with self.assertRaises(cc.ControllerError):
            self.armed()
        self.controller.turn["minimumPosition"] = 0
        self.cp["cwd"] = "/other"
        with self.assertRaises(cc.ControllerError):
            self.armed()

    def test_replaced_stream_and_incomplete_event_never_restore(self):
        self.controller.state()
        path = self.directory / "telemetry.jsonl"
        replacement = self.directory / "replace.jsonl"
        replacement.write_text(json.dumps(self.event(3, "Stop")) + "\n")
        os.replace(replacement, path)
        self.assertEqual(self.controller.state()["binding"], "invalid")

    def test_preflight_deadline_has_no_second_paste(self):
        ticks = iter(range(1000))
        p = cc.PreflightCoordinator(self.controller, ask=lambda *a: True, clock=lambda: next(ticks), sleep=lambda t: None)
        with self.assertRaises(cc.ControllerError):
            p.send_probe("small reply in at most 128 tokens")
        self.assertEqual(p.prompts, 1)
        self.assertEqual(sum("paste-buffer" in a for a, _ in self.commands), 1)
        self.assertEqual(self.controller.delivery, "pending")

    def test_preflight_busy_permission_release_and_exit_evidence(self):
        p = cc.PreflightCoordinator(self.controller, ask=lambda *a: True)
        self.controller.observe(self.event(3, "PermissionRequest"))
        calls = []
        def ask(instruction, assertion):
            calls.append(assertion)
            self.assertEqual(self.controller.ownership, "released")
            self.controller.observe(self.event(4, "PostToolUse"))
            answer_hash = hashlib.sha256(b"post-approval answer").hexdigest()
            self.cp["prose"].append({"kind": "assistant", "textHash": answer_hash, "position": 2, "endTurn": True})
            self.cp["lastActivityPosition"] = 2
            self.controller.observe(self.event(5, "Stop", lastAssistantHash=answer_hash))
            return True
        p.ask = ask
        self.assertEqual(p.wait_idle()["activity"], "idle-candidate")
        self.assertEqual(calls, ["APPROVED " + SESSION])
        self.controller.run = lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, b"%9\t1\n", b"")
        real_close = os.close
        with patch.object(cc, "process_identity", side_effect=[(123, "start"), None]), \
             patch.object(cc.os, "pidfd_open", return_value=999), patch.object(cc.os, "close", side_effect=lambda fd: real_close(fd) if fd != 999 else None), \
             patch.object(cc.signal, "pidfd_send_signal") as kill:
            p.exit_proof()
        kill.assert_called_once_with(999, cc.signal.SIGTERM)
        self.assertEqual(p.evidence["noShellExit"], "PASS; owned pane dead")
        self.assertEqual(self.controller.activity, "dead")

    def test_full_bounded_coordinator_uses_real_reader_and_same_transport(self):
        directory = self.directory / "coordinator"
        directory.mkdir(mode=0o700)
        root = directory / "projects"
        root.mkdir()
        path = root / (SESSION + ".jsonl")
        meta = {**self.meta, "cwd": str(directory), "root": str(root), "socket": str(directory / "socket"),
                "resumePromptSnapshot": "fresh-session", "cliVersion": "synthetic-v1"}
        cc.write_private(directory / "launch.json", meta)
        (directory / "telemetry.jsonl").touch(mode=0o600)
        observed = {**self.observed, "socket": meta["socket"], "cwd": meta["cwd"]}
        commands, rows, submitted = [], [], []
        text_in_buffer = None
        c = None
        def event(kind, **extra):
            n = c.seq + 1
            return {"generation": meta["generation"], "sequence": n, "entryAt": n * 100,
                    "session": SESSION, "transcript": str(path), "cwd": meta["cwd"], "kind": kind, **extra}
        def run(argv, data=None):
            nonlocal text_in_buffer
            commands.append(argv)
            if "load-buffer" in argv:
                text_in_buffer = data.decode()
            if "send-keys" in argv:
                text = text_in_buffer
                submitted.append(text)
                n = len(rows) + 1
                rows.append(record(n, n - 1 if n > 1 else None, content=text, cwd=meta["cwd"]))
                if len(submitted) == 1:
                    rows.append(record(n + 1, n, "assistant", [{"type": "tool_use", "id": "ping", "name": "mcp__workflowy__system", "input": {"verb": "ping", "params": {}}}], cwd=meta["cwd"]))
                    rows.append(record(n + 2, n + 1, content=[{"type": "tool_result", "tool_use_id": "ping", "content": "safe synthetic health"}], sourceToolAssistantUUID=uid(n + 1), cwd=meta["cwd"]))
                n = len(rows) + 1
                answer = record(n, n - 1, "assistant", [{"type": "text", "text": "synthetic reply " + str(len(submitted))}], cwd=meta["cwd"])
                answer["message"]["stop_reason"] = "end_turn"
                rows.append(answer)
                path.write_text("".join(json.dumps(r) + "\n" for r in rows))
                c.observe(event("UserPromptSubmit", promptHash=hashlib.sha256(text.encode()).hexdigest()))
                c.observe(event("Stop", lastAssistantHash=hashlib.sha256(answer["message"]["content"][0]["text"].encode()).hexdigest()))
            output = b"%9\t1\n" if "display-message" in argv else b""
            return subprocess.CompletedProcess(argv, 0, output, b"")
        c = cc.ClaudeController(directory, run=run, probe=lambda: observed, journal_root=directory / "journal")
        c.observe(event("SessionStart", model=meta["model"], effort=meta["effort"]))
        def ask(instruction, assertion):
            if assertion.startswith("SESSION-ONLY high "):
                self.assertEqual(c.ownership, "released")
                c.observe(event("statusLine", model=meta["model"], effort="high"))
            return True
        p = cc.PreflightCoordinator(c, ask=ask, sleep=lambda t: None)
        real_close = os.close
        with patch.object(cc.os, "pidfd_open", return_value=999), patch.object(cc.os, "close", side_effect=lambda fd: real_close(fd) if fd != 999 else None), \
             patch.object(cc, "process_identity", side_effect=[(123, "start"), None]), patch.object(cc.signal, "pidfd_send_signal"):
            result = p.run()
        self.assertEqual(len(submitted), 2)
        self.assertTrue(all(len(t.encode()) <= 2048 and "128 tokens" in t for t in submitted))
        self.assertTrue(all(r["delivery"] == "confirmed" for r in result["prompts"]))
        self.assertTrue(result["N1"].startswith("PASS"))  # synthetic recipe evidence, NOT native gate evidence
        self.assertIn('mcp__workflowy__system', submitted[0])
        self.assertNotIn('workflowy_system', submitted[0])
        self.assertEqual(result["workflowyPair"][0]["name"], "mcp__workflowy__system")
        self.assertEqual(result["workflowyPair"][0]["inputBytes"], len('{"verb": "ping", "params": {}}'.encode()))
        self.assertEqual(result["workflowyPair"][0]["outputBytes"], len("safe synthetic health".encode()))
        self.assertTrue(result["N2"].startswith("BLOCKED"))
        self.assertEqual(result["sessionOnlyPicker"]["effective"]["effort"], "high")
        self.assertEqual(result["effective"]["effort"], "xhigh")
        self.assertGreater(result["sessionOnlyPicker"]["evidenceSequence"], result["sessionOnlyPicker"]["afterSequence"])
        self.assertFalse(result["sessionOnlyPicker"]["directControlsQualified"])
        self.assertEqual(sum("paste-buffer" in a for a in commands), 2)
        self.assertTrue((directory / "native-sanitized-fixture.json").exists())
        self.assertFalse(result["nativeInput"])


class TrustTests(unittest.TestCase):
    def test_trust_read_from_claude_json_for_the_folder_or_a_parent(self):
        with tempfile.TemporaryDirectory() as home:
            folder = Path(home) / "repos" / "manager-sessions"; folder.mkdir(parents=True)
            config = Path(home) / ".claude.json"
            with patch.object(cc.Path, "home", return_value=Path(home)):
                self.assertTrue(cc.claude_trusts(folder), "no config: let Claude Code decide")
                config.write_text(json.dumps({"projects": {str(folder): {"hasTrustDialogAccepted": False}}}))
                self.assertFalse(cc.claude_trusts(folder))
                config.write_text(json.dumps({"projects": {str(Path(home) / "repos"): {"hasTrustDialogAccepted": True}}}))
                self.assertTrue(cc.claude_trusts(folder))
                config.write_text(json.dumps({"projects": {str(folder): {"hasTrustDialogAccepted": True}}}))
                self.assertTrue(cc.claude_trusts(folder))

    def test_untrusted_folder_refused_with_the_one_time_command_before_any_launch(self):
        with tempfile.TemporaryDirectory() as cwd:
            args = Namespace(production=False, attended=True, allow_inference=True, resume=None, model="claude-opus-5-5",
                             effort="high", permission="default", run_name="trust-check", cwd=cwd,
                             state_dir=str(cc.PRIVATE_ROOT / "trust-check-unused"), root=cwd)
            def run(argv, **kwargs):
                out = (b'{"loggedIn":true,"authMethod":"claude.ai","apiProvider":"firstParty"}' if "auth" in argv else
                       b"--append-system-prompt <prompt>" if "--help" in argv else b"2.1.296 (Claude Code)")
                return subprocess.CompletedProcess(argv, 0, out, b"")
            with patch.object(cc, "fixed_run", side_effect=run), patch.object(cc, "claude_trusts", return_value=False):
                with self.assertRaises(cc.QualificationMismatch) as refused:
                    cc.launch_managed(args)
            self.assertIn("Yes, I trust this folder", str(refused.exception))
            self.assertFalse((cc.PRIVATE_ROOT / "trust-check-unused").exists())


class StartupRelayTests(unittest.TestCase):
    TRUST = (" Accessing workspace:\n /mnt/e/x/manager-sessions\n Quick safety check: Is this a project you trust?\n\n"
             " ❯ No, exit\n   Yes, I trust this folder\n Enter to confirm · Esc to cancel\n\n\n")

    def relay(self, answers, screens, statusline_after=None):
        with tempfile.TemporaryDirectory() as directory:
            meta = {"socket": "/s.sock", "pane": "%1"}
            sent, shown, asked = [], [], iter(answers)
            def run(argv, **kwargs):
                if "capture-pane" in argv:
                    screen = screens[min(len(sent), len(screens) - 1)]
                    return subprocess.CompletedProcess(argv, 0, screen.encode(), b"")
                if "display-message" in argv:
                    return subprocess.CompletedProcess(argv, 0, b"2 4 1", b"")
                sent.append(argv[argv.index("%1") + 1:])
                if statusline_after is not None and len(sent) >= statusline_after:
                    (Path(directory) / "telemetry.jsonl").write_text('{"kind": "statusLine"}\n')
                return subprocess.CompletedProcess(argv, 0, b"", b"")
            ticks = iter(range(100000))
            ct.relay_startup_dialogs(meta, directory, run=run, ask=lambda _: next(asked), out=shown.append,
                                     clock=lambda: next(ticks), sleep=lambda _: None, limit=50)
            return sent, "\n".join(shown)

    def test_trust_question_shown_and_only_the_humans_keys_sent(self):
        sent, shown = self.relay(["", "down", "enter"], [self.TRUST, self.TRUST, "❯ \n"], statusline_after=2)
        self.assertEqual(sent, [["Down"], ["Enter"]])
        self.assertIn("Yes, I trust this folder", shown)

    def test_attended_step_shows_screen_relays_keys_and_needs_the_exact_assertion(self):
        meta = {"socket": "/s.sock", "pane": "%1"}
        co = cc.PreflightCoordinator.__new__(cc.PreflightCoordinator)
        co.controller = type("C", (), {"meta": meta})()
        for answers, expected, keys in ((["", "1", "enter", "typo", "EMPTY x"], True, [["-l", "1"], ["Enter"]]),
                                        (["right", "decline"], False, [["Right"]])):
            sent, printed, asked = [], [], iter(answers)
            def run(argv, **kwargs):
                if "capture-pane" in argv:
                    return subprocess.CompletedProcess(argv, 0, self.TRUST.encode(), b"")
                if "display-message" in argv:
                    return subprocess.CompletedProcess(argv, 0, b"3 4 1", b"")
                sent.append(argv[argv.index("%1") + 1:])
                return subprocess.CompletedProcess(argv, 0, b"", b"")
            with patch.object(ct, "run_tmux", side_effect=run), patch.object(cc.sys.stdin, "isatty", return_value=True), \
                    patch.object(cc.sys.stdout, "isatty", return_value=True), patch("builtins.input", lambda _: next(asked)), \
                    patch("builtins.print", lambda *a, **k: printed.append(" ".join(map(str, a)))), \
                    patch.object(ct.time, "sleep", lambda _: None):
                self.assertIs(co._ask("Observe the EMPTY prompt.", "EMPTY x"), expected)
            self.assertEqual(sent, keys)
            self.assertTrue(any("Yes, I trust this folder" in line for line in printed))
            self.assertTrue(any("\x1b[7mN\x1b[27mo, exit" in line for line in printed), "cursor block drawn at column 3")
            self.assertTrue(any("dim text after ❯ is only a placeholder" in line for line in printed))

    def test_instructions_print_one_sentence_per_line_and_never_split_a_code_span(self):
        text = ("Step one. Enter this: `type Do it now. Then stop.` Then `enter`. Pick 1. Yes / 3. No. Done.")
        self.assertEqual(ct.readable(text).splitlines(),
                         ["Step one.", "Enter this:", "`type Do it now. Then stop.`", "Then `enter`.",
                          "Pick 1. Yes / 3. No.", "Done."])

    def test_cursor_block_skips_colour_codes_and_counts_wide_characters(self):
        self.assertEqual(ct.mark_cursor("❯ \x1b[2mTry\x1b[0m", 2), "❯ \x1b[2m\x1b[7mT\x1b[27mry\x1b[0m")
        self.assertEqual(ct.mark_cursor("宽x", 2), "宽\x1b[7mx\x1b[27m")
        self.assertEqual(ct.mark_cursor("ab", 4), "ab  \x1b[7m \x1b[27m")

    def test_slash_commands_and_real_arrow_keys(self):
        sent, _ = self.relay(["/model", "\x1b[D", "\x1b[D\x1b[D", "\x1bOC", "s", "skip"], [self.TRUST])
        self.assertEqual(sent, [["-l", "/model"], ["Left"], ["Left", "Left"], ["Right"], ["-l", "s"]])

    def test_numbers_text_esc_and_skip(self):
        sent, _ = self.relay(["2", "type hello", "esc", "skip"], [self.TRUST])
        self.assertEqual(sent, [["-l", "2"], ["-l", "hello"], ["Escape"]])

    def test_no_question_sends_nothing_and_unknown_answers_send_nothing(self):
        sent, _ = self.relay([], ["❯ \n  ⏵⏵ status line\n"])
        self.assertEqual(sent, [])
        sent, shown = self.relay(["yes please", "skip"], [self.TRUST])
        self.assertEqual(sent, [])
        self.assertIn("Not a key I send", shown)


class SocketPathTests(unittest.TestCase):
    def test_default_run_names_get_a_short_private_socket_tmux_accepts(self):
        directory = cc.PRIVATE_ROOT / "Manager-20261013-152314-a05e2f-exit"  # the real name that hit 115 bytes
        path = cc.socket_path(directory)
        self.assertLessEqual(len(os.fsencode(path)), 107)
        self.assertNotEqual(path, cc.socket_path(cc.PRIVATE_ROOT / "Manager-20261013-152314-a05e2f"))
        self.assertEqual(Path(path).parent.stat().st_mode & 0o077, 0)
        result = subprocess.run(["tmux", "-S", path, "-f", "/dev/null", "new-session", "-d", "-s", "t", "sleep", "2"],
                                capture_output=True, timeout=10)
        try:
            self.assertEqual(result.returncode, 0, result.stderr)
        finally:
            subprocess.run(["tmux", "-S", path, "kill-server"], capture_output=True, timeout=10)


class AutoUpdateTests(unittest.TestCase):
    """A background Claude Code auto-update repoints the `claude` link and may remove the
    old version file; the running process, and its qualification, must be unaffected."""

    def test_running_binary_survives_link_move_and_file_removal(self):
        with tempfile.TemporaryDirectory() as temp:
            versions = Path(temp) / "versions"; versions.mkdir()
            old, new = versions / "2.1.296", versions / "2.1.297"
            for path in (old, new):
                path.write_bytes(Path("/bin/sleep").read_bytes()); path.chmod(0o755)
            link = Path(temp) / "claude"; link.symlink_to(old)
            st = old.stat()
            build = {"path": str(old), "file": [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]}
            process = subprocess.Popen([str(link), "30"])
            try:
                native = cc.process_identity(process.pid)
                self.assertTrue(cc.runs_build(native, build))
                link.unlink(); link.symlink_to(new)          # the updater moves the link
                self.assertTrue(cc.runs_build(native, build))
                old.unlink()                                 # and removes the running version
                self.assertTrue(cc.runs_build(native, build))
                self.assertEqual(cc.process_details(process.pid)["executable"], str(old))
                self.assertFalse(cc.runs_build(native, {**build, "path": str(new)}))
                self.assertFalse(cc.runs_build(native, {**build, "file": [0, 0, 0, 0, 0]}))
                self.assertFalse(cc.runs_build([process.pid, "reused"], build))
            finally:
                process.kill(); process.wait()

    def test_same_process_compares_the_launched_binary_not_the_current_link(self):
        c = cc.ClaudeController.__new__(cc.ClaudeController)
        c.meta = {"pane": "%9", "native": [123, "start"], "server": [124, "start"], "socket": "/s",
                  "generation": "g", "cwd": "/w"}
        observed = {"dead": False, "pane": "%9", "native": [123, "start"], "server": [124, "start"], "socket": "/s",
                    "generation": "g", "cwd": "/w", "execNative": [123, "start"],
                    "executable": "/v/2.1.296", "execExecutable": "/v/2.1.296"}
        with patch.object(cc, "CLAUDE", Path("/v/2.1.297")):
            self.assertTrue(c._same_process(observed))
            self.assertFalse(c._same_process({**observed, "executable": "/bin/bash"}))
            self.assertFalse(c._same_process({**observed, "executable": None, "execExecutable": None}))


if __name__ == "__main__":
    unittest.main()
