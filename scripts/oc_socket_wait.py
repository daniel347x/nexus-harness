#!/usr/bin/env python3
"""oc_socket_wait.py — the socket doorbell: `oc_seat.sh wait --socket "[ap:JOB]"`, for any job that has a socket, a
Manager's own `manager-quick` subagent included (the one kind of worker with no id the scripts take).

The interface is every other doorbell's (`oc_seat.sh wait ‹id›`): --max, --keep-others, --force (the one-Manager
registry, oc_doorbell, keyed by the socket), and the exit codes 0 done · 2 still running · 4 needs attention · 5 UNKNOWN
(never done) · 1 no such socket · 9 handed over. What the socket names decides how it is watched, the first that
applies (oc_seat.socket_wait):

0. A typed boom_view_run marker binds to the common local run receipt. Success
   requires local cache publication (an ordinary or a tool answer). Neither an
   idle gatherer nor marker completion alone means ready. No native id is needed.
1. Sessions on the socket (`oc_seat socket`'s list, both backends): the id wait on the newest one (a busy one first).
2. An OpenCode `manager-quick` child: a child of an OpenCode Manager session, started since the socket was created,
   whose first prompt names the socket's AP-ID (opencode_quick_child): the id wait on it.
3. Otherwise (a Claude Code `manager-quick` child, which has no id at all): watch the socket note itself (watch). ONE
   node.read every POLL_S and nothing heavier; never a cache refresh. Done = the newest marker heading is a `## Result`
   or a PARTIAL (a `## Continuation` after it means the work resumed: not done) AND the note is unchanged across two
   consecutive reads, so a Result written in parts is not caught half-written. Liveness is the Claude host's live
   Manager records (subagent_holders): no Manager conversation left with a background subagent started since the
   socket was created, nor with its own turn open, on two consecutive reads, and still no Result = 4 needs attention.
   That signal is weak (a record does not say which subagent is which), so it may only ever say "needs attention",
   never "done": done is only ever read off the socket.

The task itself is judged from the socket's ## Result, never from exit 0.
"""
from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import time
from typing import Callable

from oc_landing import read_landing
from workflowy_invocation import (ObservationBudget, ObservationBudgetExpired, check_observation_budget,
                                  current_observation_budget, observer_recovery_budget, tool_error, tool_error_code)

POLL_S = 90.0           # one socket read per this many seconds (Workflowy is gentle-only: heavy calls locked Dan out)
LAP_S = 5.0             # the handed-over check between reads (a file read, oc_doorbell)
START_GRACE_S = 600.0   # a socket this young may still be waiting for its subagent to start: never "needs attention"
SINCE_SLACK_S = 600.0   # clock slack between Workflowy's `created` stamp and the host's / OpenCode's stamps
TAIL = 1500
RULE = "-" * 96
from engine.meta.rules import is_manager_agent

_AP = re.compile(r"\[?ap:([A-Za-z0-9]+)\]?")                   # a handle as given (fullmatch)
_AP_IN_TEXT = re.compile(r"\[ap:([A-Za-z0-9]+)\]")             # an AP-ID cited in a prompt


class SocketGone(Exception):
    """No Workflowy node carries the socket's handle (exit 1, like a session id that never existed)."""


# ------------------------------------------------------------------------------------ the socket note

# @beacon[
#   id=oc-socket-wait@landed,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Adapt the shared read_landing result to the socket doorbell's existing Result/PARTIAL and line-index API; no local heading or fence rule.,
# ]
def landed(note: str) -> tuple[str, int] | None:
    """Compatibility shape for existing waiters; oc_landing owns the note's interpretation."""
    marker = read_landing(note)
    return ({"result": "Result", "partial": "PARTIAL"}[marker.state], marker.line) if marker.state != "none" else None


def result_tail(note: str, line: int, tail: int = TAIL) -> str:
    """The landed section to the end of the note, its last `tail` characters."""
    return "\n".join((note or "").splitlines()[line:]).strip()[-tail:]


def _gone(reply) -> bool:
    return tool_error_code(reply) == "not_found"


def read_socket(handle: str) -> str:
    """The socket's whole note text by ONE node.read (the stdlib WorkflowyHTTP client). SocketGone when no node carries
    the handle; any other failure raises. Initialization/read recovery inherits the observer's absolute deadline."""
    from oc_common import WorkflowyHTTP

    async def _read() -> str:
        check_observation_budget()
        async with WorkflowyHTTP() as wf:
            check_observation_budget()
            return await wf.read_note_text(handle)
    text = asyncio.run(_read())
    err = tool_error(text)
    if err:
        msg = str(err.get("message") or err).splitlines()[0][:200]
        if _gone(text):
            raise SocketGone(msg)
        raise RuntimeError(msg)
    return text


def boom_marker(note: str):
    """The newest owned typed marker (mode summary or tools: a tool answer is published locally, as an ordinary one
    is); ordinary prose and quoted Result headings do not establish readiness."""
    import json
    import yaml
    found = None
    for block in re.findall(r"(?ms)^```(?:yaml|json)?[ \t]*\n(.*?)^```[ \t]*$", note or ""):
        try:
            value = yaml.safe_load(block)
        except (ValueError, yaml.YAMLError):
            continue
        marker = value.get("boom_view_run") if isinstance(value, dict) else None
        if (isinstance(marker, dict) and type(marker.get("schema_version")) is int and marker["schema_version"] == 1
                and re.fullmatch(r"[a-f0-9]{32}", str(marker.get("run_id") or ""))
                and marker.get("mode") in ("summary", "tools") and isinstance(marker.get("target"), str)):
            found = {**marker, "run_id": str(marker["run_id"])}
    return found


def _boom_waiter(marker, add):
    """Record or clear this wait's live process witness in the SQLite waiter table that blocks retention."""
    from engine.prog.boom import Boom
    from engine.store import Store
    from proc_witness import proc_witness
    witness = proc_witness(os.getpid())
    if not witness or not witness.get("boot_id"):
        return
    with Store.open() as store:
        boom = Boom(store)
        run_id = str(marker["run_id"])
        if add:
            boom.register_waiter(run_id, int(witness["pid"]), str(witness["start_ticks"]),
                                 str(witness["boot_id"]))
        else:
            boom.unregister_waiter(run_id, int(witness["pid"]), str(witness["start_ticks"]),
                                   str(witness["boot_id"]))


# @beacon[
#   id=oc-socket-wait@boom_wait,
#   slice_labels=opc-basic,opc-claude-seats,opc-host-callers,
#   kind=ast,
#   comment=Observe a typed boom run before native allocation through the read-only Room.boom_run projection and register this wait's live process witness in prog_boom_waiters every 5 s; publication proves readiness while failed pending and unknown remain distinct from native session idleness. A pending receipt whose owner is gone ends the wait with exit 4 and the look that resumes it, never a re-arm forever, but a NULL-witness launching run stays pending inside OWNER_START_GRACE_S (30 s of started_at) and an attached owner that is dead is never excused; a handed-over wait returns 9 before registering.,
# ]
def boom_wait(socket, max_s, *, read=None, receipt=None, superseded=None, hint="oc_seat.sh", out=print,
              sleep=time.sleep, clock=time.monotonic, wall=time.time, poll=LAP_S, register=None, gone=None):
    """Return None for an ordinary socket; never interpret native seat idleness as boom completion.
    `gone(run)` says a pending receipt has no running owner (default: the run's live owner witness from
    Room.boom_run, respecting OWNER_START_GRACE_S for a newly claimed NULL-witness launching run;
    an injected `receipt` reader with no `gone` is never judged ownerless)."""
    from engine.prog.boom import BoomNotMigrated, OWNER_START_GRACE_S
    read = read or (lambda: read_socket(socket))
    try:
        marker = boom_marker(read())
    except Exception:
        return None  # Preserve ordinary socket resolution/error behavior.
    if not marker:
        return None
    injected = receipt is not None

    def _default_gone(run):
        if run.get("owner_alive") is not False:
            return False
        if run.get("state") == "launching" and run.get("owner_pid") is None:
            started = run.get("started_at")
            if started is None:
                started = run.get("startedAt")
            if isinstance(started, (int, float)) and float(wall()) - float(started) < OWNER_START_GRACE_S:
                return False
        return True

    gone = gone or ((lambda run: False) if injected else _default_gone)
    if receipt is None:
        def receipt():
            from engine.room import Room
            from engine.store import Store
            with Store.reader() as store:
                answer = Room.over(store, clock=wall).boom_run(marker["run_id"])
            error = answer.get("error") or {}
            if not answer.get("ok"):
                if error.get("code") == "boom_migration_pending":
                    raise BoomNotMigrated(str(error.get("message") or "Boom migration pending"))
                return None
            data = answer.get("data")
            return data if isinstance(data, dict) else None
    register = register or _boom_waiter
    if superseded:
        handed = superseded()
        if handed:
            out(handed)
            return 9
    try:
        register(marker, True)
    except (OSError, ValueError, sqlite3.IntegrityError):
        pass
    start, said = clock(), None
    try:
        while True:
            if superseded:
                handed = superseded()
                if handed:
                    out(handed)
                    return 9
            try:
                run, error = receipt(), None
            except BoomNotMigrated:
                raise
            except Exception as e:
                run, error = None, str(e)
            if run:
                target = (run.get("target") or (run.get("detail") or {}).get("target")
                          or run.get("program"))
                if run.get("mode") != marker["mode"] or (
                        target is not None and marker.get("target") is not None and target != marker["target"]):
                    run, error = None, "The local receipt does not match the typed socket."
            if run:
                state = run.get("state") or "launching"
                if state in ("failed", "cancelled"):
                    detail = run.get("error_detail") or run.get("error")
                    out(f"⚠️ {canonical(socket)} boom update failed: {detail or 'needs attention'}")
                    return 4
                if state == "ready" and (
                        run.get("publication_state") in ("published", "not_needed", "superseded")
                        or run.get("localPublished") or run.get("noGeneration") or run.get("no_generation")):
                    out(f"✅ {canonical(socket)} boom account ready; rerun view without --refresh to retrieve it.")
                    return 0
                if gone(run):
                    out(f"⚠️ {canonical(socket)} boom update {marker['run_id']} stopped at {state}: its owner process "
                        "is gone, so nothing will finish it. Look again (the same `oc.sh view`, without --refresh) to "
                        "resume it.")
                    return 4
            else:
                try:
                    terminal = boom_marker(read()) or marker
                except Exception as e:
                    terminal, error = marker, str(e)
                if terminal.get("state") == "failed":
                    out(f"⚠️ {canonical(socket)} boom update failed: {terminal.get('error') or 'needs attention'}")
                    return 4
                state = "unknown"
            text = f"↻ {canonical(socket)} boom update {marker['run_id']} · {state}"
            if text != said:
                out(text)
                said = text
            if clock() - start >= max_s:
                code = 5 if state == "unknown" else 2
                out(f"{'❓ UNKNOWN' if code == 5 else '⏳ Still pending'}; re-arm `{hint} wait --socket \"{canonical(socket)}\" --max {max_s:.0f}`."
                    + (f" {error}" if error else ""))
                return code
            sleep(max(0, min(poll, max_s - (clock() - start))))
    finally:
        try:
            register(marker, False)
        except (OSError, ValueError, sqlite3.IntegrityError):
            pass


def socket_created(handle: str) -> float | None:
    """When the socket node was created (epoch seconds), from one anchor.point.read size_only (a header, no note) via
    the stdlib WorkflowyHTTP client; None when the header does not say. SocketGone when no node carries the handle.
    Once per wait call, never per poll; setup recovery inherits the same observer deadline as the subsequent watch."""
    from oc_common import WorkflowyHTTP

    async def _read() -> str:
        check_observation_budget()
        async with WorkflowyHTTP() as wf:
            check_observation_budget()
            return await wf.call("anchor", "point.read", {"node_handle": handle, "size_only": True})
    text = asyncio.run(_read())
    err = tool_error(text)
    if err:
        msg = str(err.get("message") or err).splitlines()[0][:200]
        if _gone(text):
            raise SocketGone(msg)
        raise RuntimeError(msg)
    m = re.search(r"(?m)^created (\d+(?:\.\d+)?)\b", text or "")
    return float(m.group(1)) if m else None


def canonical(handle: str) -> str:
    """`[ap:CORE]` for any AP form (the registry key and the label every line prints); anything else as given."""
    m = _AP.fullmatch((handle or "").strip().strip("`'\""))
    return f"[ap:{m.group(1).upper()}]" if m else (handle or "").strip()


# ------------------------------------------------------------------------------------ who could still write it

# @beacon[
#   id=oc-socket-wait@subagent_holders,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The socket doorbell's liveness (case 3): live Claude Manager records that may still run the job's subagent: a background local_agent task started since the socket was created (the Manager's own Bash waiters are local_bash, ignored), unsettled background tasks, or its own turn open (a foreground subagent). Weak: only ever 'needs attention', never 'done'.,
# ]
def subagent_holders(records: list[dict], since: float | None = None) -> list[tuple[str, str]]:
    """(Manager execution id, why) for every live Claude Manager conversation that may still be running the job's
    subagent. A record cannot say which subagent is which, so every plausible one counts."""
    holders = []
    for r in records or []:
        if r.get("role") != "Manager" or r.get("owner") not in ("host", "draining"):
            continue                                   # an ended Manager process took its subagents with it
        tasks = [t for t in (r.get("background_tasks") or {}).values() if isinstance(t, dict)]
        agents = [t for t in tasks if t.get("task_type") in (None, "local_agent")
                  and not (since is not None and isinstance(t.get("started_at"), (int, float))
                           and t["started_at"] < since - SINCE_SLACK_S)]
        eid = str(r.get("execution_id") or "?")
        if agents:
            names = ", ".join(repr(str(t.get("description") or "?")[:60]) for t in agents[:3])
            holders.append((eid, f"{len(agents)} background subagent(s) ({names})"))
        elif r.get("background_unsettled") and not tasks:
            holders.append((eid, "background tasks not yet settled"))
        elif r.get("native_session_state") in ("running", "requires_action") or r.get("primary_turn_open"):
            holders.append((eid, "its own turn is open (a foreground subagent cannot be ruled out)"))
    return holders


def opencode_quick_child(handle: str, sessions: list[dict], *, since: float | None = None,
                         first_prompt: Callable[[str], str] | None = None, limit: int = 30) -> str | None:
    """Case 2: the `ses_…` of an OpenCode Manager's `manager-quick` child whose first prompt names this socket,
    created since the socket was (less slack), newest first. A child whose first AP-ID is the socket (its job) wins
    over one that only mentions it."""
    m = _AP.fullmatch((handle or "").strip().strip("`'\""))
    needle = (re.compile(rf"(?<![A-Za-z])ap:{re.escape(m.group(1))}\b", re.I) if m
              else re.compile(re.escape(handle.strip())))
    by_id = {s.get("id"): s for s in sessions}
    created = lambda s: float((s.get("time") or {}).get("created") or 0) / 1000.0  # noqa: E731
    kids = [s for s in sessions if s.get("agent") == "manager-quick" and s.get("parentID")
            and is_manager_agent((by_id.get(s["parentID"]) or {}).get("agent"),
                                 ((by_id.get(s["parentID"]) or {}).get("metadata") or {}).get("kind"))
            and not (since is not None and created(s) < since - SINCE_SLACK_S)]
    kids.sort(key=created, reverse=True)
    if first_prompt is None:
        first_prompt = _first_prompt
    mentions = []
    for s in kids[:limit]:
        text = first_prompt(s["id"]) or ""
        hit = needle.search(text)
        if not hit:
            continue
        first = _AP_IN_TEXT.search(text)
        if first and first.start() <= hit.start() <= first.end():
            return s["id"]
        mentions.append(s["id"])
    return mentions[0] if mentions else None


def _first_prompt(sid: str) -> str:
    from oc_client import msg_text, oc_list
    first = oc_list(f"/api/session/{sid}/message", {"order": "asc", "type": "user", "limit": 1}, max_items=1)
    return msg_text(first[0]) if first else ""


# ------------------------------------------------------------------------------------ case 3: watch the note

# @beacon[
#   id=oc-socket-wait@watch,
#   slice_labels=opc-claude-seats,opc-seat-lifecycle,opc-host-callers,
#   kind=ast,
#   comment=ID-less socket doorbell reads the Workflowy note and possible Claude Manager holders every 90 s under one observer budget with local handover checks every 5 s; stable Result or PARTIAL on two reads proves collection not process exit and weak holder absence can only request attention.,
# ]
def watch(socket: str, max_s: float, *, read: Callable[[], str], holders: Callable[[], list[tuple[str, str]]],
          created: float | None = None, quota: Callable[[], str | None] | None = None,
          recheck: Callable[[float], int | None] | None = None, superseded: Callable[[], str | None] | None = None,
          hint: str = "oc_seat.sh", out: Callable = print, sleep: Callable = time.sleep,
          clock: Callable = time.monotonic, wall: Callable = time.time, poll: float = POLL_S, lap: float = LAP_S,
          tail: int = TAIL) -> int:
    """Observe the socket note until done / needs attention, or until max_s; exit codes as above. `read` raises
    SocketGone (exit 1) or anything else (unknown); `holders` raises when the host cannot be read (unknown);
    `recheck(remaining)` runs once before a 4: sessions that appeared on the socket since take over (its exit code),
    None = still nothing. The same absolute budget bounds recovery inside callbacks, not in-flight execution."""
    label = canonical(socket)
    rearm = f"`{hint} wait --socket \"{label}\" --max {max_s:.0f}`"
    t0 = clock()
    budget = current_observation_budget() or ObservationBudget(t0 + max_s, clock=clock)
    read_attempted = False
    next_read, prev, quiet, said, unknown, seen_by = t0, None, 0, None, None, []
    while True:
        gone = superseded() if superseded else None
        if gone:
            out(gone)
            return 9
        if clock() >= next_read and (not read_attempted or budget.remaining() > 0):
            read_attempted = True
            next_read = clock() + poll
            try:
                with observer_recovery_budget(budget):
                    budget.check()
                    note, note_err = read(), None
            except SocketGone as e:
                raise SystemExit(f"❌ no such socket {label}: {e}") from None
            except Exception as e:  # noqa: BLE001
                note, note_err = None, f"the socket could not be read ({str(e).splitlines()[0][:160] if str(e) else type(e).__name__})"
            mark = landed(note) if note is not None else None
            if mark and note == prev:
                who = (f"a background subagent of {seen_by[0]}" if len(set(seen_by)) == 1
                       else "read off the socket note (no session on it)")
                out(f"✅ {label} done · {'Result' if mark[0] == 'Result' else 'PARTIAL (a continuation is owed)'} "
                    f"landed · {who}")
                line = quota() if quota else None
                if line:
                    out("   " + line)
                out(RULE)
                out(result_tail(note, mark[1], tail))
                return 0
            try:
                live, live_err = holders(), None
            except Exception as e:  # noqa: BLE001
                live, live_err = None, f"the Claude host could not be read ({str(e).splitlines()[0][:160]})"
            if live:
                seen_by = [eid for eid, _ in live]
            young = created is not None and wall() - created < START_GRACE_S
            quiet = quiet + 1 if note is not None and not mark and live == [] and not young else 0
            if quiet >= 2:
                try:
                    with observer_recovery_budget(budget):
                        budget.check()
                        code = recheck(min(budget.remaining(), max(0.0, max_s - (clock() - t0)))) if recheck else None
                except ObservationBudgetExpired as e:
                    unknown = f"the socket/session recheck could not be read ({e})"
                    break
                if code is not None:
                    return code
                out(f"⚠️  {label} NEEDS ATTENTION · no Result or PARTIAL on the socket, and no Manager conversation "
                    f"is left that could still be running its subagent (no session on the socket; read twice, "
                    f"{poll:.0f} s apart). Read the socket; never treat this as done.")
                return 4
            unknown = note_err or live_err
            if unknown:
                state = f"❓ {label} unknown: {unknown}"
            elif mark:
                state = f"📝 {label}: a {mark[0]} heading landed; confirming on the next read that it is complete"
            elif quiet:
                state = (f"⚠️  {label}: no Result yet and no Manager holds a subagent that could write one; "
                         "checking once more before saying it needs attention")
            elif live:
                state = (f"⚙️  {label} running: no Result yet · " + "; ".join(f"{eid[:11]}…: {why}" for eid, why in live)
                         + f" · the socket is read every {poll:.0f} s")
            else:
                state = f"🛫 {label}: no Result yet; the socket is young, its subagent may still be starting"
            if state != said:
                out(state)
                said = state
            prev = note
        if clock() - t0 >= max_s or budget.remaining() <= 0:
            if unknown:
                out(f"❓ {label} UNKNOWN after {max_s:.0f}s: {unknown}. Never treat it as done; read the socket for "
                    f"landed work, and call {rearm} again.")
                return 5
            out(f"⏳ {label} still running after {max_s:.0f}s — call {rearm} again")
            return 2
        sleep(max(0.0, min(lap, next_read - clock(), max_s - (clock() - t0), budget.remaining())))
    out(f"❓ {label} UNKNOWN after {max_s:.0f}s: {unknown}. Never treat it as done; read the socket for "
        f"landed work, and call {rearm} again.")
    return 5
