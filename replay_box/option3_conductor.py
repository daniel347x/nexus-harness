"""The Option 3 Conductor's local transport and its two evidence-backed deliveries."""
from __future__ import annotations

import http.server
import json
import re
import threading
import time
import uuid

from replay_box.common import WORKER_SID, arm_text
from replay_box.option3_kit import PROGRAM

PORT = 4099
LATER_ANSWER = "Noted. Carry on within your prompt; I have nothing to add."


def native_send(api, sid: str, message: dict, *, delivery: str, text: str | None = None) -> dict:
    """Use the native prompt route, keeping the archived sender stamp and acquiring a fresh message ID."""
    code, payload = api.call("POST", f"/api/session/{sid}/prompt",
                             {"text": message["text"] if text is None else text,
                              "delivery": delivery, "metadata": message["metadata"]}, timeout=30)
    if code != 200:
        raise RuntimeError(f"native {delivery} delivery returned HTTP {code}")
    return (payload.get("data") or payload)


def steer_witness(raw: str) -> tuple[str, str]:
    """Separate the #51 synthetic shell wrapper's archived input and actual CLI stdout."""
    command, stdout = raw.split('\nEOF">\n', 1)
    question = command.split("<<'EOF'\n", 1)[1]
    if not stdout.endswith("\n</shell>"):
        raise ValueError("the archived steer receipt has no shell close")
    return question, stdout.removesuffix("\n</shell>")


def steer_receipt(raw: str, question: str, worker: str, *, receipt: str | None = None, dry: bool = False) -> str:
    old_question, stdout = steer_witness(raw)
    # Substitute the old sender ID before echoing any user-supplied text.
    stdout = stdout.replace(old_question, "\0", 1).replace(WORKER_SID, worker).replace("\0", question, 1)
    if receipt is not None:
        stdout = re.sub(r"(?<=Claude echoed message )[0-9a-f-]{36}", receipt, stdout, count=1)
    if dry:
        # The cut prints the record home on a dry run, even without --record. The local view has no Working notes dock.
        stdout = stdout.replace("\n  sid:", f"\n  record: in {PROGRAM}\n  sid:", 1)
        stdout = stdout.split("✅ acknowledged:", 1)[0] + (
            "DRY RUN — nothing sent, nothing written. A real run would send now and confirm Claude's acknowledgement.\n")
    return stdout


def asks_a_question(text: str) -> bool:
    """An --asks steer may be a report, not a request. Respond to an explicit question or request for a reply."""
    return "?" in text or bool(re.search(
        r"\b(?:please|can you|could you|would you)\s+(?:confirm|tell|advise|decide|reply|say|answer|clarify|let me know)\b",
        text, re.I))


# @beacon[
#   id=option3_conductor@ScriptedConductor,
#   slice_labels=oc-replay-box,
#   kind=ast,
#   comment=Owns the scheduled archived addition and one sequence of answers across native steers and terminal asks; pending deliveries keep the worker session open.,
# ]
class ScriptedConductor:
    """One run-local Conductor: the timed addition and both question routes share one delivery owner."""

    def __init__(self, api, sid: str, arm: str, launch: dict, out):
        self.api, self.sid, self.arm, self.launch, self.out = api, sid, arm, launch, out
        self.lock = threading.RLock()
        self.receipts = {}
        self.questions = 0
        self.timers = []
        self.failure = None
        self.addition_pending = False
        self.worker_replies_pending = 0
        self.started = time.monotonic()
        self.http = None

    def event(self, kind: str, **values) -> None:
        with self.lock, (self.out / "conductor.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"kind": kind, "elapsed_ms": round((time.monotonic() - self.started) * 1000),
                                **values}, ensure_ascii=False) + "\n")

    def schedule(self, delay, fn, *args) -> None:
        def act():
            try:
                fn(*args)
            except Exception as e:
                self.failure = e
                self.event("delivery_failed", error=str(e))

        t = threading.Timer(delay, act)
        t.daemon = True
        self.timers.append(t)
        t.start()

    def arm_addition(self) -> None:
        self.started = time.monotonic()
        self.addition_pending = True
        self.schedule(self.launch["addition_after_ms"] / 1000, self.addition)

    def has_pending_delivery(self) -> bool:
        with self.lock:
            return self.addition_pending or self.worker_replies_pending > 0

    def addition(self) -> None:
        (self.out / "addition-ready").touch()
        m = self.launch["addition"]
        result = native_send(self.api, self.sid, m, delivery="steer")
        self.event("addition", original=m["id"], delivered=result.get("id"))
        with self.lock:
            self.addition_pending = False

    def reply(self, text: str, sequence: int) -> None:
        try:
            m = self.launch["first_steer"]
            if sequence != 1:
                header, _, rest = m["text"].partition(" writes: ")
                footer = rest[rest.index("\n\n(Direct steer"):]
                text = f"{header} writes: {text}{footer}"
            result = native_send(self.api, self.sid, m, delivery="steer", text=text)
            self.event("native_reply", sequence=sequence, original=m["id"], delivered=result.get("id"))
        finally:
            with self.lock:
                self.worker_replies_pending -= 1

    def action(self, payload: dict) -> dict:
        """Admit a legitimate ask or a steer receipt; status-only sends and dry runs consume no answer."""
        kind = payload["kind"]
        if kind in ("answer", "receipt"):
            return self.receipts.get(payload["receipt"]) or {}
        if kind == "refused":
            self.event(kind, script=payload["script"], verb=payload["verb"])
            return {}
        if kind not in ("steer", "ask") or payload.get("caller") != self.sid:
            raise ValueError("no such sender or Conductor operation")
        question = payload["text"]
        dry = kind == "steer" and payload.get("dry", False)
        asking = not dry and (kind == "ask" or asks_a_question(question))
        with self.lock:
            sequence = None
            if asking:
                self.questions += 1
                sequence = self.questions
            answer = arm_text(self.launch["first_steer"]["text"], self.arm) if sequence == 1 else LATER_ANSWER
            receipt = str(uuid.uuid4())
            if kind == "steer" and sequence == 1:
                witness = steer_witness(self.launch["first_steer_receipt"])[1]
                receipt = re.search(r"Claude echoed message ([0-9a-f-]{36})", witness)[1]
            self.event(kind, sequence=sequence, question=question, receipt=receipt, dry=dry)
            if kind == "steer":
                output = steer_receipt(self.launch["first_steer_receipt"], question, self.sid,
                                       receipt=receipt, dry=dry)
                if asking:
                    self.worker_replies_pending += 1
                    self.schedule(self.launch["first_steer_after_receipt_ms"] / 1000, self.reply, answer, sequence)
                return {"stdout": output}
            self.receipts[receipt] = {"receipt": receipt, "original": payload["composed"], "text": answer, "kind": "send"}
            return {"receipt": receipt}

    def listen(self) -> None:
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                try:
                    payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    data = owner.action(payload)
                    status = 200
                except (ValueError, KeyError, TypeError):
                    data, status = {"error": "no such Conductor operation"}, 400
                body = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self) -> None:
        for timer in self.timers:
            timer.cancel()
        if self.http is not None:
            self.http.shutdown()
            self.http.server_close()
