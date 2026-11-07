"""Real process retirement while a successor admits work and old native input grows.

The private native-file wrapper appends one invented scalar for every read. It
constructs the moving-EOF ordering deterministically, without a throughput race,
production instrumentation or a model/provider call.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import threading
import uuid
import pytest

from test_proxy_handoff import Rig, alive, eventually


@pytest.fixture
def rig(tmp_path):
    private = Rig(tmp_path)
    try:
        yield private
    finally:
        # Cleanup is separate from the product exit assertion: even an intended
        # pre-fix red cannot strand a private process or time out a stop command
        # with an enormous obsolete FIFO. Signal only the rig's exact PIDs.
        (private.native / "append-on-read").unlink(missing_ok=True)
        for gate in private.gates.values():
            gate.release.set()
        escalated = []
        for pid in private.pids:
            if alive(pid):
                os.kill(pid, signal.SIGTERM)
        try:
            eventually(lambda: not any(alive(pid) for pid in private.pids), timeout=5)
        except AssertionError:
            for pid in private.pids:
                if alive(pid):
                    escalated.append(pid)
                    os.kill(pid, signal.SIGKILL)
        eventually(lambda: not any(alive(pid) for pid in private.pids), timeout=5)
        private.upstream.shutdown()
        private.upstream.server_close()
        private.up_thread.join(5)
        assert not private.listener_pids()
        print(json.dumps({"fixture_pids": sorted(private.pids), "remaining_fixture_processes": 0,
            "fixture_cleanup_escalated": escalated}, sort_keys=True))


GROWING_NATIVE = r'''
if os.environ.get("TEST_GROW_NATIVE"):
 from pathlib import Path
 import json, uuid, time
 root = Path(os.environ["OC_STREAM_NATIVE_ROOT"])
 epoch, generation = str(uuid.uuid4()), str(uuid.uuid4())
 native = root / epoch / (generation + ".jsonl")
 native.parent.mkdir(parents=True, exist_ok=True)
 marker = root / "append-on-read"
 marker.touch()
 seq = [1]
 def scalar(n):
  return (json.dumps({"schema": 2, "native_epoch": epoch, "plugin_generation": generation,
   "type": "session.execution.succeeded", "event_id": "evt_foreign_" + str(n),
   "session_id": "ses_unrelated_foreign", "created": 1, "observation_seq": n}) + "\n").encode()
 native.write_bytes(scalar(1))
 original_open = Path.open
 class Growing:
  def __init__(self, file): self.file = file
  def __enter__(self): return self
  def __exit__(self, *args): return self.file.__exit__(*args)
  def __getattr__(self, name): return getattr(self.file, name)
  def readline(self, *args):
   line = self.file.readline(*args)
   if line and marker.exists():
    time.sleep(.001)  # private producer pacing, never a product deadline
    seq[0] += 1
    with original_open(native, "ab") as output: output.write(scalar(seq[0]))
   return line
 def growing_open(path, *args, **kwargs):
  file = original_open(path, *args, **kwargs)
  return Growing(file) if path == native and args and args[0] == "rb" else file
 Path.open = growing_open
'''


def test_retired_process_exits_after_own_fifo_while_successor_keeps_admitting(rig):
    wrapper = rig.code / "oc_payload_proxy.py"
    text = wrapper.read_text()
    wrapper.write_text(text.replace("raise SystemExit(p.main())", GROWING_NATIVE + "\nraise SystemExit(p.main())"))
    rig.control("start", extra={"TEST_GROW_NATIVE": "1"})
    old, inode = rig.pid, rig.status()["listener_inode"]
    old_epoch = rig.status()["observation"]["proxy_epoch"]
    stream = rig.open("ses_retiring")
    assert b"tick0" in stream.readline()
    assert "handoff" in rig.control("restart").stdout
    new = rig.pid
    assert new != old and alive(old) and rig.status()["listener_inode"] == inode
    done, active = threading.Event(), threading.Event()
    calls, errors = [], []

    def traffic():
        while not done.is_set():
            name = f"ses_successor_{len(calls)}"
            try:
                with rig.open(name, held=False) as response:
                    assert response.read().count(b'"delta": "tick') == 12
                calls.append(name)
                active.set()
            except Exception as exc:
                errors.append(type(exc).__name__)
                active.set()
                return

    thread = threading.Thread(target=traffic)
    thread.start()
    try:
        assert active.wait(5) and calls and not errors
        assert alive(old), "the admitted original stream, not foreign traffic, still owns its process"
        rig.gates["ses_retiring"].release.set()
        assert b"response.completed" in stream.read()
        stream.close()
        eventually(lambda: not alive(old))
        assert thread.is_alive() and not errors
        before = len(calls)
        eventually(lambda: len(calls) > before)
        final = json.loads((rig.state / "stream-epochs" / (old_epoch + ".json")).read_text())
        assert final["final"] and all(row["proxy_epoch"] == old_epoch for row in final["streams"])
        usage = [json.loads(line) for line in (rig.home / "opencode-companion/openai-usage.jsonl").read_text().splitlines()]
        own = [row for row in usage if row["proxy_epoch"] == old_epoch]
        assert len(own) == 1 and own[0]["session"] == "ses_retiring"
        assert rig.status()["pid"] == new and rig.status()["listener_inode"] == inode
        print(json.dumps({"old_pid": old, "new_pid": new, "old_final": final["final"],
            "own_usage_rows": len(own), "successor_calls": len(calls), "same_listener_inode": inode,
            "moving_foreign_eof_did_not_control_retirement": True}, sort_keys=True))
    finally:
        done.set()
        # Release only this fixture's append-on-read hook, including on an
        # intentional pre-fix red, before its exact owned process cleanup.
        (rig.native / "append-on-read").unlink(missing_ok=True)
        rig.gates["ses_retiring"].release.set()
        stream.close()
        thread.join(5)
