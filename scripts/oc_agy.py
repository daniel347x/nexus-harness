"""Ordinary seat adapter for fresh Antigravity workers in the existing local host.

The host owns native execution, readiness, receipts, delivery and phase. This module
only calls the locked additive ABI and formats it; it never parses native history,
composes doctrine, starts a service, retries a possible Send or supervises a process.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Callable

import oc_backend
from oc_backend import SeatError, EXIT_ERROR, EXIT_RUNNING, EXIT_ATTENTION, EXIT_UNKNOWN, EXIT_NO_HOST
from seat_turn import TurnEnd, PHASES

HINT = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_seat.sh"


def connect(*, wait: bool = True):
    """Use the existing host transport; capability, not a binary version, selects this ABI."""
    host = oc_backend.connect(require_seats=False, wait=wait)
    if not supported(host):
        raise SeatError("❌ the running host does not expose the fresh Antigravity worker interface. "
                        "Nothing started; the integration owner activates the host, not this command.", EXIT_NO_HOST)
    return host


def supported(host) -> bool:
    return bool((host.health or {}).get("antigravity_interface"))


def call(host, operation: str, **params):
    """The one section 1.4 method, with no transport-only parameters in the payload."""
    return host.call("antigravity", operation=operation, **params)


def records(host, **params) -> list[dict]:
    rows = call(host, "list", **params)
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise SeatError("❓ Antigravity inventory is unavailable or malformed, not an empty list", EXIT_UNKNOWN)
    return rows


def exact_id(handle: str) -> str | None:
    h = str(handle or "").strip().strip("`'\"").lower()
    if h.startswith("agy-") and oc_backend._CANONICAL.fullmatch(h[4:]):
        return h
    return None


def resolve_id(handle: str, host) -> str:
    """Exact host UUID or unique explicit agy- prefix, never a native UUID or fuzzy match."""
    if eid := exact_id(handle):
        return eid
    h = str(handle or "").strip().strip("`'\"").lower()
    flat = h[4:].replace("-", "") if h.startswith("agy-") else ""
    if not re.fullmatch(r"[0-9a-f]{8,}", flat):
        raise SeatError(f"❌ {handle!r}: use an exact agy- host id or agy- plus at least 8 hex characters")
    hits = sorted({r["execution_id"] for r in records(host)
                   if exact_id(r.get("execution_id")) and r["execution_id"][4:].replace("-", "").startswith(flat)})
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise SeatError(f"❌ no Antigravity host session matches {handle!r}")
    raise SeatError(f"❌ {handle!r} is ambiguous; give more characters:\n" + "\n".join(f"   {i}" for i in hits))


def state(host, eid: str) -> dict | None:
    record = call(host, "state", execution_id=eid)
    if record is not None and (not isinstance(record, dict) or record.get("execution_id") != eid):
        raise SeatError(f"❓ {eid}: host state has an unmatched identity", EXIT_UNKNOWN)
    return record


def new_execution_id() -> str:
    return "agy-" + str(uuid.uuid4())


def receipt_state(receipt: dict) -> str:
    """Native consumption is separate from durable admission and an eventual response."""
    if receipt.get("completed"):
        return "completed"
    if receipt.get("consumed"):
        return "consumed"
    return str(receipt.get("status") or "unknown")


def matched_receipt(receipt, eid: str, mid: str, text: str) -> dict:
    """A durable input receipt must bind this UUID to the exact recorded bytes."""
    if (not isinstance(receipt, dict) or receipt.get("message_uuid") != mid
            or receipt.get("execution_id", eid) != eid
            or receipt.get("original") != text or receipt.get("submitted") != text):
        raise SeatError(f"❓ {eid}: no exact input receipt for {mid}; Send was NOT repeated",
                        EXIT_UNKNOWN, lost=True)
    return receipt


# @beacon[
#   id=oc-agy@deliver,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Submit the one recorded input UUID through the existing host ABI. After a possible write query that exact receipt and never repeat Send.,
# ]
def deliver(host, eid: str, generation: int, text: str, message_uuid: str, stamp=None) -> dict:
    """Durable admission is not native consumption; a lost reply is receipt-only recovery."""
    try:
        receipt = call(host, "send", execution_id=eid, generation=generation, message_uuid=message_uuid,
                       original=text, submitted=text, **({"stamp": stamp} if stamp is not None else {}))
    except SeatError as error:
        if not error.lost:
            raise
        try:
            receipt = call(host, "receipt", execution_id=eid, message_uuid=message_uuid)
        except SeatError:
            receipt = None
        if receipt is None:
            raise SeatError(f"❓ {eid}: first input {message_uuid} has an unknown Send outcome. Send was NOT repeated; "
                            "finish_first_input reconciles this same id and UUID.", EXIT_UNKNOWN, lost=True) from None
    return matched_receipt(receipt, eid, message_uuid, text)


def wait_ready(host, eid: str, *, sleep: Callable = time.sleep, poll: float = 0.25) -> dict:
    """Observe the same registered launch until native setup/readback is ready; no turn deadline."""
    while True:
        record = state(host, eid)
        if record is None:
            raise SeatError(f"❌ no Antigravity host session {eid}")
        if record.get("ready") is True:
            return record
        phase = record.get("phase") or "unknown"
        if phase in ("attention", "unknown", "gone"):
            raise SeatError(f"❓ {eid}: setup {phase}: {record.get('reasons') or 'read the retained host record'}",
                            EXIT_ATTENTION if phase == "attention" else EXIT_UNKNOWN)
        sleep(poll)


def _turn_end(eid: str, *, host=None, record=None, receipt=None) -> TurnEnd:
    """Project the host phase verbatim; never infer lifecycle from a socket or silence."""
    try:
        if record is None:
            host = host or connect(wait=False)
            eid = resolve_id(eid, host)
            record = state(host, eid)
        if record is None:
            return TurnEnd("gone", reasons=("No such Antigravity host record.",))
        if record.get("execution_id") != eid:
            return TurnEnd("unknown", reasons=("The supplied host record belongs to another execution.",))
        phase = record.get("phase")
        phase = phase if phase in PHASES else "unknown"
        reasons = record.get("reasons") or []
        if isinstance(reasons, str):
            reasons = [reasons]
        error = record.get("terminal_error")
        return TurnEnd(phase, error if isinstance(error, dict) else None, tuple(map(str, reasons)),
                       {"record": record, "receipt": receipt})
    except (SeatError, OSError) as error:
        return TurnEnd("unknown", reasons=(str(error),))


def delivery_lines(record: dict) -> list[str]:
    """Keep the complete host delivery report visible, including missing coverage and proof facts."""
    report = record.get("delivery")
    return ["delivery: " + (json.dumps(report, ensure_ascii=False, sort_keys=True)
                            if report is not None else "unknown; no host delivery report")]


# @beacon[
#   id=oc-agy@socket_occupied,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Project ordinary socket occupancy from the host's independent ownership turn task wake response and input facts, retaining live attention owners while releasing positively settled attention or done records.,
# ]
def socket_occupied(record: dict) -> bool:
    """Project socket occupancy, not lifecycle: attention can coexist with a live writer.

    Release needs the host's positive idle/empty work facts and known ownership.
    This performs no native observation, recovery or phase transition.
    """
    if record.get("owner") not in ("owned", "gone") or record.get("durability") != "verified":
        return True
    tasks = record.get("tasks") or {}
    if not isinstance(tasks, dict):
        return True
    pending = record.get("pending_inputs", record.get("pending_message_uuids"))
    return not (
        record.get("own_turn") == "idle" and not record.get("active_response")
        and isinstance(pending, list) and not pending and not record.get("pending_message_uuids")
        and tasks.get("coverage") == "complete" and tasks.get("items") == []
        and record.get("wake_pending") is False and record.get("fully_idle") is True
    )


def result_boundary(eid: str, socket: str, message_uuid: str) -> dict:
    """The fresh assignment's output identity, retained with its existing input and launch labels."""
    return {"execution_id": eid, "socket": socket, "message_uuid": message_uuid,
            "marker": f"Result execution: {eid} · first input {message_uuid}"}


def result_instructions(boundary: dict) -> str:
    """Report attribution only, not another doctrine composer or a new task grant."""
    return ("When you land this assignment's ## Result or PARTIAL in your socket, put this exact attribution line "
            "immediately after its heading, before any title, gate record or human link:\n"
            + boundary["marker"] + "\n"
            "Append a new current result section and preserve earlier reports as history. This line identifies "
            "this execution and first input; it adds no task or write permission.")


# @beacon[
#   id=oc-agy@collection,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Qualify native done with required delivery and a landed socket Result attributed to the exact execution and first input stored at launch; prior reports and unrelated note edits cannot complete the current assignment.,
# ]
def collection(record: dict, *, read=None) -> tuple[int, str]:
    """Native done additionally needs this assignment's attributed Result, never an older socket marker."""
    delivery = record.get("delivery")
    if delivery is None:
        return EXIT_UNKNOWN, "Required delivery coverage is unavailable."
    if not isinstance(delivery, dict) or type(delivery.get("required_incomplete")) is not bool:
        return EXIT_UNKNOWN, "Required delivery status is unavailable."
    if delivery["required_incomplete"]:
        return EXIT_ATTENTION, "Required tool delivery is incomplete; inspect the retained delivery report."
    socket = record.get("socket")
    if not socket:
        return EXIT_ATTENTION, "The quick worker has no recorded socket."
    try:
        raw = (record.get("labels") or {}).get("result_boundary")
        boundary = json.loads(raw) if isinstance(raw, str) else None
        expected = result_boundary(record["execution_id"], socket, record["last_input_uuid"])
        if boundary != expected or not record["last_input_uuid"]:
            raise ValueError("The launch boundary does not match this execution and input.")
    except (KeyError, TypeError, ValueError):
        return EXIT_UNKNOWN, "The current execution/input Result boundary is unavailable; old reports remain history."
    import oc_socket_wait
    try:
        note = (read or oc_socket_wait.read_socket)(socket)
    except Exception as error:
        return EXIT_UNKNOWN, f"The socket Result could not be read ({error})."
    mark = oc_socket_wait.landed(note)
    if mark is None:
        return EXIT_ATTENTION, "Native work ended without a current socket Result or PARTIAL."
    # Attribution must be the first content after the actual landed heading, not
    # an old Result's quoted example, a source citation or an unrelated note edit.
    first = next((line.strip() for line in note.splitlines()[mark[1] + 1:] if line.strip()), None)
    if first != boundary["marker"]:
        return EXIT_ATTENTION, "Native work ended without a Result attributed to this execution and first input."
    return 0, oc_socket_wait.result_tail(note, mark[1], len(note))


# @beacon[
#   id=oc-agy@wait,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Observe the host phase through ordinary seat wait. Native done additionally needs the current execution/input attributed socket Result and complete required delivery; attention never certifies owner release and viewer expiry never stops native work.,
# ]
def wait(execution_id: str, *, max_s: float = 540, host=None, out=print, poll: float = 5,
         sleep=time.sleep, clock=time.monotonic, superseded=None, tail=1500, result_text=None, terminal=None) -> int:
    start, eid, seen = clock(), exact_id(execution_id), None
    while True:
        if superseded and (line := superseded()):
            out(line)
            return oc_backend.EXIT_HANDED_OVER
        record = None
        try:
            host = host or connect(wait=False)
            eid = eid or resolve_id(execution_id, host)
            record = state(host, eid)
            turn = _turn_end(eid, record=record, host=host) if record is not None else TurnEnd("gone")
        except (SeatError, OSError) as error:
            if isinstance(error, SeatError) and error.exit_code == EXIT_ERROR:
                out(str(error))
                return EXIT_ERROR
            turn = TurnEnd("unknown", reasons=(str(error),))
            host = None
        phase = turn.phase
        if phase == "gone":
            out(f"❌ no Antigravity host session {eid or execution_id}")
            return EXIT_ERROR
        if record:
            report = "\n".join(delivery_lines(record))
            if report != seen:
                out(report)
                seen = report
        if phase == "done":
            code, text = collection(record)
            out(f"{'✅' if code == 0 else '❓' if code == EXIT_UNKNOWN else '⚠️'} {eid} "
                f"{'done' if code == 0 else 'UNKNOWN' if code == EXIT_UNKNOWN else 'NEEDS ATTENTION'}")
            out(text[-tail:] if code == 0 else text)
            if result_text is not None and code == 0:
                result_text.append(text)
            return code
        if phase == "attention":
            out(f"⚠️ {eid} NEEDS ATTENTION: {'; '.join(turn.reasons)}")
            if terminal is not None:
                terminal["reason"] = "; ".join(turn.reasons) or "Native work needs attention."
            return EXIT_ATTENTION
        if clock() - start >= max_s:
            code = EXIT_UNKNOWN if phase == "unknown" else EXIT_RUNNING
            out(f"{'❓ UNKNOWN' if code == EXIT_UNKNOWN else '⏳ Still ' + phase}: {eid or execution_id}"
                f" · {'; '.join(turn.reasons)}; re-arm `{HINT} wait {eid or execution_id} --max {max_s:.0f}`. "
                "Native work was not stopped.")
            return code
        sleep(max(0, min(poll, max_s - (clock() - start))))


def info(execution_id: str, *, host=None, out=print, tail=1500) -> dict:
    host = host or connect(wait=False)
    eid = resolve_id(execution_id, host)
    record = state(host, eid)
    if record is None:
        raise SeatError(f"❌ no Antigravity host session {eid}")
    out(f"{eid} · {record.get('phase') or 'unknown'} · native id {record.get('native_session_id') or 'unknown'}")
    out(f"socket {record.get('socket')} · generation {record.get('generation')} · cwd {record.get('cwd')}")
    for key in ("reasons", "choices", "hook_coverage", "last_input_uuid", "pending_message_uuids", "work", "usage"):
        out(f"{key}: {json.dumps(record.get(key), ensure_ascii=False)}")
    for line in delivery_lines(record):
        out(line)
    try:
        out("context: " + json.dumps(call(host, "context", execution_id=eid, generation=record["generation"]),
                                    ensure_ascii=False, sort_keys=True))
    except SeatError as error:
        out(f"context: unknown ({error})")
    if record.get("phase") not in ("done", "attention", "gone"):
        import oc_doorbell
        out(oc_doorbell.seat_wake_line(eid, oc_doorbell.ONLY_LOOKS))
    return record


def sessions_on_socket(socket: str, *, host=None) -> list[dict]:
    host = host or oc_backend.connect(require_seats=False, wait=False)
    if not supported(host):
        return []  # An older host has no native records; do not send it an unknown method.
    return sorted([r for r in records(host, socket=socket) if oc_backend.same_socket(r.get("socket"), socket)],
                  key=lambda r: r.get("created_at") or r.get("first_launched_at") or 0, reverse=True)


def deferred(handle: str, operation: str, *, out=print) -> int:
    """Retain the original identity and evidence; later public attachment is not a backend fallback."""
    out(f"Antigravity public {operation} is deferred: this first release supports fresh quick workers. "
        f"The existing id {handle}, socket Result and host evidence are retained. Nothing was replaced, replayed "
        f"or sent to another backend; inspect `{HINT} info {handle}`.")
    return EXIT_ERROR
