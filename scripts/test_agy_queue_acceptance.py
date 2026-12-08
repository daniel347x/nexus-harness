"""Acceptance and fail-closed tests for oc_steer.agy_queue (1SQC8N leg 3, plan [ap:5LNART] Option b).

Exercises oc_steer.run_agy(..., queue=True) and oc_steer.agy_queue against a real scratch Host
(OC_CLAUDE_HOST_SOCKET on a temp Unix socket, real SQLite Store, real agy_reads.answer returning short
select rows and full stored_state rows, real Runtime.card_publisher, and a deterministic local ACP peer —
no LLM calls, no live host, no Workflowy/OpenCode contact).
"""
from __future__ import annotations

import asyncio
import copy
import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from contextlib import closing, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_agy
import oc_allocator_queue
import oc_backend
import oc_steer
import seat_turn
import session_card
from claude_headless import agy_reads
from claude_headless.antigravity import QUICK_SOURCE
from claude_headless.client import Client
from engine.seats import ResolveStatus, address as addr_mod
from test_claude_reader_kit import health as host_health, serving as reader_serving, stop_host, until as kit_until
from test_oc_steer_ask_agy import EID, EID2, PROG, UNKNOWN_WHO, make_record
from test_turn_end_on_card import phase_card

SCRIPTS_DIR = Path(__file__).resolve().parent


QUEUE_PEER = r'''
import json, os, pathlib, subprocess, sys, threading, time, uuid

native = str(uuid.uuid4())
root = pathlib.Path(os.environ["AGY_TEST_BRAIN"]) / native
transcript = root / ".system_generated/logs/transcript_full.jsonl"
transcript.parent.mkdir(parents=True)
gate_dir = pathlib.Path(os.environ["AGY_TEST_QUEUE_GATE"])
step = 0
turn_no = 0
lock = threading.Lock()
values = {"model": "gemini-4-neon", "thought_level": "high"}
started_session = False


def emit(value):
    with lock:
        print(json.dumps(value, ensure_ascii=False), flush=True)


def options():
    return [{"id": key, "currentValue": value, "options": [
        {"value": item} for item in (["gemini-4-neon"] if key == "model" else ["high", "xhigh"])]}
        for key, value in values.items()]


def row(kind, source, content, *, status="DONE", **fields):
    global step
    with lock:
        item = dict(step_index=step, status=status, type=kind, source=source, content=content, **fields)
        with transcript.open("ab") as out:
            out.write((json.dumps(item, ensure_ascii=False) + "\n").encode())
        step += 1
        return step - 1


def hook(event, **fields):
    payload = dict(hookEventName=event, conversationId=native,
                   artifactDirectoryPath=str(root), transcriptPath=str(transcript),
                   modelName="gemini-4-neon-xhigh", **fields)
    result = subprocess.run([sys.executable, "-B", os.environ["AGY_TEST_HOOK"]],
                            input=json.dumps(payload).encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        sys.stderr.write(result.stderr.decode())
        sys.stderr.flush()
    return json.loads(result.stdout or b"{}")


def finish_idle(rpc_id, tag, my_turn):
    go = gate_dir / f"release_{tag}.go"
    while not go.exists():
        time.sleep(0.01)
    hook("Stop", executionNum=my_turn, fullyIdle=True, terminationReason="NO_TOOL_CALL", error="")
    emit({"jsonrpc": "2.0", "id": rpc_id, "result": {"stopReason": "end_turn", "tag": tag}})
    (gate_dir / f"finished_{tag}").write_text("done")


def finish_parked(rpc_id, tag, my_turn):
    go = gate_dir / f"release_{tag}.go"
    while not go.exists():
        time.sleep(0.01)
    if (gate_dir / f"complete_bg_{tag}.go").exists():
        row("GENERIC", "MODEL",
            f"Background task {native}/task-1 completed with exit code 0.",
            status="DONE")
        hook("Stop", executionNum=my_turn, fullyIdle=True, terminationReason="NO_TOOL_CALL", error="")
    emit({"jsonrpc": "2.0", "id": rpc_id, "result": {"stopReason": "end_turn", "tag": tag}})
    (gate_dir / f"finished_{tag}").write_text("done")


for line in sys.stdin:
    frame = json.loads(line)
    method, params = frame.get("method"), frame.get("params", {})
    if method == "initialize":
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {
            "protocolVersion": 1, "agentInfo": {"version": "local queue peer"},
            "agentCapabilities": {"_meta": {"antigravity": {"systemPrompt": {"append": True}}}}}})
    elif method == "session/new":
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {"sessionId": native, "configOptions": options()}})
    elif method == "session/set_config_option":
        values[params["configId"]] = params["value"]
        emit({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": native, "update": {"sessionUpdate": "config_option_update", "configOptions": options()}}})
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {"configOptions": options()}})
    elif method == "session/prompt":
        text = params["prompt"][0]["text"]
        if text.startswith("m1:hold_running"):
            tag, mode = "m1", "hold_running"
        elif text.startswith("m1:parked"):
            tag, mode = "m1", "parked"
        else:
            tag, mode = "m2", "immediate"
        row("USER_INPUT", "USER_EXPLICIT", "<USER_REQUEST>\n" + text + "\n</USER_REQUEST>")
        if not started_session:
            hook("SessionStart")
            started_session = True
        my_turn = turn_no
        turn_no += 1
        hook("PreInvocation", initialNumSteps=step, invocationNum=my_turn)
        if mode == "parked":
            row("GENERIC", "MODEL",
                f"Created At: 2026-12-08T12:00:00Z\nTool is running as a background task with task id: {native}/task-1\n"
                f"Task Description: fixture bg.\nTask logs are available at: /tmp/fixture.log",
                status="RUNNING")
        row("PLANNER_RESPONSE", "MODEL", f"reply for {tag}", model="gemini-4-neon-xhigh",
            input_tokens=100, cache_read_tokens=20, output_tokens=7, created_at="2026-12-08T12:00:00Z")
        hook("PostInvocation", initialNumSteps=step - 1, invocationNum=my_turn)
        if mode == "hold_running":
            (gate_dir / f"running_{tag}").write_text(str(frame["id"]))
            t = threading.Thread(target=finish_idle, args=(frame["id"], tag, my_turn), daemon=True)
            t.start()
        elif mode == "parked":
            hook("Stop", executionNum=my_turn, fullyIdle=False, terminationReason="NO_TOOL_CALL", error="")
            (gate_dir / f"parked_{tag}").write_text(str(frame["id"]))
            t = threading.Thread(target=finish_parked, args=(frame["id"], tag, my_turn), daemon=True)
            t.start()
        else:
            (gate_dir / f"received_{tag}").write_text(text, encoding="utf-8")
            if (gate_dir / "hold_m2").exists():
                t = threading.Thread(target=finish_parked, args=(frame["id"], tag, my_turn), daemon=True)
                t.start()
            else:
                hook("Stop", executionNum=my_turn, fullyIdle=True, terminationReason="NO_TOOL_CALL", error="")
                emit({"jsonrpc": "2.0", "id": frame["id"], "result": {"stopReason": "end_turn", "tag": tag}})
                (gate_dir / f"finished_{tag}").write_text("done")
    elif method == "session/close":
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {}})
    else:
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {}})
'''


SCRATCH_HOST_RUNNER = r'''
import asyncio, hashlib, os, sys
from pathlib import Path

scripts_dir, root_str, sock_str, peer_str, gate_str, brain_str = sys.argv[1:7]
sys.path.insert(0, scripts_dir)

from claude_headless import reader
from claude_headless.host import Host

reader.fork_parent(mode='on')

peer_path = Path(peer_str)
sock_path = Path(sock_str)


def builder(record, binding):
    env = dict(
        os.environ,
        PYTHONDONTWRITEBYTECODE='1',
        AGY_CONTEXT_EXECUTION_ID=record['execution_id'],
        AGY_CONTEXT_GENERATION=str(record['generation']),
        AGY_CONTEXT_BINDING=binding,
        AGY_CONTEXT_HOST_SOCKET=str(sock_path),
        AGY_SCRIPTS=scripts_dir,
        AGY_TEST_BRAIN=brain_str,
        AGY_TEST_HOOK=str(Path(record['run_dir']) / 'hook.py'),
        AGY_TEST_QUEUE_GATE=gate_str,
    )
    return {
        'argv': [sys.executable, '-u', str(peer_path)],
        'env': env,
        'mcp_servers': [],
        'safe': {
            'binary_path': str(peer_path),
            'binary_sha256': hashlib.sha256(peer_path.read_bytes()).hexdigest(),
            'transport': 'pipes',
            'channels_off_reason': 'private fake peer ordinary pipes',
        },
    }


host = Host(
    Path(root_str),
    sock_path,
    launch_builder=lambda **kwargs: None,
    auth_check=lambda: {},
    agy_launch_builder=builder,
)
acct = {'identity': 'a' * 16, 'label': 'neon:fixture'}
host.antigravity.login_account_reader = lambda: dict(acct)
if host.store.meta_get('lifecycle.neon_gate') is None:
    host.store.meta_put('lifecycle.neon_gate', {
        'state': 'open', 'epoch': 1, 'account': dict(acct),
        'at': 1.0, 'decider': {'kind': 'dan', 'ref': 'fixture'}, 'reason': 'fixture',
    })
asyncio.run(host.serve())
'''


class QueueHarness:
    """Real scratch Host + Reader subprocess (fork_parent(mode='on'), CorePage, decorate_writer, held changes,
    card_publisher, SQLite Store, and deterministic local ACP peer — zero LLM, zero live contact)."""

    def __init__(self, tmp_path: Path):
        self.tmp_path = tmp_path
        self.root = tmp_path / "host"
        self.socket_path = tmp_path / "host.sock"
        self.peer = tmp_path / "peer.py"
        self.peer.write_text(QUEUE_PEER, encoding="utf-8")
        self.gate_dir = tmp_path / "queue-gates"
        self.gate_dir.mkdir(parents=True, exist_ok=True)
        self.brain_dir = tmp_path / "brain"
        self.log_path = tmp_path / "scratch-host.log"
        self.proc: subprocess.Popen | None = None
        self._log_file = None
        self.client = Client(self.socket_path)
        self._launched: list[str] = []

    def start(self, timeout: float = 30.0) -> None:
        self._log_file = self.log_path.open("wb")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        for key in ("CLAUDE_HOST_READER_QUERIES", "CLAUDE_HOST_READER_DOOR"):
            env.pop(key, None)
        env["CLAUDE_HOST_READER_QUERIES"] = "2"
        self.proc = subprocess.Popen(
            [sys.executable, "-c", SCRATCH_HOST_RUNNER, str(SCRIPTS_DIR), str(self.root),
             str(self.socket_path), str(self.peer), str(self.gate_dir), str(self.brain_dir)],
            stdout=self._log_file, stderr=subprocess.STDOUT, env=env, start_new_session=True,
        )

        def ready():
            if self.proc.poll() is not None:
                raise RuntimeError(f"scratch host exited early ({self.proc.returncode}): "
                                   f"{self.log_path.read_text(encoding='utf-8', errors='replace')}")
            ans = host_health(self.socket_path)
            if ans.get("host_pid") != self.proc.pid:
                return None
            if not reader_serving(ans.get("reader")):
                return None
            return ans

        kit_until(ready, timeout=timeout, why=lambda: self.log_path.read_text(encoding="utf-8", errors="replace")[-1000:])

    def launch(self, **changes) -> tuple[str, str]:
        host_uuid = str(uuid.uuid4())
        facts = {
            "host_uuid": host_uuid, "model": "gemini-4-neon", "effort": "xhigh",
            "system_prompt": "complete fixture append", "doctrine_source": str(QUICK_SOURCE),
            "agent": "quick-neon-xhigh", "program": PROG, "socket": None,
            "parent": None, "labels": {"standing_role": "conductor", "result_required": "false"},
            "context_target": 0.90, **changes,
        }
        rec = self.client.call("antigravity", operation="launch", **facts)
        eid = rec["execution_id"]
        self._launched.append(eid)
        kit_until(
            lambda: (st := self.client.call("antigravity", operation="state", execution_id=eid)) is not None
            and st.get("state") == "ready"
            and st.get("setup_complete") is True
            and (st.get("choices") or {}).get("verified") is True
            and st.get("card_version") == st.get("version"),
            timeout=15.0,
        )
        return eid, host_uuid

    def receipts(self, host_uuid: str) -> list[dict]:
        db_path = self.root / "host.sqlite3"
        with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as conn:
            rows = conn.execute(
                "SELECT body FROM agy_records WHERE kind='receipt' AND host_uuid=? ORDER BY rowid",
                (host_uuid,),
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def receipt(self, eid: str, mid: str) -> dict | None:
        return self.client.call("antigravity", operation="receipt", execution_id=eid, message_uuid=mid)

    def finish(self) -> None:
        try:
            for eid in list(self._launched):
                try:
                    self.client.call(
                        "antigravity", operation="close", execution_id=eid,
                        only_if_idle=False, force=True,
                        decider={"kind": "dan", "ref": "fixture"}, reason="test teardown",
                    )
                except Exception:
                    pass
            if self.proc is not None:
                try:
                    stop_host(self.socket_path, timeout=20.0, pid=self.proc.pid)
                finally:
                    try:
                        self.proc.wait(timeout=5.0)
                    except subprocess.TimeoutExpired:
                        self.proc.kill()
                        self.proc.wait(timeout=5.0)
        finally:
            if self._log_file is not None:
                self._log_file.close()


class _WatchingStream(io.StringIO):
    """Thread-safe stdout capture that signals an Event when a substring is written."""

    def __init__(self, trigger: str):
        super().__init__()
        self._trigger = trigger
        self._lock = threading.Lock()
        self.triggered = threading.Event()

    def write(self, s: str) -> int:
        with self._lock:
            n = super().write(s)
            if self._trigger and self._trigger in super().getvalue():
                self.triggered.set()
            return n

    def snapshot(self) -> str:
        with self._lock:
            return super().getvalue()


def _steer_args(*, max_s: float = 15.0, queue: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        program=PROG,
        file="fixture.md",
        rules=False,
        asks=True,
        sid=None,
        session=None,
        remember=False,
        record=False,
        socket=None,
        force=False,
        no_reminder=False,
        queue=queue,
        max=max_s,
        dry_run=False,
        deliver_wait=10.0,
    )


def _isolate_steer(monkeypatch, tmp_path, socket_path):
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(socket_path))
    monkeypatch.setenv("OPENCODE_BASE", "http://127.0.0.1:9")
    monkeypatch.setenv("OC_DOORBELL_DIR", str(tmp_path / "doorbells"))
    monkeypatch.setattr(oc_steer, "program_digest", lambda a, s, m, w: (m, None))
    monkeypatch.setattr(oc_steer, "paused_now", lambda p: asyncio.sleep(0, result=False))
    monkeypatch.setattr(oc_steer, "resume_card", lambda *a, **k: None)
    monkeypatch.setattr(oc_steer, "record_steer", lambda *a, **k: asyncio.sleep(0, result='{"success": true, "ap_id": "STQ"}'))
    monkeypatch.setattr(oc_steer, "freeze_record", lambda *a, **k: asyncio.sleep(0, result=None))
    monkeypatch.setattr(oc_allocator_queue, "steer_event", lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(oc_allocator_queue, "event", lambda *a, **k: asyncio.sleep(0))


# --------------------------------------------------------------------------- 1. Idle case on real scratch Host

def test_idle_queued_delivery_on_real_scratch_host(tmp_path, monkeypatch):
    """Leg 3 acceptance (idle case): oc_steer.run_agy(..., queue=True) waits while prompt 1 runs on a real
    scratch Host (+ real Reader/CorePage/card_publisher), wakes on the published idle card/1, reads full
    stored_state via oc_agy.state, delivers prompt 2 with only_if_idle=True, gets an exact durable receipt,
    and leaves zero duplicates.

    Fails against unpatched agy_queue because real Host `antigravity select` returns short `_record_fields`
    rows lacking `setup_complete` and `choices`, causing `agy_gate` -> `neon_card` -> `may_send` to loop on
    `not_ready` until deadline.
    """
    rig = QueueHarness(tmp_path)
    rig.start()
    try:
        _isolate_steer(monkeypatch, tmp_path, rig.socket_path)
        eid, host_uuid = rig.launch(
            program=PROG,
            socket=None,
            labels={"standing_role": "conductor", "title": f"{PROG}-001 · Neon Conductor", "result_required": "false"},
        )

        # Prove the scratch Host serves realistic short select rows (lacking setup_complete / choices).
        select_ans = rig.client.call("antigravity", operation="select", by="execution_id", value=eid, limit=200)
        assert select_ans["rows"], select_ans
        short_row = select_ans["rows"][0]
        assert "setup_complete" not in short_row and "choices" not in short_row

        # Start prompt 1 and hold it mid-turn (own_turn == "running").
        mid1 = str(uuid.uuid4())
        rig.client.call(
            "antigravity", operation="send", execution_id=eid, generation=1,
            message_uuid=mid1, original="m1:hold_running", submitted="m1:hold_running", only_if_idle=True,
        )
        kit_until(
            lambda: (rig.gate_dir / "running_m1").exists()
            and (st := rig.client.call("antigravity", operation="state", execution_id=eid)) is not None
            and st.get("own_turn") == "running"
            and st.get("card_version") == st.get("version")
            and st.get("phase") == "running",
            timeout=15.0,
        )

        stream = _WatchingStream("still own_turn:")
        steer_text = "Queued leg-3 acceptance steer to idle Neon session."
        result: dict[str, object] = {}

        def run_queued_steer():
            try:
                target = oc_steer.agy_target(eid)
                args = _steer_args(max_s=15.0, queue=True)
                with redirect_stdout(stream):
                    result["code"] = asyncio.run(oc_steer.run_agy(
                        args, target, "Neon Program", {"number": 1, "session": eid},
                        steer_text, None, who=dict(UNKNOWN_WHO),
                    ))
            except BaseException as exc:  # noqa: BLE001
                result["error"] = exc

        worker = threading.Thread(target=run_queued_steer, daemon=True)
        worker.start()

        # Confirm agy_queue entered the wait while prompt 1 is running and sent nothing prematurely.
        kit_until(lambda: stream.triggered.is_set() or not worker.is_alive(), timeout=15.0,
                  why=lambda: stream.snapshot())
        assert worker.is_alive(), f"run_agy exited prematurely ({result}):\n{stream.snapshot()}"
        assert len(rig.receipts(host_uuid)) == 1

        # Release prompt 1 so the session finishes and goes idle.
        (rig.gate_dir / "release_m1.go").write_text("go", encoding="utf-8")

        worker.join(timeout=15.0)
        assert not worker.is_alive(), f"run_agy did not finish after prompt 1 settled:\n{stream.snapshot()}"
        assert "error" not in result, result["error"]
        out = stream.snapshot()
        assert result["code"] == 0, out
        assert "✅" in out, out
        assert "does not answer" not in out, out
        assert "not_ready" not in out, out

        # Wait for prompt 2's receipt to settle completed=True on the peer, with zero duplicates.
        receipts = rig.receipts(host_uuid)
        assert len(receipts) == 2, f"expected exact 2 receipts (no duplicates), got {len(receipts)}"
        r2 = next(r for r in receipts if r["message_uuid"] != mid1)
        mid2 = r2["message_uuid"]
        assert mid2 in out, out
        kit_until(lambda: (rig.receipt(eid, mid2) or {}).get("completed") is True, timeout=15.0)
        final_r2 = rig.receipt(eid, mid2)
        assert final_r2["original"] == final_r2["submitted"]
        assert steer_text in final_r2["submitted"]
        assert final_r2["only_if_idle"] is True
        assert final_r2["written"] is True
        assert final_r2["completed"] is True
        assert len(rig.receipts(host_uuid)) == 2
    finally:
        (rig.gate_dir / "release_m1.go").write_text("go", encoding="utf-8")
        rig.finish()


# --------------------------------------------------------------------------- 2. Parked Stop(fullyIdle=false)

def test_parked_stop_fully_idle_false_holds_without_spin_today(tmp_path, monkeypatch):
    """Today (before leg 4 flips NEON_BG_PROMPT_SUPPORTED=True), a parked Stop(fullyIdle=false) session holds
    fail-closed on bg_rpc_open with zero SendBusy spin and zero premature sends."""
    rig = QueueHarness(tmp_path)
    rig.start()
    try:
        _isolate_steer(monkeypatch, tmp_path, rig.socket_path)
        eid, host_uuid = rig.launch(
            program=PROG,
            socket=None,
            labels={"standing_role": "conductor", "title": f"{PROG}-001 · Neon Conductor"},
        )

        mid1 = str(uuid.uuid4())
        rig.client.call(
            "antigravity", operation="send", execution_id=eid, generation=1,
            message_uuid=mid1, original="m1:parked", submitted="m1:parked", only_if_idle=True,
        )
        kit_until(
            lambda: (rig.gate_dir / "parked_m1").exists()
            and (st := rig.client.call("antigravity", operation="state", execution_id=eid)) is not None
            and st.get("own_turn") == "idle"
            and st.get("fully_idle") is False
            and st.get("unconsumed_inputs") == []
            and st.get("card_version") == st.get("version")
            and st.get("phase") == "waiting",
            timeout=15.0,
        )

        lines: list[str] = []
        host = oc_agy.connect(wait=True)
        got = oc_steer.agy_queue(host, eid, deadline=time.monotonic() + 0.5, out=lines.append)
        assert got is None, (got, lines)
        # Note: real stored_state (agy_reads.py:1367) mirrors pending_inputs into pending_message_uuids,
        # which card_writer.neon_card:273 currently unions into unconsumed_inputs (surfacing pending_input
        # instead of bg_rpc_open on stored_state reads until leg 4 / TE5SN4 reconciles that seam). Either
        # way, today's parked target must hold fail-closed with zero SendBusy spin and never report not_ready.
        assert any(("bg_rpc_open" in line or "pending_input" in line) for line in lines), lines
        assert sum("⏳" in line for line in lines) == 1, lines
        assert all("not_ready" not in line and "does not answer" not in line for line in lines), lines
        # Zero premature send attempts or duplicate receipts.
        assert len(rig.receipts(host_uuid)) == 1
    finally:
        (rig.gate_dir / "release_m1.go").write_text("go", encoding="utf-8")
        rig.finish()


@pytest.mark.skip(
    reason="Deferred to leg 4 (item 4 H4.1 redesign per TE5SN4 ruling [ap:OA9HAW]: "
           "flip session_card.NEON_BG_PROMPT_SUPPORTED=True + CF-32 rolling-handoff reply + "
           "reconcile agy_reads.stored_state pending_message_uuids vs card_writer.neon_card:273 "
           "so oc_agy.state -> agy_gate admits consumed parked waits). "
           "Remove this skip once leg 4 lands."
)
def test_parked_stop_fully_idle_false_queued_delivery_on_real_scratch_host(tmp_path, monkeypatch):
    """Leg 4 acceptance (parked Stop(fullyIdle=false) case, plan [ap:5LNART] §5.2 & [ap:OA9HAW]):
    oc_steer.run_agy(..., queue=True) enters agy_queue while prompt 1 is running, wakes when peer fires
    Stop(fullyIdle=False) with a running background task (card/1 still phase='waiting', episode.state='open'),
    opens via agy_gate -> idle_blocker -> session_card.may_send, delivers prompt 2 while the background task
    is still running, gets exact durable receipt mid2, rpc1 closes end_turn without clobbering rpc2, both
    mid1 and mid2 receipts settle completed=True, turn_reply(mid1) retains prompt 1's pre-steer reply, and
    zero blind resends occur.
    """
    rig = QueueHarness(tmp_path)
    rig.start()
    try:
        _isolate_steer(monkeypatch, tmp_path, rig.socket_path)
        assert session_card.NEON_BG_PROMPT_SUPPORTED is True
        eid, host_uuid = rig.launch(
            program=PROG,
            socket=None,
            labels={"standing_role": "conductor", "title": f"{PROG}-001 · Neon Conductor", "result_required": "false"},
        )
        (rig.gate_dir / "hold_m2").write_text("hold", encoding="utf-8")

        # Prompt 1 starts background task-1 and fires Stop(fullyIdle=False) while holding rpc1 open.
        mid1 = str(uuid.uuid4())
        r1 = rig.client.call(
            "antigravity", operation="send", execution_id=eid, generation=1,
            message_uuid=mid1, original="m1:parked", submitted="m1:parked", only_if_idle=True,
        )
        rpc1 = r1["rpc_id"]
        kit_until(
            lambda: (rig.gate_dir / "parked_m1").exists()
            and (st := rig.client.call("antigravity", operation="state", execution_id=eid)) is not None
            and st.get("own_turn") == "idle"
            and st.get("fully_idle") is False
            and st.get("unconsumed_inputs") == []
            and st.get("card_version") == st.get("version")
            and st.get("phase") == "waiting",
            timeout=15.0,
        )

        stream = _WatchingStream("✅")
        steer_text = "Queued parked-wait steer while background task runs."
        target = oc_steer.agy_target(eid)
        args = _steer_args(max_s=15.0, queue=True)
        with redirect_stdout(stream):
            code = asyncio.run(oc_steer.run_agy(
                args, target, "Neon Program", {"number": 1, "session": eid},
                steer_text, None, who=dict(UNKNOWN_WHO),
            ))
        out = stream.snapshot()
        assert code == 0, out
        assert "✅" in out, out

        # Prompt 2 arrived while background task-1 is still running and rpc1 is still open.
        kit_until(lambda: (rig.gate_dir / "received_m2").exists(), timeout=15.0)
        receipts = rig.receipts(host_uuid)
        assert len(receipts) == 2
        r2 = next(r for r in receipts if r["message_uuid"] != mid1)
        mid2, rpc2 = r2["message_uuid"], r2["rpc_id"]
        assert mid2 in out
        assert r2["original"] == r2["submitted"] and steer_text in r2["submitted"]
        assert r2["only_if_idle"] is True and r2["written"] is True
        st_mid = rig.client.call("antigravity", operation="state", execution_id=eid)
        assert rpc1 in st_mid["active_responses"] and rpc2 in st_mid["active_responses"]
        assert any(t.get("state") == "running" for t in (st_mid.get("tasks") or {}).get("items") or ())

        # Early rpc1 end_turn must not clobber sibling rpc2.
        (rig.gate_dir / "release_m1.go").write_text("go", encoding="utf-8")
        kit_until(lambda: (rig.receipt(eid, mid1) or {}).get("completed") is True, timeout=15.0)
        st_after_r1 = rig.client.call("antigravity", operation="state", execution_id=eid)
        assert rpc2 in st_after_r1["active_responses"]
        assert st_after_r1.get("active_response") == rpc2

        # Background task completes and rpc2 settles.
        (rig.gate_dir / "complete_bg_m2.go").write_text("go", encoding="utf-8")
        (rig.gate_dir / "release_m2.go").write_text("go", encoding="utf-8")
        kit_until(lambda: (rig.receipt(eid, mid2) or {}).get("completed") is True, timeout=15.0)
        st_done = rig.client.call("antigravity", operation="state", execution_id=eid)
        assert st_done["active_responses"] == {}
        assert len(rig.receipts(host_uuid)) == 2

        # Prompt 1's turn_reply retains prompt 1's pre-steer reply (CF-32 / Condition 4a).
        reply1 = rig.client.call("antigravity", operation="turn_reply", execution_id=eid, message_uuid=mid1)
        assert reply1 is not None and "reply for m1" in (reply1.get("text") or "")
    finally:
        (rig.gate_dir / "release_m1.go").write_text("go", encoding="utf-8")
        (rig.gate_dir / "release_m2.go").write_text("go", encoding="utf-8")
        rig.finish()


# --------------------------------------------------------------------------- 3. Fail-closed & wording invariants

class _ScriptedHost:
    """Minimal realistic host double where select returns short _record_fields and state returns full records."""

    def __init__(self, cards_and_states: list[tuple[dict, object]]):
        self.health = {
            "protocol_version": 1,
            "antigravity_interface": 1,
            "antigravity_send_only_if_idle": 1,
            "antigravity_operations": ["card", "changes", "select", "state", "send", "receipt"],
        }
        self._steps = list(cards_and_states)
        self._index = 0
        self.calls: list[tuple[str, dict]] = []
        self.sent: list[dict] = []

    def _current(self):
        return self._steps[min(self._index, len(self._steps) - 1)]

    def call(self, method: str, **params):
        assert method == "antigravity"
        op = params.pop("operation")
        self.calls.append((op, copy.deepcopy(params)))
        if op == "card":
            card, _ = self._current()
            return card
        if op == "state":
            _, state = self._current()
            if isinstance(state, Exception):
                raise state
            return copy.deepcopy(state)
        if op == "select":
            _, state = self._current()
            if isinstance(state, dict):
                return {"rows": [agy_reads._record_fields(state)], "has_more": False}
            return {"rows": [], "has_more": False}
        if op == "send":
            self.sent.append(copy.deepcopy(params))
            return {
                "execution_id": params["execution_id"], "generation": params["generation"],
                "message_uuid": params["message_uuid"], "original": params["original"],
                "submitted": params["submitted"], "only_if_idle": bool(params.get("only_if_idle")),
                "accepted": True, "written": True, "consumed": False, "completed": False, "status": "accepted",
            }
        raise AssertionError(f"unexpected op {op}")


@pytest.mark.parametrize("field,bad_value", [
    ("setup_complete", False),
    ("choices", {"verified": False, "native_model_id": "gemini-4-neon-xhigh"}),
])
def test_starting_target_keeps_waiting_not_ready_then_opens(monkeypatch, field, bad_value):
    """Real starting target (setup_complete=False or choices.verified=False) waits on not_ready until ready."""
    starting_rec = make_record(state="ready", version=1, card_version=1, **{field: bad_value})
    ready_rec = make_record(state="ready", version=2, card_version=2)
    c1 = phase_card("starting", "neon", EID)
    c1["version"] = 1
    c2 = phase_card("done", "neon", EID)
    c2["version"] = 2

    host = _ScriptedHost([(c1, starting_rec), (c2, ready_rec)])
    now = [0.0]

    def follow(sid, *, deadline):
        host._index = 0
        yield c1
        host._index = 1
        now[0] += 1.0
        yield c2

    monkeypatch.setattr(seat_turn, "follow", follow)
    lines: list[str] = []
    got = oc_steer.agy_queue(host, EID, deadline=30.0, out=lines.append, clock=lambda: now[0])
    assert got is not None and got[0] == "open" and got[2]["version"] == 2
    assert any("still not_ready" in line for line in lines), lines
    assert not any(op == "select" for op, _ in host.calls)


def test_stale_and_pending_cards_print_card_updating_never_host_outage_and_recover(monkeypatch):
    """Behind/pending cards from follow AND follow-to-state currency races print 'card updating, message held'
    (never 'does not answer'), hold fail-closed, and deliver once the published card version arrives."""
    busy_rec = make_record(own_turn="running", active_response="rpc-1", phase="running", version=2, card_version=2)
    stale_state = make_record(own_turn="idle", active_response=None, phase="unknown", version=3, card_version=2)
    pending_state = make_record(own_turn="idle", active_response=None, phase="unknown",
                                version=4, card_version=None, card_pending=True)
    idle_rec = make_record(own_turn="idle", active_response=None, phase="done", version=5, card_version=5)

    behind_card = session_card.unknown_card(id=EID, runtime="neon", store={"kind": "host_neon"},
                                            behind=True, codes=["card_stale"], version=1)
    busy_card = phase_card("running", "neon", EID)
    busy_card["version"] = 2
    race_card_stale = phase_card("done", "neon", EID)
    race_card_stale["version"] = 3
    race_card_pending = phase_card("done", "neon", EID)
    race_card_pending["version"] = 4
    idle_card = phase_card("done", "neon", EID)
    idle_card["version"] = 5

    steps = [
        (behind_card, busy_rec),        # behind card: must NOT even call oc_agy.state
        (busy_card, busy_rec),          # recovery from card -> waiting: emits 'card updated; still watching its turn'
        (race_card_stale, stale_state), # follow->state race (card_version != version): fail closed as card updating
        (race_card_pending, pending_state),  # follow->state race (card_pending): fail closed as card updating
        (idle_card, idle_rec),          # current published idle card: opens cleanly without noisy 'card updated'
    ]
    host = _ScriptedHost(steps)
    now = [0.0]

    def follow(sid, *, deadline):
        for idx, (card, _) in enumerate(steps):
            host._index = idx
            yield card
            now[0] += 1.0

    monkeypatch.setattr(seat_turn, "follow", follow)
    lines: list[str] = []
    got = oc_steer.agy_queue(host, EID, deadline=60.0, out=lines.append, clock=lambda: now[0])
    assert got is not None and got[0] == "open" and got[2]["version"] == 5
    # Verify exact wording progression.
    assert any("card updating, message held (the stored card is behind its record)" in line for line in lines), lines
    assert any("card updated; still watching its turn" in line for line in lines), lines
    assert any("card updating, message held (card_stale)" in line for line in lines), lines
    assert any("card updating, message held (card_pending)" in line for line in lines), lines
    assert all("does not answer" not in line for line in lines), lines
    # Step 0 was behind, so only steps 1..4 called oc_agy.state (4 state calls, 0 select calls).
    assert [op for op, _ in host.calls] == ["state", "state", "state", "state"]
    # Opening directly from card_pending did not emit a redundant 'card updated; still watching its turn' right before opening.
    assert sum("card updated; still watching its turn" in line for line in lines) == 1, lines


def test_stale_card_at_deadline_in_run_agy_prints_card_updating_and_exits_unknown(monkeypatch, tmp_path):
    """At deadline on a behind/stale card, run_agy prints 'card updating, message held at the deadline'
    (never 'host is unavailable') and exits EXIT_UNKNOWN with zero sends."""
    _isolate_steer(monkeypatch, tmp_path, tmp_path / "unused.sock")
    busy_rec = make_record(own_turn="running", active_response="rpc-1", phase="running", version=1, card_version=1)
    behind_card = session_card.unknown_card(id=EID, runtime="neon", store={"kind": "host_neon"},
                                            behind=True, codes=["card_stale"], version=2)
    host = _ScriptedHost([(behind_card, busy_rec)])

    def follow(sid, *, deadline):
        yield behind_card

    monkeypatch.setattr(seat_turn, "follow", follow)
    out = io.StringIO()
    with redirect_stdout(out):
        code = asyncio.run(oc_steer.run_agy(
            _steer_args(max_s=5.0, queue=True),
            {"host": host, "id": EID, "title": "Neon", "record": busy_rec},
            "Neon", {"number": 1, "session": EID}, "hello", None, who=dict(UNKNOWN_WHO),
        ))
    text = out.getvalue()
    assert code == oc_backend.EXIT_UNKNOWN, text
    assert "card updating, message held at the deadline" in text, text
    assert "host does not answer" not in text and "host is unavailable" not in text, text
    assert host.sent == []


@pytest.mark.parametrize("mode", ["unmocked_missing_socket", "read_unavailable", "state_no_host"])
def test_real_host_transport_failure_prints_host_does_not_answer_and_exits_unknown(monkeypatch, tmp_path, mode):
    """Real transport outage (unmocked missing socket -> read_unavailable, explicit read_unavailable card,
    or SeatError EXIT_NO_HOST from oc_agy.state) prints 'the Antigravity host does not answer', prints
    'host is unavailable at the deadline', and exits EXIT_UNKNOWN."""
    missing = tmp_path / "no-such-host.sock"
    _isolate_steer(monkeypatch, tmp_path, missing)
    busy_rec = make_record(own_turn="running", active_response="rpc-1", phase="running", version=1, card_version=1)
    max_s = 5.0

    if mode == "unmocked_missing_socket":
        # Real unmocked seat_turn.follow + seat_turn.card + seat_turn.changes against a missing Unix socket.
        from claude_headless.client import Client
        host = oc_backend.HostConnection(str(missing), client=Client(str(missing)), wait=False)
        host.health = {"antigravity_interface": 1, "antigravity_send_only_if_idle": 1,
                       "antigravity_operations": ["card", "changes", "state", "send"]}
        max_s = 0.05
    elif mode == "read_unavailable":
        unavail_card = session_card.unknown_card(id=EID, runtime="neon", store={"kind": "host_neon"},
                                                 codes=["read_unavailable"])
        host = _ScriptedHost([(unavail_card, busy_rec)])
        monkeypatch.setattr(seat_turn, "follow", lambda sid, *, deadline: iter([unavail_card]))
    else:
        live_card = phase_card("running", "neon", EID)
        live_card["version"] = 1
        host = _ScriptedHost([(live_card, oc_backend.SeatError("❌ no Antigravity host", oc_backend.EXIT_NO_HOST))])
        monkeypatch.setattr(seat_turn, "follow", lambda sid, *, deadline: iter([live_card]))

    out = io.StringIO()
    with redirect_stdout(out):
        code = asyncio.run(oc_steer.run_agy(
            _steer_args(max_s=max_s, queue=True),
            {"host": host, "id": EID, "title": "Neon", "record": busy_rec},
            "Neon", {"number": 1, "session": EID}, "hello", None, who=dict(UNKNOWN_WHO),
        ))
    text = out.getvalue()
    assert code == oc_backend.EXIT_UNKNOWN, text
    assert "the Antigravity host does not answer" in text, text
    assert "the Antigravity host is unavailable at the deadline" in text, text
    if hasattr(host, "sent"):
        assert host.sent == []


def test_host_transport_recovery_prints_host_answers_again(monkeypatch):
    """After a SeatError EXIT_NO_HOST gap, recovery to a busy state prints 'the Antigravity host answers again'."""
    c1 = phase_card("running", "neon", EID)
    c1["version"] = 1
    c2 = phase_card("running", "neon", EID)
    c2["version"] = 2
    c3 = phase_card("done", "neon", EID)
    c3["version"] = 3
    busy_rec = make_record(own_turn="running", active_response="rpc-1", phase="running", version=2, card_version=2)
    idle_rec = make_record(own_turn="idle", active_response=None, phase="done", version=3, card_version=3)
    steps = [
        (c1, oc_backend.SeatError("❌ no Antigravity host", oc_backend.EXIT_NO_HOST)),
        (c2, busy_rec),
        (c3, idle_rec),
    ]
    host = _ScriptedHost(steps)
    now = [0.0]

    def follow(sid, *, deadline):
        for idx, (card, _) in enumerate(steps):
            host._index = idx
            yield card
            now[0] += 1.0

    monkeypatch.setattr(seat_turn, "follow", follow)
    lines: list[str] = []
    got = oc_steer.agy_queue(host, EID, deadline=30.0, out=lines.append, clock=lambda: now[0])
    assert got is not None and got[0] == "open"
    assert any("the Antigravity host does not answer" in line for line in lines), lines
    assert any("the Antigravity host answers again; still watching its turn" in line for line in lines), lines


def test_non_transport_unknown_card_and_logical_silence_never_claim_host_outage(monkeypatch, tmp_path):
    """Unknown work coverage on a current card and logical resolution silence both fail closed without
    claiming 'the Antigravity host does not answer' or 'host is unavailable at the deadline'."""
    _isolate_steer(monkeypatch, tmp_path, tmp_path / "unused.sock")
    busy_rec = make_record(own_turn="running", active_response="rpc-1", phase="running", version=1, card_version=1)

    # 1. Current card with unknown work coverage (turn.phase == 'unknown', not transport, not behind).
    unknown_work_card = phase_card("done", "neon", EID)
    unknown_work_card["work"]["coverage"] = "unknown"
    unknown_work_card["unknown"] = ["work_coverage"]
    unknown_work_card["version"] = 2
    idle_rec = make_record(own_turn="idle", active_response=None, phase="unknown", version=2, card_version=2)
    host = _ScriptedHost([(unknown_work_card, idle_rec)])
    monkeypatch.setattr(seat_turn, "follow", lambda sid, *, deadline: iter([unknown_work_card]))

    out = io.StringIO()
    with redirect_stdout(out):
        code = asyncio.run(oc_steer.run_agy(
            _steer_args(max_s=5.0, queue=True),
            {"host": host, "id": EID, "title": "Neon", "record": busy_rec},
            "Neon", {"number": 1, "session": EID}, "hello", None, who=dict(UNKNOWN_WHO),
        ))
    text = out.getvalue()
    assert code == oc_backend.EXIT_UNKNOWN, text
    assert "turn state unknown, message held" in text, text
    assert "its current turn could not be read at the deadline" in text, text
    assert "does not answer" not in text and "host is unavailable" not in text, text
    assert host.sent == []

    # 2. Logical resolution silence (Desk-408 ResolveStatus.UNKNOWN) at deadline.
    out2 = io.StringIO()
    monkeypatch.setattr(oc_steer, "agy_queue", lambda *a, **k: ("unknown", "meta read silent", {}))
    with redirect_stdout(out2):
        code2 = asyncio.run(oc_steer.run_agy(
            _steer_args(max_s=5.0, queue=True),
            {"host": host, "id": EID, "title": "Neon", "record": busy_rec},
            "Neon", {"number": 1, "session": EID}, "hello", None, who=dict(UNKNOWN_WHO),
        ))
    text2 = out2.getvalue()
    assert code2 == oc_backend.EXIT_UNKNOWN, text2
    assert "its current turn could not be read at the deadline (meta read silent)" in text2, text2
    assert "host is unavailable" not in text2, text2


@pytest.mark.parametrize("case,bg_supported,manager,rec_overrides,card_phase", [
    ("idle", False, False, {"own_turn": "idle", "active_response": None, "phase": "done"}, "done"),
    ("starting", False, False, {"setup_complete": False, "state": "initializing", "phase": "starting"}, "starting"),
    ("running", False, False, {"own_turn": "running", "active_response": "rpc-1", "phase": "running"}, "running"),
    ("parked_steerable", True, False, {
        "own_turn": "idle", "fully_idle": False, "wake_pending": None,
        "active_response": "rpc-1", "active_responses": {"rpc-1": {"message_uuid": "m1", "seq": 1}},
        "pending_inputs": ["m1"], "unconsumed_inputs": [],
        "tasks": {"coverage": "complete", "items": [{"id": "t1", "generation": 1, "state": "running"}]},
        "phase": "waiting",
    }, "waiting"),
    ("parked_unlatched", False, False, {
        "own_turn": "idle", "fully_idle": False, "wake_pending": None,
        "active_response": "rpc-1", "active_responses": {"rpc-1": {"message_uuid": "m1", "seq": 1}},
        "pending_inputs": ["m1"], "unconsumed_inputs": [],
        "tasks": {"coverage": "complete", "items": [{"id": "t1", "generation": 1, "state": "running"}]},
        "phase": "waiting",
    }, "waiting"),
    ("owner_unknown", False, False, {"owner": "unknown", "phase": "unknown"}, "unknown"),
    ("owner_gone_conductor", False, False, {"owner": "gone", "state": "closed", "phase": "done"}, "done"),
    ("owner_gone_manager", False, True, {"owner": "gone", "state": "closed", "role": "Manager", "phase": "done"}, "done"),
])
def test_direct_agy_gate_and_queued_agy_queue_agree_across_states(
        monkeypatch, case, bg_supported, manager, rec_overrides, card_phase):
    """Plan §5.3 parity matrix: direct agy_gate(oc_agy.state(...)) and queued agy_queue agree across
    idle, starting, running, parked-steerable, parked-unlatched, owner='unknown', and owner='gone'."""
    monkeypatch.setattr(session_card, "NEON_BG_PROMPT_SUPPORTED", bg_supported)
    rec = make_record(version=1, card_version=1, **rec_overrides)
    if case == "owner_unknown":
        card = phase_card("done", "neon", EID)
        card["process"]["state"] = "unknown"
        card["unknown"] = ["owner"]
    else:
        card = phase_card(card_phase, "neon", EID)
    card["version"] = 1

    host = _ScriptedHost([(card, rec)])
    monkeypatch.setattr(seat_turn, "follow", lambda sid, *, deadline: iter([card]))

    direct_verdict, _ = oc_steer.agy_gate(oc_agy.state(host, EID), manager=manager)

    if direct_verdict == "refuse":
        with pytest.raises(SystemExit, match="REFUSED while waiting"):
            oc_steer.agy_queue(host, EID, deadline=10.0, manager=manager, out=lambda *_: None, clock=lambda: 0.0)
    elif direct_verdict in ("open", "resume"):
        got = oc_steer.agy_queue(host, EID, deadline=10.0, manager=manager, out=lambda *_: None, clock=lambda: 0.0)
        assert got is not None and got[0] == direct_verdict and got[2]["execution_id"] == EID
    else:
        assert direct_verdict == "wait"
        got = oc_steer.agy_queue(host, EID, deadline=10.0, manager=manager, out=lambda *_: None, clock=lambda: 0.0)
        assert got is None


def test_desk408_handover_during_queue_switches_to_successor_with_realistic_short_select():
    """Desk-408 handover during agy_queue switches live from busy EID to idle EID2 on a host whose
    select returns short _record_fields rows and state returns full records."""
    busy = make_record(EID, own_turn="running", active_response="rpc-1", phase="running")
    idle = make_record(EID2, own_turn="idle", active_response=None, phase="done")
    records = {EID: busy, EID2: idle}
    now = [0.0]

    class RealisticHandoverHost:
        health = {"antigravity_operations": ["card", "changes", "select", "state", "receipt"]}

        def _card_row(self, eid):
            rec = records[eid]
            c = phase_card(rec["phase"], "neon", eid)
            c.update(generation=rec["generation"], version=1)
            return {**agy_reads._record_fields(rec), "card1": c, "version": 1, "card_version": 1}

        def call(self, method, **params):
            assert method == "antigravity"
            op = params["operation"]
            if op == "card":
                eid = params["execution_id"]
                return {"card": self._card_row(eid), "store": "fixture", "version": 1,
                        "card_version": 1, "writer": {"tick_age_ms": 1}}
            if op == "changes":
                now[0] += 1.0
                return {"rows": [], "store": "fixture", "version": 1,
                        "has_more": False, "writer": {"tick_age_ms": 1}}
            if op == "select":
                eid = params["value"]
                return {"rows": [agy_reads._record_fields(records[eid])] if eid in records else [], "has_more": False}
            if op == "state":
                eid = params["execution_id"]
                rec = records.get(eid)
                return None if rec is None else {**rec, "version": 1, "card_version": 1}
            raise AssertionError(f"unexpected op {op}")

    laps = [0]

    def reresolve():
        laps[0] += 1
        sid = EID if laps[0] == 1 else EID2
        return addr_mod.Resolved(
            f"program:{PROG}", "program", target=PROG, status=ResolveStatus.LIVE,
            session=sid, canonical=f"program:{PROG}", program=PROG,
            redirect_note=None if sid == EID else f"handover to {EID2}",
        )

    lines: list[str] = []
    got = oc_steer.agy_queue(
        RealisticHandoverHost(), EID, deadline=30.0, out=lines.append, clock=lambda: now[0], reresolve=reresolve,
    )
    assert got is not None and got[0] == "open" and got[2]["execution_id"] == EID2
    assert any(EID2 in line for line in lines), lines
