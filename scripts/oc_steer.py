#!/usr/bin/env python3
"""oc_steer.py — send a `Dan rules:` / `Dan asks:` relay into a program's live Conductor session.

    python scripts/oc_steer.py "[ap:PROG]" --file steer.md (--rules | --asks)
                               [--sid SID] [--session NNN [--remember]] [--record] [--dry-run]

What it does (the mechanics the Manager used to re-write as a one-off .py every time):
  1. reads the steer text from --file (or `--file -` for stdin) — never JSON on the command line
  2. resolves the live Conductor: the newest row of the program root's `sessions` registry whose
     opencode_session_id is live on the server (--sid overrides; a unique sid prefix is accepted)
  3. prints its status: busy → 'read at the worker's return' · idle → 'read now'
  4. composes  `Dan rules: ‹text›`  or  `Dan asks: ‹text›`  + ` (relayed by Manager-Session-NNN)`
     NNN from --session, else scripts/.oc_config.json → manager_session, else a prompt (never a guess)
  5. POST /session/{sid}/prompt_async (fire-and-forget; injected into a busy turn, read at the next step)
  6. GET /session/{sid}/message and confirms the newest user part is ours → prints 204 + confirmation
  --record  also captures the steer as an AP under the program root:
            `📨 Steer · ‹program› · for -NNN · ‹date›`, tagged #prog-steer--expand, so the ruling is not chat-only
  --dry-run prints everything (resolved sid, status, the exact message) and sends/writes nothing

Doctrine: [ap:8Z49BK] §Control (busy Conductors CAN be steered; a question is not authority — the
prefix is how the Conductor knows which it received) · [ap:8U33GB] §2 (confirm by GET, not by the 204).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time

from oc_common import (
    Workflowy,
    find_yaml_key,
    load_config,
    newest_live_row,
    note_json,
    oc_messages,
    oc_request,
    oc_sessions,
    oc_status,
    program_short_name,
    read_text_source,
    registry_rows,
    resolve_sid_prefix,
    save_config,
    sessions_by_id,
    today,
)

STEER_TAG = "prog-steer--expand"   # decision 1: a new prog-family row, not the brief family


def manager_session_number(args: argparse.Namespace) -> str:
    """--session → config file → prompt. Zero-padded to three digits. Never guessed."""
    raw = args.session
    source = "--session"
    if raw is None:
        cfg = load_config()
        raw = cfg.get("manager_session")
        source = "scripts/.oc_config.json"
    if raw is None:
        if not sys.stdin.isatty():
            raise SystemExit("Manager session number unknown: give --session NNN (or write it once with --remember); "
                             "stdin is not a terminal so I will not prompt")
        raw = input("Manager-Session number (e.g. 029): ").strip()
        source = "prompt"
        if not raw:
            raise SystemExit("no Manager session number given")
    try:
        n = int(str(raw).strip().lstrip("-"))
    except ValueError:
        raise SystemExit(f"Manager session number '{raw}' ({source}) is not an integer")
    nnn = f"{n:03d}"
    if args.remember:
        cfg = load_config()
        cfg["manager_session"] = nnn
        save_config(cfg)
        print(f"remembered manager_session={nnn} in scripts/.oc_config.json")
    return nnn


def compose(text: str, rules: bool, nnn: str) -> str:
    prefix = "Dan rules: " if rules else "Dan asks: "
    suffix = f"(relayed by Manager-Session-{nnn})"
    if "\n" in text:
        return f"{prefix}{text}\n\n{suffix}"
    return f"{prefix}{text} {suffix}"


async def resolve_conductor(program: str, explicit_sid: str | None, sessions: list[dict]) -> tuple[dict, str, str, dict | None]:
    """→ (session, root_name_line, program short name, registry row or None)."""
    by_id = sessions_by_id(sessions)
    root_name = ""
    row = None
    if explicit_sid:
        s = resolve_sid_prefix(explicit_sid, sessions)
        # still read the root (for --record naming); tolerate Workflowy being down
        try:
            async with Workflowy() as wf:
                root_name, _ = await wf.read_note(program)
        except Exception as e:  # noqa: BLE001
            print(f"(note: Workflowy root read failed, naming falls back to the handle: {str(e)[:120]})")
        return s, root_name, program_short_name(root_name, program), None
    async with Workflowy() as wf:
        root_name, root_note = await wf.read_note(program)
    rows = registry_rows(root_note)
    if not rows:
        raise SystemExit(f"{program}: no `sessions` registry rows in the root note — give --sid")
    row = newest_live_row(rows, by_id)
    if not row:
        listing = "\n".join(
            f"  -{int(r.get('number') or 0):03d} sid={r.get('opencode_session_id') or 'null'} state={r.get('state')}"
            for r in rows)
        raise SystemExit(f"{program}: no registry row has a LIVE OpenCode session:\n{listing}\n(give --sid to override)")
    return by_id[row["opencode_session_id"]], root_name, program_short_name(root_name, program), row


def confirm_delivery(sid: str, message: str, before_count: int, wait_s: float = 3.0) -> tuple[bool, int, str]:
    """GET the history; the newest USER message's text part must equal ours. → (ok, index, detail)."""
    deadline = time.time() + wait_s + 6
    msgs: list[dict] = []
    while time.time() < deadline:
        time.sleep(1.0)
        msgs = oc_messages(sid)
        if len(msgs) > before_count:
            break
    for idx in range(len(msgs) - 1, -1, -1):
        m = msgs[idx]
        if (m.get("info") or {}).get("role") != "user":
            continue
        texts = [p.get("text", "") for p in m.get("parts", []) if p.get("type") == "text"]
        joined = "\n".join(texts).strip()
        if joined == message.strip():
            return True, idx, f"newest user message #{idx} is ours ({len(joined)} chars)"
        return False, idx, f"newest user message #{idx} is NOT ours; it starts: {joined[:120]!r}"
    return False, -1, f"no user message found in {len(msgs)} messages"


async def record_steer(program: str, short: str, row: dict | None, sid: str, message: str, status: str,
                       delivered: str) -> str:
    """Capture the steer as an AP at the program root. Returns the tool's reply text (JSON)."""
    for_nnn = f"for -{int(row.get('number') or 0):03d}" if row else f"for {sid[:12]}"
    name = f"📨 Steer · {short} · {for_nnn} · {today()}"
    body = (
        f"# {name}\n\n"
        f"*Relayed by oc_steer.py · session `{sid}` · status at send: **{status}** · {delivered}*\n\n"
        f"{message}\n"
    )
    async with Workflowy() as wf:
        txt = await wf.call("anchor", "point.capture", {
            "parent_handle": program, "name": name, "content": body, "ap_id": "auto", "tags": [STEER_TAG],
        })
    return txt


async def run(args: argparse.Namespace) -> int:
    text = read_text_source(args.file)
    nnn = manager_session_number(args)
    message = compose(text, args.rules, nnn)

    try:
        sessions = oc_sessions()
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"OpenCode unavailable: {e}")
    session, root_name, short, row = await resolve_conductor(args.program, args.sid, sessions)
    sid = session["id"]
    status_ok, status = oc_status()
    st = status.get(sid, "idle") if status_ok else "unknown"
    when = {"busy": "read at the worker's return (injected into the active turn)",
            "idle": "read now",
            "unknown": "status endpoint unavailable"}.get(st, f"{st} — read at its next model step")

    print("=" * 96)
    print(f"STEER → {session.get('title') or '(untitled)'}")
    print(f"  program: {args.program}  ({short})" + (f"  registry row -{int(row.get('number') or 0):03d}" if row else "  [explicit --sid]"))
    print(f"  sid: {sid}  status={st} → {when}")
    print(f"  kind: {'Dan rules' if args.rules else 'Dan asks'} · relayed by Manager-Session-{nnn}" + (" · --record" if args.record else ""))
    print("-" * 96)
    print(message)
    print("-" * 96)

    if args.dry_run:
        print("DRY RUN — nothing sent, nothing written.")
        return 0

    before = len(oc_messages(sid))
    body: dict = {"parts": [{"type": "text", "text": message}]}
    model = session.get("model") or {}
    if model.get("providerID") and model.get("id"):   # pin the session's own model; never let a default decide
        body["model"] = {"providerID": model["providerID"], "modelID": model["id"]}
        if model.get("variant"):
            body["variant"] = model["variant"]
    code, resp = oc_request("POST", f"/session/{sid}/prompt_async", body)
    print(f"POST /session/{sid[:12]}…/prompt_async → {code}" + ("" if code == 204 else f"  {str(resp)[:300]}"))
    if code != 204:
        print("NOT confirmed — the server did not accept the send. Inspect before retrying; do not send twice blindly.")
        return 1
    ok, idx, detail = confirm_delivery(sid, message, before)
    print(("✅ delivered: " if ok else "❌ NOT confirmed: ") + detail)
    if not ok:
        return 1

    if args.record:
        try:
            reply = await record_steer(args.program, short, row, sid, message, st, detail)
            j = note_json(reply)
            if j and j.get("success") is False:
                print(f"❌ --record failed: {json.dumps(j.get('error'))[:300]}")
                return 1
            handle = ""
            if j:
                handle = find_yaml_key(j, "ap_id") or find_yaml_key(j, "uuid") or ""
                if isinstance(handle, str) and handle and not handle.startswith("[ap:") and len(handle) <= 8:
                    handle = f"[ap:{handle}]"
            print(f"📨 recorded under {args.program} as #{STEER_TAG}" + (f" → {handle}" if handle else ""))
            if not handle:
                print(f"   (capture reply: {reply[:300]})")
        except Exception as e:  # noqa: BLE001
            print(f"❌ --record failed: {str(e)[:300]}  (the steer WAS delivered)")
            return 1
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="send a Dan rules / Dan asks relay to a program's live Conductor")
    ap.add_argument("program", help="program root handle, e.g. [ap:Y3DWY2]")
    ap.add_argument("--file", required=True, help="UTF-8 file holding the steer text; '-' = stdin")
    kind = ap.add_mutually_exclusive_group(required=True)
    kind.add_argument("--rules", action="store_true", help="prefix 'Dan rules:' — a ruling (authority)")
    kind.add_argument("--asks", action="store_true", help="prefix 'Dan asks:' — a question (not authority)")
    ap.add_argument("--sid", help="explicit OpenCode session id (or unique prefix); overrides the registry lookup")
    ap.add_argument("--session", help="Manager session number NNN for '(relayed by Manager-Session-NNN)'; else scripts/.oc_config.json → manager_session; else a prompt")
    ap.add_argument("--remember", action="store_true", help="write the Manager session number into scripts/.oc_config.json")
    ap.add_argument("--record", action="store_true", help="also capture the steer as `📨 Steer · …` (#prog-steer--expand) under the program root")
    ap.add_argument("--dry-run", action="store_true", help="print the resolved session, status and exact message; send nothing")
    args = ap.parse_args()
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
