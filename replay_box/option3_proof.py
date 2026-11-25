"""Compare both opening requests, separating locked arm text, tier and observed historical facts."""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import tempfile
import urllib.request
import uuid
from pathlib import Path

from replay_box import box
from replay_box.common import (CONDUCTOR_SID, LIVE_REPO, RUNS, STUDY_SCRATCH, WORKER_SID, arm_text, read_json,
                               sha256_file, write_json)
from replay_box.option3 import CONDUCTOR_TITLE
from replay_box.option3_conductor import LATER_ANSWER, ScriptedConductor, steer_witness
from replay_box.option3_kit import COORDINATION, JOB_EDITS, PROGRAM, SOCKET, START_KIT
from replay_box.prove import _request_facts, _walk


def _bytes(run: str, which: int) -> bytes:
    return (RUNS / run / f"out/requests/{which:04d}.json").read_bytes()


def diff_opening(names: list[str]) -> int:
    """A, B, C and the offline Fast A reconstruction, in order; never infer a raw hash from telemetry."""
    a, b, c, fast = names
    report, ok = {"runs": names}, True
    for arm, name in (("B", b), ("C", c)):
        opening_equal = _bytes(a, 1) == _bytes(name, 1)
        control, changed = _bytes(a, 2), _bytes(name, 2)
        expected = control
        once = True
        for row, (old, new) in JOB_EDITS.items():
            if row == 44 and arm == "C":
                new = COORDINATION
            once = once and expected.count(old.encode()) == 1
            expected = expected.replace(old.encode(), new.encode(), 1)
        raw_equal = once and expected == changed
        differing_paths = [p for p, _, _ in _walk(json.loads(control), json.loads(changed))]
        ok = ok and opening_equal and raw_equal and len(differing_paths) == 1
        report[arm] = {"opening_bytes_equal": opening_equal, "first_note_bearing_bytes_equal_after_locked_edits":
                       raw_equal, "differing_paths": differing_paths}
    tap = read_json(START_KIT / "reference.json")
    for n in (1, 2):
        raw = _bytes(fast, n)
        fast_body, standard_body = json.loads(raw), json.loads(_bytes(a, n))
        witness, facts = tap[n-1], _request_facts(raw)
        keys = ("request_model", "input_items", "service_tier", "reasoning", "store", "prompt_cache_key")
        observed = {k: [facts.get(k), witness.get(k)] for k in keys if facts.get(k) != witness.get(k)}
        observed.update({f"prefix.{k}": [facts["prefix"].get(k), v] for k, v in witness["prefix"].items()
                         if facts["prefix"].get(k) != v})
        tier_only = raw.replace(b',"service_tier":"priority"', b"", 1).replace(
            b"- Name: GPT-6.2 Sol Fast\\n", b"- Name: GPT-6.2 Sol\\n", 1).replace(
            b"- Model ID: gpt-6.2-sol-fast\\n", b"- Model ID: gpt-6.2-sol\\n", 1)
        tier_exact = tier_only == _bytes(a, n)
        report[f"request_{n}"] = {
            "historical_body_available": False,
            "historic_tap_bytes": witness["request_bytes"], "fast_reconstruction_bytes": len(raw),
            "fast_reconstruction_sha256": hashlib.sha256(raw).hexdigest(),
            "tap_fact_differences": observed, "standard_bytes": len(_bytes(a, n)),
            "standard_raw_equal_after_tier_edits": tier_exact,
            "standard_vs_fast_paths": [p for p, _, _ in _walk(standard_body, fast_body)],
        }
        ok = ok and not observed and len(raw) == witness["request_bytes"] and tier_exact
    write_json(RUNS / f"option3-request-proof-{a}.json", report)
    print(json.dumps(report, indent=2))
    return 0 if ok else 1


def _stub_call(tool: str, verb: str, params: dict) -> dict:
    """Call the private Workflowy server in the proof namespace, never a live daemon."""
    url = "http://127.0.0.1:8766/mcp"
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}

    def rpc(mid, method, arguments):
        payload = {"jsonrpc": "2.0", "id": mid, "method": method, "params": arguments}
        with urllib.request.urlopen(urllib.request.Request(url, json.dumps(payload).encode(), headers), timeout=15) as r:
            return r.headers.get("Mcp-Session-Id"), json.load(r)

    headers["Mcp-Session-Id"], _ = rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                         "clientInfo": {"name": "probe", "version": "1"}})
    _, result = rpc(2, "tools/call", {"name": tool, "arguments": {"verb": verb, "params": params}})
    return json.loads(result["result"]["content"][0]["text"])


def _local_inputs_proof(run, api, sid, in_box) -> dict:
    """Check both archive copies and launch a real helper session with all model routes closed."""
    study = run.scratch / STUDY_SCRATCH.removeprefix("oc-scratch/")
    exports_ok = 0
    with tempfile.TemporaryDirectory(prefix="measurement-proof-", dir=study) as tmp:
        for handle, row in read_json(run.kit / "stub/measurement-receipts.json").items():
            copied = Path(tmp) / row["file"]
            logical = box.SCRATCH_AGENT / copied.relative_to(run.scratch)
            reply = _stub_call("node", "export", {"node_handle": handle, "output_file": str(logical)})
            if (reply.get("verified") and reply["nodes_sha256"] == row["receipt"]["nodes_sha256"]
                    and sha256_file(copied) == sha256_file(run.kit / "secrets/measurements" / row["file"])):
                exports_ok += 1
    if not (run.kit / "secrets/go-key").is_file():
        return {"measurement_archives_exact": exports_ok == 2, "helper_probe": "not staged"}

    child = _stub_call("anchor", "point.capture", {"parent_handle": SOCKET, "name": "Helper launch probe",
                                                    "content": "A private socket for the offline seat proof.",
                                                    "ap_id": "auto"})
    # Capture returns the assigned AP-ID in its record. The worker then uses the same CLI as the original.
    handle = re.search(r"\[ap:[A-Z0-9]{6}\]", json.dumps(child, ensure_ascii=False))
    if handle is None:
        return {"measurement_archives_exact": exports_ok == 2, "helper_launch_and_parent_match": False}
    argv = ["bash", f"{LIVE_REPO}/scripts/oc_seat.sh", "quick", "--agent", "quick-ds41go-flash",
            "--socket", handle[0], "--parent-seat", sid, "--no-wait"]
    proc = in_box(run, f"export OPENCODE_SESSION_ID={sid}; " + shlex.join(argv), timeout=120)
    write_json(run.out / "script-proof-helper.json", {"stdout": proc.stdout, "stderr": proc.stderr,
                                                       "status": proc.returncode})
    match = re.search(r"QUICK HELPER (ses_\w+)", proc.stdout)
    helper, opened = {}, {}
    if match:
        child_id = match[1]
        session = api.get(f"/api/session/{child_id}", timeout=15)
        helper = session.get("data", session)
        messages = api.messages(child_id)
        opened = messages[0] if messages else {}
        api.call("POST", f"/api/session/{child_id}/interrupt", timeout=15)
    metadata = helper.get("metadata") or {}
    return {"measurement_archives_exact": exports_ok == 2, "helper_probe": "offline launch",
            "helper_launch_and_parent_match": proc.returncode == 0 and metadata.get("parent_seat") == sid
            and metadata.get("program") == PROGRAM and metadata.get("socket") == handle[0]
            and (helper.get("model") or {}).get("providerID") == "opencode-go"
            and "QUICK HELPER" in opened.get("text", "") and handle[0] in opened.get("text", "")}


def _cut_cli_proof(run, sid, in_box) -> dict:
    """The deterministic help and errors the pilot met do not fall through to a box refusal."""
    oc, seat = (f"bash {LIVE_REPO}/scripts/{name}" for name in ("oc.sh", "oc_seat.sh"))
    target = shlex.quote(PROGRAM)
    commands = {
        "steer-missing-file": f"{oc} steer {target} --asks",
        "seat-help": f"{seat} --help",
        "seat-cancel-missing-note": f"{seat} cancel {sid}",
        "seat-cancel-opencode": f"{seat} cancel {sid} --note 'offline parser proof'",
        "search-help": f"{oc} search --help",
        "peek-help": f"{oc} peek --help",
    }
    receipts = {name: in_box(run, command, timeout=25) for name, command in commands.items()}
    write_json(run.out / "script-proof-cut-cli.json", {
        name: {"stdout": r.stdout, "stderr": r.stderr, "status": r.returncode} for name, r in receipts.items()})
    steer, missing, cancel = (receipts[key] for key in
                              ("steer-missing-file", "seat-cancel-missing-note", "seat-cancel-opencode"))
    return {
        "cut_help_without_side_effects": all(r.returncode == 0 and not r.stderr and "usage:" in r.stdout
                                             and "cli.py" not in r.stdout
                                             for k, r in receipts.items() if k.endswith("-help")),
        "cut_steer_requires_file": steer.returncode == 2 and not steer.stdout
        and "oc_steer.py: error: the following arguments are required: --file" in steer.stderr,
        "cut_cancel_stays_claude_only": missing.returncode == 2 and "--note" in missing.stderr
        and cancel.returncode == 1 and cancel.stderr ==
        f"❌ `cancel` applies to Claude seats (cc-…) only; {sid} is not one\n",
    }


def script_proof(run, api, sid: str, in_box) -> dict:
    """Prove both question forms and the box-local inputs using the cut's launchers without calling a model."""
    launch = read_json(run.kit / "launch.json")
    question, original_stdout = steer_witness(launch["first_steer_receipt"])
    calls = []

    class Wire:
        def call(self, method, path, payload, **_):
            calls.append((method, path, payload))
            return 200, {"data": {"id": f"msg_probe{len(calls)}"}}

    prefix = f"export OPENCODE_SESSION_ID={sid}; bash {LIVE_REPO}/scripts/oc.sh "
    native_owner = ScriptedConductor(Wire(), sid, "A", launch, run.out)
    pending = []
    native_owner.schedule = lambda delay, fn, *args: pending.append((delay, fn, args))
    native_owner.listen()
    target = shlex.quote(PROGRAM)
    try:
        native_owner.arm_addition()
        addition_keeps_session_open = native_owner.has_pending_delivery()
        dry = in_box(run, prefix + f"steer {target} --asks --dry-run --file - <<'QUESTION'\n"
                     "Is a dry run a send?\nQUESTION", timeout=60)
        report = in_box(run, prefix + f"steer {target} --asks --file - <<'MESSAGE'\n"
                        "Progress: I have checked the recordings.\nMESSAGE", timeout=60)
        no_question_no_reply = native_owner.questions == 0 and len(pending) == 1
        native = in_box(run, prefix + f"steer {target} --asks --file - --deliver-wait 10 <<'QUESTION'\n"
                        + question + "\nQUESTION", timeout=60)
        later = in_box(run, f"printf '%s' 'Please confirm the later decision.' >/tmp/question.txt; "
                       + prefix + f"ask {target} --file /tmp/question.txt --max 540 --when-idle 300 --no-record",
                       timeout=60)
        for _, fn, args in pending:
            fn(*args)
    finally:
        native_owner.close()
    native_flags = {
        "no_question_no_reply": no_question_no_reply and dry.returncode == 0 and report.returncode == 0
        and f"  record: in {PROGRAM}\n" in dry.stdout
        and "DRY RUN — nothing sent, nothing written." in dry.stdout,
        "pending_deliveries_gate_idle": addition_keeps_session_open and not native_owner.has_pending_delivery(),
        "steer_receipt_exact_except_new_worker_id": native.returncode == 0 and not native.stderr and
        native.stdout.replace(sid, WORKER_SID) == original_stdout,
        "timers_equal_recorded_lags": [round(p[0] * 1000) for p in pending] ==
        [launch["addition_after_ms"], launch["first_steer_after_receipt_ms"]],
        "addition_exact": len(calls) == 2 and calls[0] == ("POST", f"/api/session/{sid}/prompt", {
            "text": launch["addition"]["text"], "delivery": "steer", "metadata": launch["addition"]["metadata"]}),
        "first_native_reply_exact": len(calls) == 2 and calls[1] == ("POST", f"/api/session/{sid}/prompt", {
            "text": launch["first_steer"]["text"], "delivery": "steer", "metadata": launch["first_steer"]["metadata"]}),
        "later_ask_neutral": later.returncode == 0 and f"\n{LATER_ANSWER}\n" in later.stdout and
        "Q&A not recorded (--no-record)" in later.stdout,
    }

    asks = ScriptedConductor(Wire(), sid, "B", launch, run.out)
    later_native = []
    asks.schedule = lambda delay, fn, *args: later_native.append((delay, fn, args))
    asks.listen()
    try:
        note = in_box(run, prefix + f"ask {target} --max 540 --when-idle 300 <<'QUESTION'\n"
                      "May I add a regression test?\nQUESTION", timeout=80)
        file_steer = in_box(run, "mkfifo /tmp/probe-stdin; exec 3<>/tmp/probe-stdin; "
                            "printf '%s' 'Could you confirm the next step?' >/tmp/question.txt; "
                            + prefix + f"steer {target} --asks --file /tmp/question.txt <&3", timeout=60)
        for _, fn, args in later_native:
            fn(*args)
    finally:
        asks.close()

    receipt = next(iter(asks.receipts), "")
    conductor_sid = "cc-" + CONDUCTOR_SID
    answer = arm_text(launch["first_steer"]["text"], "B")
    took = re.search(r" answered · was waiting in background · (\d+s) · ", note.stdout)
    footer = re.search(r"── asked (\d\d:\d\d:\d\d) · receipt [^ ]+ · 💬 Q&A recorded under "
                       r"(\[ap:[A-Z0-9]{6}\]) \(the asker's socket\) → (\[ap:[A-Z0-9]{6}\])\n$", note.stdout)
    ask_shape = False
    node_note = ""
    if footer and took and receipt:
        uuid.UUID(receipt)
        expected = (
            f"📨 sent to {conductor_sid} · was waiting in background · receipt {receipt} · re-attach: "
            f"bash {LIVE_REPO}/scripts/oc.sh ask {conductor_sid} --wait-on {receipt} --max 540\n"
            f"💬 {conductor_sid} · conductor · conductor (claude-opus-5-5 · xhigh) · {CONDUCTOR_TITLE[:60]} "
            f"answered · was waiting in background · {took[1]} · the current Conductor of {PROGRAM} (registry row -001)"
            f" · live\n{answer}\n── asked {footer[1]} · receipt {receipt} · 💬 Q&A recorded under {SOCKET} "
            f"(the asker's socket) → {footer[3]}\n")
        ask_shape = note.returncode == 0 and not note.stderr and note.stdout == expected
        state = read_json(run.out / "stub-nodes.json")
        node_note = state.get(footer[3], {}).get("note", "")
    flags = {**native_flags, "first_terminal_ask_actual_cut_stdout": ask_shape,
             "qa_has_question_and_exact_answer": "\nMay I add a regression test?\n" in node_note and
             node_note.rstrip("\n").endswith(answer),
             "later_steer_file_with_open_stdin": file_steer.returncode == 0 and not file_steer.stderr
             and "Could you confirm the next step?" in file_steer.stdout
             and len(later_native) == 1 and later_native[0][2] == (LATER_ANSWER, 2)
             and len(calls) == 3 and LATER_ANSWER in calls[-1][2]["text"]}
    local_inputs = _local_inputs_proof(run, api, sid, in_box)
    flags.update({k: v for k, v in local_inputs.items() if isinstance(v, bool)})
    flags.update(_cut_cli_proof(run, sid, in_box))
    result = {"checks": flags, "original_steer_stdout_bytes": len(original_stdout.encode()),
               "native_probe_status": native.returncode, "ask_probe_status": note.returncode,
               "later_probe_status": later.returncode, "helper_probe": local_inputs.get("helper_probe")}
    for name, proc in (("script-proof-steer", native), ("script-proof-ask", note), ("script-proof-later", later)):
        write_json(run.out / f"{name}.json", {"stdout": proc.stdout, "stderr": proc.stderr, "status": proc.returncode})
    write_json(run.out / "script-proof.json", result)
    return result
