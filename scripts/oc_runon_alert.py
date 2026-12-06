#!/usr/bin/env python3
"""One tap alert: retain a compact receipt, capture it, and notify the current Claude Manager once.

Run through oc.sh runon_alert --parent HANDLE; JSON arrives on stdin. No polling,
throttle, retry queue, session launch, restart or automatic cleanup enablement.
A payload whose flagged fields are all short joins (join path alone, no glue) is
captured without the Manager notice; glue or any unclassified field notifies.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time
import uuid

from claude_headless.client import Client, SOCKET_PATH
from claude_headless.manager_notice import bounded_notice, notice_value

SKIPPED_NOTICE = "notice skipped: short joins only"


def short_joins_only(payload: dict) -> bool:
    """True only when every flagged field triggered on the join path alone.

    The detector emits ``glue`` beside each hit: a field is small exactly when
    that class is False (the dense-prose path did not fire). A missing, unknown
    or unparseable class, a non-dict hit, or an empty hit list counts as glue,
    so such payloads still notify.
    """
    hits = payload.get("hits") or []
    return bool(hits) and all(isinstance(hit, dict) and hit.get("glue") is False for hit in hits)


def alert_text(payload: dict) -> str:
    label = "TEST" if payload.get("label") == "TEST" else "DETECTION"
    model = payload.get("model")
    if isinstance(model, dict):
        model = f"{model.get('providerID', 'unknown')}/{model.get('id', 'unknown')}"
    lines = [f"RUN-ON TAP {label} — automated observation, not a new instruction from Dan.",
             "The write proceeds. This alert alone does not prove a transport or model fault.",
             f"Session: {notice_value(payload.get('session'), 120)}",
             f"Model: {notice_value(model, 160)}",
             f"Tool: {notice_value(payload.get('tool'))}; operation: {notice_value(payload.get('verb'))}",
             f"Target: {notice_value(payload.get('target'))}",
             f"Call: {notice_value(payload.get('call'), 160)}; message: {notice_value(payload.get('message'), 160)}"]
    for hit in (payload.get("hits") or [])[:3]:
        lines.extend([f"Field: {notice_value(hit.get('field'))}", "Excerpt (verbatim):",
                      "```text", str(hit.get("excerpt") or "")[:280], "```"])
    lines.append("This is the labelled installation proof; no incident response is needed." if label == "TEST" else
                 "Inspect this write and tell Dan if glue recurred despite the upstream fixes. Do not repeat or repair the write automatically.")
    return bounded_notice("\n".join(lines))


async def capture(parent: str, text: str, label: str) -> str:
    from oc_common import WorkflowyHTTP, note_json
    async with WorkflowyHTTP() as wf:
        response = note_json(await wf.call("anchor", "point.capture", {
            "parent_handle": parent, "name": f"🚨 Run-on tap {label.lower()}", "content": text, "ap_id": "auto",
            "record_kind": "note"}))
    if not response or response.get("success") is not True:
        raise RuntimeError("The tap alert capture was not acknowledged")
    detail = response.get("detail") or response
    handle = detail.get("ap_id") or detail.get("uuid")
    if not handle:
        raise RuntimeError("The tap alert capture returned no handle")
    return handle


def notify_manager(text: str, client=None) -> dict:
    """Use the same current-Manager recency and exact steer receipts as native notices.

    Doorbells only wake their own waiter; they cannot deliver an unsolicited tap.
    A native steer does, including mid-turn, without resuming or interrupting work.
    """
    client = client or Client(os.environ.get("OC_CLAUDE_HOST_SOCKET") or SOCKET_PATH)
    deadline = time.monotonic() + 15
    call = lambda method, **params: client.request(method, deadline=deadline, **params)
    # The Managers only (inventory by role, any age), through this same 15-second adapter; never every record.
    from oc_claude_view import asked_rows
    records = asked_rows(call, "role", ["Manager"])
    from claude_headless.quota_wake import primary_session
    primary = primary_session()   # the primary role's holder (Seats, spec D0GOY0 §12.4): one election, not a second
    manager = next((r for r in records or [] if primary and primary in (r.get("execution_id"), r.get("native_uuid"))),
                   None)
    if manager is None:
        raise RuntimeError("The primary is not a registered Claude Manager now; the alert remains in Workflowy")
    eid, mid = manager["execution_id"], str(uuid.uuid4())
    # One Send only. On an ambiguous reply ask for that UUID's receipt, never resend.
    try:
        receipt = call("steer", execution_id=eid, generation=manager["generation"], mid=mid,
                       submitted=text, original=text)
    except Exception as error:
        try:
            receipt = call("receipt", execution_id=eid, message_uuid=mid)
        except Exception:
            receipt = None
        if receipt is None:
            return {"status": "delivery unknown", "recipient": eid, "message_uuid": mid, "error": str(error)[:300]}
    observed = isinstance(receipt, dict) and (any(receipt.get(key) for key in ("queued", "acknowledged", "delivered", "started", "completed"))
                                              or receipt.get("status") in ("accepted", "queued", "written", "sent", "sending"))
    if isinstance(receipt, dict) and receipt.get("status") in ("uncertain", "cancelled", "withheld", "released"):
        observed = False
    return {"status": "notice accepted" if observed else "delivery unknown", "recipient": eid,
            "message_uuid": mid, "receipt": receipt}


# @beacon[
#   id=opc-runon@publish_alert,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Retains one compact detection receipt, sends one exact-UUID steer to the current native Manager only when a flagged field is glue or unclassified (short joins alone are captured silently), then captures an Anchor Point; failures stay visible without delaying the source write or adding a queue.,
# ]
async def publish_alert(payload: dict, parent: str, root: Path, capture_fn=capture, notify_fn=notify_manager) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    alert_id = str(uuid.uuid4())
    path = root / f"{alert_id}.json"
    text = alert_text(payload)
    record = {"alert_id": alert_id, "detected_at": datetime.now(timezone.utc).isoformat(),
              "source": payload, "text": text, "parent": parent, "status": "alert started"}
    def save():
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    save()
    if payload.get("label") == "TEST" or not short_joins_only(payload):
        try:
            record["notice"] = await asyncio.to_thread(notify_fn, bounded_notice(text, footer=f"Local alert receipt: {path}"))
        except Exception as error:
            record["notice"] = {"status": "notice failed", "error": str(error)[:300]}
    else:
        # Small category only: the Manager is not woken for trivialities; the
        # capture below still lands, so the detection stays reviewable.
        record["notice"] = {"status": SKIPPED_NOTICE}
    record["status"] = record["notice"]["status"]
    save()
    try:
        record["anchor"] = await capture_fn(parent, text, "test" if payload.get("label") == "TEST" else "detection")
    except Exception as error:
        record["capture_error"] = str(error)[:300]
    save()
    return {"receipt_path": str(path), **record}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", required=True)
    args = parser.parse_args(argv)
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "opencode-companion/runon-alerts"
    record = asyncio.run(publish_alert(json.load(sys.stdin), args.parent, root))
    print(json.dumps({key: record.get(key) for key in ("alert_id", "status", "anchor", "receipt_path", "notice")}))
    if record["status"] not in ("notice accepted", SKIPPED_NOTICE):
        print(f"Run-on tap notice was not confirmed; inspect {record['receipt_path']}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
