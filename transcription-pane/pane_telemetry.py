"""Immediate telemetry memos for the program views' session rows.

    GET /api/telemetry?program=CORE          every session of one program ([ap:CORE])
    GET /api/telemetry?sid=ID[&sid=ID ...]   sessions outside any program (freestanding quick workers and helpers)

The App opens no telemetry source. Its supervisor starts one niced `oc.sh telemetry --pane-batch --json` child,
at most once a minute, for the programs and session groups asked within the last 120 seconds. The child owns all
inventory, signatures, source reads, computation and idle collection. Each finished JSON line replaces one memo;
unchanged signatures leave its computedAt intact. A stopped run's unfinished keys lead the next batch.

Requests only register demand and project the last memo with the pure live marker and the clock. A cold request
answers "computing" immediately. The supervisor never holds the memo lock across child I/O.
"""
from __future__ import annotations

import collections
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import threading
import time

from oc_telemetry import mark_live

SCHEMA = 1
MAX_SIDS = 40
RUN_SECONDS = 60.0
DEMAND_SECONDS = 120.0
CHILD_SECONDS = 120.0
TERM_GRACE_SECONDS = 10.0
OC_SH = Path(__file__).resolve().parents[1] / "scripts" / "oc.sh"


# @beacon[
#   id=opc-pane@PaneTelemetry,
#   slice_labels=opc-pane,opc-host-callers,
#   kind=ast,
#   comment=GET /api/telemetry is a memo lookup plus pure live marking, with no source I/O. One supervisor runs a niced pane-batch child at most once a minute for recent demand; streamed answers replace memos, and a 120 s deadline with 10 s TERM grace frees the slot while preserving finished answers and prioritizing unfinished keys.,
# ]
class PaneTelemetry:
    def __init__(self, clock=time.time, start=None, *, monotonic=time.monotonic, popen=None):
        self.clock, self.monotonic = clock, monotonic
        self.popen = popen or subprocess.Popen
        self.start = start or (lambda work: threading.Thread(target=work, name="pane-telemetry", daemon=True).start())
        self.lock = threading.Lock()
        self.ready = threading.Condition(self.lock)
        self.memo: dict = {}                         # key -> (child's signature, last answer)
        self.requested: dict = {}                    # key -> last demand, monotonic seconds
        self.unfinished: list = []                   # stopped run's keys, in its original order
        self.worker = False
        self.child = None
        self.last_run = None

    # ---- requests
    # @beacon[
    #   id=opc-pane@PaneTelemetry.program,
    #   slice_labels=opc-pane,opc-host-callers,
    #   kind=ast,
    #   comment=Register program demand and answer its last child-produced memo with computedAt immediately, or computing when cold. No inventory, signature, probe, file or database read runs here; live marking is a pure projection of the memo and the clock.,
    # ]
    def program(self, core: str) -> dict:
        prog = f"[ap:{core}]"
        r = self._submit(("p", prog))
        base = {"schemaVersion": SCHEMA, "backend": "telemetry", "program": prog, "asOf": self.clock()}
        failure = {"failure": r["failure"]} if r and r.get("failure") else {}
        if r is None or "sessions" not in r:
            return {**base, "status": "computing", "sessions": {}, "computing": ["program"], **failure}
        now = int(self.clock() * 1000)
        return {**base, "status": "complete", "computedAt": r["computedAt"], "rollup": r.get("rollup"),
                "problems": r.get("problems", []), **failure,
                "sessions": {sid: mark_live(e, now) for sid, e in r["sessions"].items()}}

    def sessions(self, sids: list[str]) -> dict:
        r = self._submit(("s", tuple(sorted(sids))))
        now = int(self.clock() * 1000)
        complete = r is not None and "sessions" in r
        return {"schemaVersion": SCHEMA, "backend": "telemetry", "program": None, "asOf": self.clock(),
                "status": "complete" if complete else "computing",
                "sessions": {sid: mark_live(e, now) for sid, e in r["sessions"].items()} if complete else {},
                "computing": [] if complete else list(sids),
                "problems": r.get("problems", []) if r else [],
                **({"computedAt": r["computedAt"]} if complete else {}),
                **({"failure": r["failure"]} if r and r.get("failure") else {})}

    def _submit(self, key) -> dict | None:
        start = False
        with self.ready:
            self.requested[key] = self.monotonic()
            hit = self.memo.get(key)
            if not self.worker:
                self.worker = True
                start = True
            self.ready.notify_all()
        if start:
            self.start(self._run)
        return hit[1] if hit else None

    # ---- the supervisor: process I/O and scheduling only
    def _run(self):
        while True:
            with self.ready:
                now = self.monotonic()
                self.requested = {key: at for key, at in self.requested.items() if now - at <= DEMAND_SECONDS}
                if not self.requested:
                    self.worker = False
                    return
                delay = 0.0 if self.last_run is None else RUN_SECONDS - (now - self.last_run)
                if delay > 0:
                    self.ready.wait(timeout=delay)
                    continue
                keys = dict.fromkeys([key for key in self.unfinished if key in self.requested] + list(self.requested))
                requests = [{"key": key, "signature": self.memo[key][0] if key in self.memo else None}
                            for key in keys]
                self.last_run = now
            self._answer(requests)

    @staticmethod
    def _key(wire):
        kind, name = wire
        return kind, tuple(name) if kind == "s" else name

    def _accept(self, line, unfinished):
        """Publish one complete child line without holding the request lock while decoding it."""
        row = json.loads(line)
        key = self._key(row["key"])
        if key not in unfinished:
            return
        with self.ready:
            hit = self.memo.get(key)
            if row.get("error"):
                answer = {**(hit[1] if hit else {}), "failure": {"at": self.clock(), "error": row["error"]}}
                self.memo[key] = (hit[0] if hit else None, answer)
            elif row.get("unchanged"):
                if hit is None or "sessions" not in hit[1] or hit[0] != row["signature"]:
                    raise ValueError("Telemetry child skipped a key without a matching memo")
                self.memo[key] = (hit[0], {name: value for name, value in hit[1].items() if name != "failure"})
            else:
                answer = row["answer"]
                if not isinstance(answer["sessions"], dict) or "computedAt" not in answer:
                    raise ValueError("Telemetry child returned an invalid answer")
                self.memo[key] = (row["signature"], answer)
            unfinished.pop(key)
            self.ready.notify_all()

    @staticmethod
    def _signal(child, sig):
        try:
            os.killpg(child.pid, sig)
        except ProcessLookupError:
            pass

    def _answer(self, requests):
        """Run the one batch child, streaming its finished lines through the 120 s plus 10 s bound."""
        unfinished = collections.OrderedDict((self._key(row["key"]), None) for row in requests)
        child, error, stdout, stderr = None, None, bytearray(), bytearray()
        selector = selectors.DefaultSelector()
        try:
            child = self.popen(["nice", "-n", "10", "bash", str(OC_SH), "telemetry", "--pane-batch", "--json"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               start_new_session=True)
            deadline = time.monotonic() + CHILD_SECONDS
            with self.ready:
                self.child = child
                self.ready.notify_all()
            payload = json.dumps({"requests": requests}, ensure_ascii=False).encode("utf-8")
            written, terminated, killed = 0, None, False
            for pipe, events in ((child.stdin, selectors.EVENT_WRITE),
                                 (child.stdout, selectors.EVENT_READ), (child.stderr, selectors.EVENT_READ)):
                os.set_blocking(pipe.fileno(), False)
                selector.register(pipe, events)
            while selector.get_map() or child.poll() is None:
                now = time.monotonic()
                if terminated is None and now >= deadline:
                    error = "Telemetry child exceeded 120 s"
                    self._signal(child, signal.SIGTERM)
                    terminated = now
                elif terminated is not None and not killed and now - terminated >= TERM_GRACE_SECONDS:
                    self._signal(child, signal.SIGKILL)
                    killed = True
                bound = deadline if terminated is None else terminated + TERM_GRACE_SECONDS
                for selected, _events in selector.select(timeout=max(0.0, min(0.2, bound - now)) if not killed else 0.2):
                    pipe = selected.fileobj
                    if pipe is child.stdin:
                        try:
                            written += os.write(pipe.fileno(), payload[written:written + 65536])
                        except BrokenPipeError:
                            written = len(payload)
                        if written == len(payload):
                            selector.unregister(pipe)
                            pipe.close()
                        continue
                    chunk = os.read(pipe.fileno(), 65536)
                    if not chunk:
                        selector.unregister(pipe)
                        pipe.close()
                        continue
                    if pipe is child.stderr:
                        stderr.extend(chunk)
                        continue
                    stdout.extend(chunk)
                    while b"\n" in stdout:
                        line, _, rest = stdout.partition(b"\n")
                        stdout = bytearray(rest)
                        if line:
                            self._accept(line, unfinished)
            code = child.wait()
            if stdout.strip():
                self._accept(stdout, unfinished)
            if code and error is None:
                error = stderr.decode("utf-8", errors="replace").strip() or f"Telemetry child exited with status {code}"
            if unfinished and error is None:
                error = "Telemetry child ended without answering every requested key"
        except Exception as exc:  # noqa: BLE001 — keep old memos and free the only slot on a failed run
            error = str(exc) or type(exc).__name__
        finally:
            if child is not None:
                if child.poll() is None:
                    self._signal(child, signal.SIGKILL)
                child.wait()
                for pipe in (child.stdin, child.stdout, child.stderr):
                    if pipe is not None:
                        pipe.close()
            selector.close()
            with self.ready:
                self.child = None
                self.unfinished = list(unfinished)
                if error:
                    for key in unfinished:
                        hit = self.memo.get(key)
                        answer = {**(hit[1] if hit else {}), "failure": {"at": self.clock(), "error": error}}
                        self.memo[key] = (hit[0] if hit else None, answer)
                self.ready.notify_all()
