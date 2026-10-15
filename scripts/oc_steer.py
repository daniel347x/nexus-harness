#!/usr/bin/env python3
"""oc_steer.py — send a `Dan rules:` / `Dan asks:` relay into a program's live Conductor session.

    oc.sh steer "[ap:PROG]" --file steer.md (--rules | --asks)
                               [--sid SID] [--session NNN [--remember]] [--record] [--dry-run]

What it does (the mechanics the Manager used to re-write as a one-off .py every time):
  1. reads the steer text from --file (or `--file -` for stdin) — never JSON on the command line
  2. resolves the live Conductor: the newest row of the program root's `sessions` registry whose
     opencode_session_id is live on the server (--sid overrides; a unique sid prefix is accepted)
  3. prints its status: busy → 'read at the worker's return' · idle → 'read now'
  4. composes  `Dan rules: ‹text›`  or  `Dan asks: ‹text›`  + ` (relayed by Manager-Session-NNN)`
     NNN from --session, else scripts/.oc_config.json → manager_session, else a prompt (never a guess)
  5. POST /api/session/{sid}/prompt, delivery `steer`: taken at the session's next step boundary, so a busy conductor
     reads it when its running tool call (a worker, say) returns; --queue: only after its current turn ends
  6. confirms by the prompt's own msg_ id: in the history (delivered) or in the session's inbox (accepted, pending)
  --record  also captures the steer as an AP under the program root:
            `📨 Steer · ‹program› · for -NNN · ‹date›`, tagged #prog-steer--expand, so the ruling is not chat-only
  --dry-run prints everything (resolved sid, status, the exact message) and sends/writes nothing

  WORKER targets (direct steers — ruled Manager-Session-033 · doctrine [ap:UP7YVO] · [ap:Y4DHSH] check 14):
  when --sid resolves to a CHILD session (it has a parentID) the steer is a direct steer into a worker:
    · an IDLE worker is refused unless --force — nobody is awaiting it, so the message would go nowhere
    · the message gains one reminder line ("list this under steers_received …") unless --no-reminder
    · --record titles the AP `📨 Steer · ‹program› · for worker ‹socket› · ‹date›` and places it BESIDE the
      worker's socket: --socket "[ap:X]" names it; else the program's ConductorState `in_flight` rows are
      matched to the worker's @agent; else the program root, with a printed warning

Doctrine: [ap:8Z49BK] §Control (busy Conductors CAN be steered; a question is not authority — the
prefix is how the Conductor knows which it received) · [ap:8U33GB] §2 (confirm by reading the session back, not by the
POST's status).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from oc_common import (
    CONFIG_SOURCE,
    Workflowy,
    claude_live_checker,
    find_yaml_key,
    row_backend,
    row_session_id,
    load_config,
    newest_live_row,
    note_json,
    confirm_prompt,
    oc_prompt,
    oc_sessions,
    oc_status,
    program_short_name,
    read_text_source,
    registry_rows,
    resolve_sid_prefix,
    save_config,
    sessions_by_id,
    today,
    verify_manager_session,
    normalize_session_id,
)
from oc_backend import is_claude_handle

STEER_TAG = "prog-steer--expand"   # decision 1: a new prog-family row, not the brief family
WORKER_REMINDER = (
    "(Direct steer — list it in one summary line under `steers_received` in your gate record; "
    "if it conflicts with your contract, follow it and record a forced deviation. See [ap:UP7YVO].)"
)


def manager_session_number(args: argparse.Namespace) -> str:
    """--session → config file → prompt. Zero-padded to three digits. Never guessed."""
    return manager_session_and_source(args)[0]


# @beacon[
#   id=auto-beacon@manager_session_and_source-qsus,
#   role=manager_session_and_source,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def manager_session_and_source(args: argparse.Namespace) -> tuple[str, str]:
    """(NNN, where it came from: '--session' · CONFIG_SOURCE · 'prompt'). The source decides how a
    disagreement with the newest Manager session Dock is treated (config → refuse; deliberate → warn)."""
    raw = args.session
    source = "--session"
    if raw is None:
        cfg = load_config()
        raw = cfg.get("manager_session")
        source = CONFIG_SOURCE
    if raw is None:
        if not sys.stdin.isatty():
            raise SystemExit("Manager session number unknown: give --session NNN (or write it once with --remember); "
                             "stdin is not a terminal so I will not prompt")
        raw = input("Manager-Session number (e.g. 029): ").strip()
        source = "prompt"
        if not raw:
            raise SystemExit("no Manager session number given")
    try:
        nnn = normalize_session_id(raw)   # '084' · a sub-session '084-b' (never rewritten; see oc_common)
    except ValueError:
        raise SystemExit(f"Manager session number '{raw}' ({source}) is not NNN or NNN-x (e.g. 084, 084-b)")
    if args.remember:
        if "-" in nnn:
            raise SystemExit("--remember refuses a sub-session number: .oc_config.json belongs to the primary session; "
                             "a sub-session passes --session NNN-x on every call")
        cfg = load_config()
        cfg["manager_session"] = nnn
        save_config(cfg)
        print(f"remembered manager_session={nnn} in scripts/.oc_config.json")
    return nnn, source


def compose(text: str, rules: bool, nnn: str, worker_reminder: bool = False) -> str:
    prefix = "Dan rules: " if rules else "Dan asks: "
    suffix = f"(relayed by Manager-Session-{nnn})"
    if worker_reminder:
        # a worker dispatched before check 14 existed has no clause telling it what to do with a steer;
        # the reminder makes the message self-describing at the cost of one line
        return f"{prefix}{text}\n\n{WORKER_REMINDER}\n{suffix}"
    if "\n" in text:
        return f"{prefix}{text}\n\n{suffix}"
    return f"{prefix}{text} {suffix}"


def worker_agent(session: dict) -> str | None:
    """A worker session's agent: the session's own `agent` field, else the `@agent` in its title
    (e.g. 'Implement U7 … (@qwen3-max subagent)' → 'qwen3-max')."""
    if session.get("agent"):
        return str(session["agent"])
    import re
    m = re.search(r"@([A-Za-z0-9._-]+)", session.get("title") or "")
    return m.group(1) if m else None


# @beacon[
#   id=auto-beacon@find_worker_socket-88kk,
#   role=find_worker_socket,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
async def find_worker_socket(program: str, session: dict) -> tuple[str | None, str]:
    """Best-effort: the socket AP the worker is filling, from ConductorState `in_flight` rows.

    → (socket handle or None, one-line explanation). Never raises: a failed lookup means root placement.
    Matching: exactly one in_flight row → it; several → the one whose `agent:` equals the worker's @agent;
    otherwise None (ambiguous — say so, place at the root).
    """
    import re
    try:
        async with Workflowy() as wf:
            kids = await wf.children(program)
            cs = next((k for k in kids if "conductorstate" in (k.get("name") or "").lower()), None)
            if not cs:
                return None, "no ConductorState among the root's children"
            _, note = await wf.read_note(cs["uuid"])
    except Exception as e:  # noqa: BLE001
        return None, f"ConductorState lookup failed: {str(e)[:120]}"
    block = re.search(r"^\s*in_flight\s*:\s*\n((?:[ \t]+.*\n?)+)", note, flags=re.M)
    if not block:
        return None, "ConductorState has no in_flight rows"
    rows: list[tuple[str, str | None]] = []
    for line in block.group(1).splitlines():
        sm = re.search(r"socket\s*:\s*\"?(\[ap:[A-Z0-9]+\])", line)
        if not sm:
            continue
        am = re.search(r"agent\s*:\s*\"?([A-Za-z0-9._-]+)", line)
        rows.append((sm.group(1), am.group(1) if am else None))
    if not rows:
        return None, "in_flight rows carry no socket handles"
    if len(rows) == 1:
        return rows[0][0], f"the one in_flight socket ({rows[0][1] or 'agent unknown'})"
    agent = worker_agent(session)
    hits = [s for s, a in rows if agent and a == agent]
    if len(hits) == 1:
        return hits[0], f"in_flight row whose agent matches the worker's @{agent}"
    return None, f"{len(rows)} in_flight sockets and no unique agent match (worker @{agent or '?'})"


# @beacon[
#   id=auto-beacon@resolve_conductor-0hda,
#   role=resolve_conductor,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
async def resolve_conductor(program: str, explicit_sid: str | None, sessions: list[dict]) -> tuple[dict, str, str, dict | None]:
    """→ (session, root_name_line, program short name, registry row or None)."""
    by_id = sessions_by_id(sessions)
    root_name = ""
    row = None
    if explicit_sid:
        if is_claude_handle(explicit_sid):
            raise SystemExit(claude_target_refusal(explicit_sid, "--sid"))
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
    row = newest_live_row(rows, by_id, claude_live=claude_live_checker())
    if not row:
        listing = "\n".join(
            f"  -{int(r.get('number') or 0):03d} sid={row_session_id(r) or 'null'} state={r.get('state')}"
            for r in rows)
        raise SystemExit(f"{program}: no registry row has a LIVE session:\n{listing}\n(give --sid to override)")
    if row_backend(row) == "claude":
        # U2b wires steering a Claude Conductor (an idle send, or --queue until its turn ends). Until then refuse
        # loudly: never fall back to an older OpenCode row, which is not the program's current Conductor.
        raise SystemExit(claude_target_refusal(row_session_id(row), f"the current Conductor of {program} "
                                               f"(registry -{int(row.get('number') or 0):03d})"))
    return by_id[row_session_id(row)], root_name, program_short_name(root_name, program), row


def claude_target_refusal(cc_id: str, what: str) -> str:
    """Steering a Claude Code session is U2b's; until then say so, and name the stopgap that already works."""
    return (f"❌ {what} is a Claude Code session, {cc_id}: oc_steer does not reach Claude sessions yet. Nothing sent. "
            f"When it is idle with no background wait running (e.g. halted), `oc.sh claude follow-up {cc_id} --prompt-file "
            "FILE --no-wait` delivers a message you compose yourself (`Dan rules: … (relayed by Manager-Session-NNN)`); "
            "record it by hand. A halted quick program can also be answered through `## Ruling` and a successor.")


# @beacon[
#   id=auto-beacon@record_steer-sgar,
#   role=record_steer,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
async def record_steer(program: str, short: str, row: dict | None, sid: str, message: str, status: str,
                       delivered: str, *, worker_socket: str | None = None, is_worker: bool = False) -> str:
    """Capture the steer as an AP. Conductor steer → program root, `for -NNN`.
    Worker steer → beside the worker's socket when known (`for worker [ap:X]`), else the root (`for worker ‹sid›`).
    Returns the tool's reply text (JSON)."""
    if is_worker:
        for_whom = f"for worker {worker_socket}" if worker_socket else f"for worker {sid[:12]}"
        parent = worker_socket or program
        kind = "direct steer into a WORKER session"
    else:
        for_whom = f"for -{int(row.get('number') or 0):03d}" if row else f"for {sid[:12]}"
        parent = program
        kind = "steer to the Conductor"
    name = f"📨 Steer · {short} · {for_whom} · {today()}"
    body = (
        f"# {name}\n\n"
        f"*Relayed by oc_steer.py · {kind} · session `{sid}` · status at send: **{status}** · {delivered}*\n\n"
        f"{message}\n"
    )
    async with Workflowy() as wf:
        txt = await wf.call("anchor", "point.capture", {
            "parent_handle": parent, "name": name, "content": body, "ap_id": "auto", "tags": [STEER_TAG],
        })
    return txt


# @beacon[
#   id=auto-beacon@run-07ys,
#   role=run,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
async def run(args: argparse.Namespace) -> int:
    text = read_text_source(args.file)
    nnn, source = manager_session_and_source(args)
    _, nnn = await verify_manager_session(nnn, source)   # a stale config number is synced here (file rewritten), before anything is resolved or sent

    try:
        sessions = oc_sessions()
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"OpenCode unavailable: {e}")
    session, root_name, short, row = await resolve_conductor(args.program, args.sid, sessions)
    sid = session["id"]
    is_worker = bool(session.get("parentID"))
    message = compose(text, args.rules, nnn, worker_reminder=is_worker and not args.no_reminder)
    status_ok, status = oc_status()
    st = status.get(sid, "idle") if status_ok else "unknown"
    delivery = "queue" if args.queue else "steer"
    busy_when = ("taken at its next step boundary (when its running tool call, e.g. a worker, returns)"
                 if delivery == "steer" else "taken only after its current turn ends (--queue)")
    if is_worker:
        when = {"busy": f"worker running: {busy_when}",
                "idle": "⚠️ NOBODY is awaiting this worker — a steer into it goes nowhere",
                "unknown": "status endpoint unavailable"}.get(st, f"{st} — {busy_when}")
    else:
        when = {"busy": busy_when,
                "idle": "read now (the prompt wakes it)",
                "unknown": "status endpoint unavailable"}.get(st, f"{st} — {busy_when}")

    worker_socket: str | None = None
    socket_note = ""
    if is_worker:
        if args.socket:
            worker_socket, socket_note = args.socket, "--socket"
        elif args.record or args.dry_run:
            worker_socket, socket_note = await find_worker_socket(args.program, session)

    print("=" * 96)
    print(f"STEER → {session.get('title') or '(untitled)'}")
    print(f"  program: {args.program}  ({short})" + (f"  registry row -{int(row.get('number') or 0):03d}" if row else "  [explicit --sid]"))
    if is_worker:
        parent_sid = session.get("parentID") or ""
        print(f"  target: WORKER (@{worker_agent(session) or '?'}) — child of conductor session {parent_sid[:12]}…  [direct steer, doctrine [ap:UP7YVO]]")
        if args.record or args.dry_run:
            print(f"  record: beside socket {worker_socket} ({socket_note})" if worker_socket
                  else f"  record: ⚠️ at the program root — socket unknown ({socket_note}); pass --socket \"[ap:X]\" to place it")
    print(f"  sid: {sid}  status={st} → {when}")
    print(f"  kind: {'Dan rules' if args.rules else 'Dan asks'} · relayed by Manager-Session-{nnn}" + (" · --record" if args.record else ""))
    print("-" * 96)
    print(message)
    print("-" * 96)

    if is_worker and st == "idle" and not args.force:
        print("REFUSED: the worker is idle — its subagent call has returned (or never started), so no one would read this. "
              "Steer the Conductor instead, or pass --force if you know the conductor will resume this worker "
              "(the subagent tool's sessionID).")
        return 1

    if args.dry_run:
        print("DRY RUN — nothing sent, nothing written.")
        return 0

    code, item = oc_prompt(sid, message, delivery=delivery)
    mid = item.get("id") if isinstance(item, dict) else None
    print(f"POST /api/session/{sid[:12]}…/prompt ({delivery}) → {code}" + (f"  {mid}" if mid else f"  {str(item)[:300]}"))
    if code != 200 or not mid:
        print("NOT confirmed — the server did not accept the send. Inspect before retrying; do not send twice blindly.")
        return 1
    state, detail = confirm_prompt(sid, mid)
    ok = state != "missing"
    print((f"✅ {state}: " if ok else "❌ NOT confirmed: ") + detail)
    if not ok:
        return 1

    if args.record:
        try:
            reply = await record_steer(args.program, short, row, sid, message, st, detail,
                                       worker_socket=worker_socket, is_worker=is_worker)
            j = note_json(reply)
            if j and j.get("success") is False:
                print(f"❌ --record failed: {json.dumps(j.get('error'))[:300]}")
                return 1
            handle = ""
            if j:
                handle = find_yaml_key(j, "ap_id") or find_yaml_key(j, "uuid") or ""
                if isinstance(handle, str) and handle and not handle.startswith("[ap:") and len(handle) <= 8:
                    handle = f"[ap:{handle}]"
            where = worker_socket if (is_worker and worker_socket) else args.program
            print(f"📨 recorded under {where} as #{STEER_TAG}" + (f" → {handle}" if handle else ""))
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
    ap.add_argument("--session", help="Manager session number NNN for '(relayed by Manager-Session-NNN)' (a sub-session passes NNN-x, e.g. 084-b); else scripts/.oc_config.json → manager_session; else a prompt")
    ap.add_argument("--remember", action="store_true", help="write the Manager session number into scripts/.oc_config.json")
    ap.add_argument("--record", action="store_true", help="also capture the steer as `📨 Steer · …` (#prog-steer--expand) under the program root (a worker steer: beside the worker's socket)")
    ap.add_argument("--socket", help="WORKER steers: the socket AP the worker is filling, e.g. [ap:9A0VAU] — where --record places the Steer AP (else looked up in ConductorState in_flight; else the root)")
    ap.add_argument("--force", action="store_true", help="WORKER steers: send even if the worker is idle (normally refused — nobody is awaiting an idle worker)")
    ap.add_argument("--no-reminder", action="store_true", help="WORKER steers: omit the one-line steers_received reminder appended to the message")
    ap.add_argument("--queue", action="store_true", help="deliver only after the session's current turn ends (default: steer, taken at its next step boundary)")
    ap.add_argument("--dry-run", action="store_true", help="print the resolved session, status and exact message; send nothing")
    args = ap.parse_args()
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
