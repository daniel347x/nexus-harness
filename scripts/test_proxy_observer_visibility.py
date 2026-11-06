"""Ordinary answering-listener visibility while original owners still drain.

Fake providers, exact private processes and filesystem barriers only. No live
service, production fault attribution, or completion/retry controls are involved.
"""
from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from oc_stream_status import observation_lines, retry_lines, retry_states
from test_proxy_handoff import Gate, Rig, alive, eventually


def raw_backoff(rig, session):
    gate = rig.gates[session] = Gate(backoff=True)
    client = socket.create_connection(("127.0.0.1", rig.port), timeout=5)
    body = b'{"model":"fixture","stream":true}'
    client.sendall(b"POST /openai/v1/responses HTTP/1.1\r\nHost: fixture\r\nx-opencode-session-id: "
                   + session.encode() + b"\r\nContent-Length: " + str(len(body)).encode()
                   + b"\r\nConnection: close\r\n\r\n" + body)
    assert gate.retrying.wait(5)
    return client, gate


def select_stream(payload, session):
    return next((r for r in payload["streams"] if r["session_id"] == session), None)


def inject_old_worker(rig):
    """Owned runtime copy: actual worker raises/blocks; its exit has a real barrier."""
    code = rig.code / "oc_payload_proxy.py"
    code.write_text(code.read_text().replace("raise SystemExit(p.main())\n", '''
from pathlib import Path
import time
original_tail = p.ObservationStore._tail_native
original_run = p.ObservationStore._run
original_load = p.ObservationStore._load
def injected_load(self):
 flag = os.environ.get("U2_OBSERVER_FLAG")
 if flag and os.environ["U2_OBSERVER_MODE"] == "starting":
  Path(flag + ".entered").touch()
  while not Path(flag + ".release").exists(): time.sleep(.01)
 return original_load(self)
def injected_tail(self):
 flag = os.environ.get("U2_OBSERVER_FLAG")
 if flag and Path(flag).exists():
  Path(flag + ".entered").touch()
  if os.environ["U2_OBSERVER_MODE"] == "failed":
   raise RuntimeError("SENTINEL_SECRET_FAILURE_MESSAGE")
  while not Path(flag + ".release").exists(): time.sleep(.01)
 return original_tail(self)
def observed_run(self):
 try: return original_run(self)
 finally:
  if flag := os.environ.get("U2_OBSERVER_FLAG"): Path(flag + ".dead").touch()
p.ObservationStore._tail_native = injected_tail
p.ObservationStore._run = observed_run
p.ObservationStore._load = injected_load
raise SystemExit(p.main())
'''))


def test_answering_successor_explains_backoffs_from_multiple_draining_generations(tmp_path):
    rig = Rig(tmp_path)
    code = rig.code / "oc_payload_proxy.py"
    code.write_text(code.read_text().replace("initial_s=1, factor=1, max_wait_s=1",
                                           "initial_s=60, factor=1, max_wait_s=60"))
    clients, gates, owners, identities = [], [], [], []
    session = "ses_shared_backoffs"
    try:
        rig.control("start")
        for _ in range(2):
            owners.append(rig.pid)
            client, gate = raw_backoff(rig, session)
            clients.append(client); gates.append(gate)
            before = eventually(lambda: (p if len(retry_states(p := rig.status(), session)) == len(owners) else None))
            identities = {(s["exchange_id"], s["proxy_attempt"]) for s in retry_states(before, session)}
            rig.control("restart")
            eventually(lambda: rig.status()["observation"]["worker_state"] == "observing")
            after = eventually(lambda: (p if len(retry_lines(p := rig.status(), session)) == len(owners) else None))
            assert after["pid"] == rig.pid and after["pid"] not in owners
            assert all(alive(pid) for pid in owners) and all(g.calls == 1 for g in gates)
            states = retry_states(after, session)
            assert {(s["exchange_id"], s["proxy_attempt"]) for s in states} == identities
            assert all(s["phase"] == "backoff" and s["last_status"] == 429 and s["proxy_attempt"] == 1 for s in states)
            assert all(0 < s["next_in_s"] <= 60 for s in states)
            assert len({r["proxy_epoch"] for r in after["streams"] if r["session_id"] == session}) == len(owners)
            assert set(after["sessions"][session]["exchange_ids"]) == {eid for eid, _ in identities}
            assert observation_lines(after, session) == [], "healthy old backoffs are explained by retry output, not failure noise"
        rig.receipt("u2-chain1-r1-current-multiple-drainer-backoffs", drainers=len(owners),
                    exact_attempts=sorted(identities), upstream_calls=[g.calls for g in gates], answering_pid=after["pid"])
    finally:
        for client in clients:
            client.close()
        rig.close()


@pytest.mark.parametrize("mode", ["failed", "blocked", "starting"])
def test_answering_successor_sees_old_end_before_unrelated_drain_with_unavailable_enrichment(tmp_path, mode):
    rig = Rig(tmp_path)
    inject_old_worker(rig)
    flag = tmp_path / "observer"
    streams = []
    ending, held = "ses_end_after_observer_loss", "ses_unrelated_still_held"
    try:
        if mode == "starting":
            flag.touch()
        rig.control("start", extra={"U2_OBSERVER_FLAG": str(flag), "U2_OBSERVER_MODE": mode})
        old = rig.pid
        old_epoch = rig.status()["observation"]["proxy_epoch"]
        for session in (ending, held):
            stream = rig.open(session)
            assert b"tick0" in stream.readline()
            streams.append(stream)
        before = eventually(lambda: select_stream(rig.status(), ending))
        identity = (before["exchange_id"], before["proxy_attempt"])
        rig.control("restart")
        flag.touch()
        eventually(lambda: Path(str(flag) + ".entered").exists())
        if mode == "failed":
            eventually(lambda: Path(str(flag) + ".dead").exists(), timeout=5)
            failed = eventually(lambda: (d if (d := json.loads((rig.state / "stream-epochs" / (old_epoch + ".json")).read_text()))["writer"]["state"] == "failed" else None))
            assert failed["final"] is False
        rig.gates[ending].release.set()
        tail = streams[0].read()
        streams[0].close()
        assert tail.count(b'"delta": "tick') == 11 and b"response.completed" in tail
        after = eventually(lambda: (p if (r := select_stream(p := rig.status(), ending)) and r["relay_phase"] == "normal_end" else None))
        ended = select_stream(after, ending)
        assert after["pid"] == rig.pid != old and alive(old)
        assert not rig.gates[held].release.is_set()
        assert select_stream(after, held)["relay_end_at_ms"] is None
        assert (ended["exchange_id"], ended["proxy_attempt"]) == identity
        assert ended["proxy_epoch"] == old_epoch and ended["proxy_pid"] == old
        assert ended["upstream_eof"] and ended["terminator_written"] and ended["terminator_flushed"]
        assert ended["unresolved"] and ended["semantic"].get("terminal_type") is None
        lines = observation_lines(after, ending)
        assert any("relay ended" in line and identity[0] in line for line in lines)
        if mode == "failed":
            source = next(s for s in after["observation"]["sources"] if s["proxy_epoch"] == old_epoch)
            failure = source["worker_failure"]
            assert source["worker_state"] == "failed" and source["proxy_pid"] == old
            assert failure["exception_type"] == "RuntimeError" and failure["location"] == "_run.native_read"
            assert isinstance(failure["failed_at_ms"], int)
            assert ended["observer"]["worker_failure"] == failure and "observer_worker_error" in ended["coverage"]
            assert any(old_epoch in line and "RuntimeError at _run.native_read" in line and "failed 20" in line for line in lines)
            assert "SENTINEL_SECRET_FAILURE_MESSAGE" not in json.dumps(after) + "\n".join(lines)
        else:
            assert not Path(str(flag) + ".dead").exists(), "old enrichment startup/read is genuinely blocked, not retired"
        rig.receipt("u2-chain1-r1-old-end-" + mode, old_epoch=old_epoch, old_pid=old, answering_pid=after["pid"],
                    exact_attempt=identity, other_call_held=True, observer_actually_exited=(mode == "failed"),
                    relay_end_at_ms=ended["relay_end_at_ms"], observation_lines=lines)
    finally:
        Path(str(flag) + ".release").touch()
        for gate in rig.gates.values():
            gate.release.set()
        for stream in streams:
            stream.close()
        rig.close()
