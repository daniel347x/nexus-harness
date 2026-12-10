#!/usr/bin/env python3
"""oc_doorbell.py — one Manager holds a doorbell at a time (the Manager side of `oc_seat.sh wait`).

A DOORBELL is a background `oc.sh seat wait ‹id›` a conversation starts so that it is woken when that session stops.
It wakes only the conversation that started it. When Dan moves to a newer Manager Session and the earlier Manager forgot
to stop its doorbells, the earlier one would still be woken. So, for waiters started by a MANAGER only:

- A Manager arming a doorbell on a target that an EARLIER Manager conversation is waiting on closes the earlier one's
  waiter: the internal wait returns EXIT_HANDED_OVER (9), but the Manager CLI prints the handover and exits 0, so it wakes
  once, reads that it was handed over, and stops. `--keep-others` leaves the earlier waiters running.
- An EARLIER Manager re-arming a doorbell a newer Manager holds gets the same clean handover outcome, unless `--force`.
- Every other waiter (Conductors, lead seats, workers, helpers, Dan's terminal) is untouched: it is never registered,
  never closed, and never closes a Manager's.

"Earlier" is the conversation's own start time (the Claude host's first_launched_at, OpenCode's session time.created),
never the Manager-Session number in .oc_config.json: that file names the NEWEST session, so an old conversation reading
it would claim the new number. The number is only a label (`--session NNN` on oc_seat, else the config).

The caller is identified from its process ancestry, never guessed: the nearest ancestor that is this Claude Code
process (CLAUDE_PID, with CC_CONTEXT_EXECUTION_ID naming its host execution) or an OpenCode server (whose shell tool
sets OPENCODE_SESSION_ID). A Claude caller is a Manager when its host record's role is `Manager`; an OpenCode caller
when its session runs a Manager agent with no parent and no seat metadata. Anything unidentifiable waits as an
ordinary doorbell (with one note line when an identity was claimed but could not be read).

Registry: one JSON file per target under ~/.local/state/opencode-companion/doorbells/ (OC_DOORBELL_DIR overrides),
read-modify-written under an flock: the claim (the newest Manager conversation that armed it), the live Manager waiters
(pid plus the kernel's process start time, so a reused pid is never mistaken for a live waiter) and the handovers
(which closed waiter was handed to whom). Waiters check their own handover on every poll lap (a file read, no signal).

THE WAKE LINE (wake_line): every script that starts a session, returns from a wait while it still runs, or shows a live
one prints the same one line, `🛎️ No doorbell: nothing will wake you when … stops (why) …`, with the exact background
`oc_seat.sh wait` for the caller's own runtime and what each exit means. A top-level session never notifies whoever
started it; only a background wait the caller started itself wakes it.
"""
from __future__ import annotations

import json
import contextlib
import io
import os
import re
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_backend import EXIT_HANDED_OVER, EXIT_RUNNING  # noqa: E402

from engine.meta.rules import is_manager_agent
CLAIM_TTL_S = 14 * 86400                      # a target file untouched this long, with no live waiter, is removed
_CC_ID = re.compile(r"cc-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def state_dir() -> Path:
    return Path(os.environ.get("OC_DOORBELL_DIR") or Path.home() / ".local/state/opencode-companion/doorbells")


@dataclass(frozen=True)
class Caller:
    conversation: str   # cc-… or ses_…
    backend: str        # claude · opencode
    started: float     # epoch seconds the conversation began: the order between Managers
    label: str          # 'Manager-Session-193'

    def name(self) -> str:
        return f"{self.label} ({self.conversation[:11]}…, started {_hhmm(self.started)})"


def _hhmm(t: float | None) -> str:
    try:
        return datetime.fromtimestamp(float(t)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return "?"


# ------------------------------------------------------------------------------------ processes

def proc_start(pid: int) -> str | None:
    """The kernel's start time of `pid` (clock ticks since boot), or None when it is gone. The shared witness
    (``proc_witness``) filters a zombie or dead process, so an exited but unreaped waiter never reads alive. The
    value stays a string because the stored registry's ``pid_start`` entries are strings."""
    from proc_witness import proc_witness
    seen = proc_witness(int(pid)) if isinstance(pid, int) else None
    return str(seen["start_ticks"]) if seen else None


def _boot_id() -> str | None:
    """This boot's id for a new record (``None`` where the kernel exposes none)."""
    from proc_witness import boot_id
    return boot_id()


def _parent(pid: int) -> int | None:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = raw[raw.rfind(")") + 2:].split()
    return int(fields[1]) if len(fields) > 1 else None


def _comm(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return ""


def alive(entry: dict) -> bool:
    """The shared witness answer for one stored waiter or handover: its pid, start tick and (on new records) the
    boot id that keeps a start tick comparable across reboots."""
    from proc_witness import witness_matches
    pid, start = entry.get("pid"), entry.get("pid_start")
    if not isinstance(pid, int) or pid <= 0 or start is None:
        return False
    return witness_matches({"pid": pid, "start_ticks": start, "boot_id": entry.get("boot_id")}) is True


def nearest_runtime(env: dict, pid: int | None = None) -> str | None:
    """The Claude, OpenCode or Antigravity runtime nearest this waiter. Environment variables alone
    cannot say it (an OpenCode server started from a Claude Code shell, or the reverse, inherits the other's)."""
    claude_pid = str(env.get("CLAUDE_PID") or "")
    pid = os.getpid() if pid is None else pid
    for _ in range(64):
        pid = _parent(pid)
        if not pid or pid <= 1:
            return None
        if str(pid) == claude_pid:
            return "claude"
        if _comm(pid) == "agy":
            return "antigravity"
        if _comm(pid).startswith("opencode"):
            return "opencode"
    return None


# ------------------------------------------------------------------------------------ the wake line

SEAT = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_seat.sh"
"""The doorbell command a wake line names: `oc_seat.sh wait` in the merged main checkout (oc_seat.SEAT_HINT)."""
WAKE_MAX = 3000   # a background doorbell's --max: inside the one-hour Bash timeout its wake line passes (timeout: 3600000); OpenCode's has no timeout
WAIT_CODES = "exit 0 done · 2 running: re-arm · 4 attn · 5 UNKNOWN · 9 handed over"
MANAGER_CODES = "exit 0 done/running/handed over (read outcome; re-arm if running) · 4/5 error"

NO_NOTICE = "no auto-notice"
WAIT_ENDED = "wait ended"
ONLY_LOOKS = "read-only"


def background_how(runtime: str | None) -> str:
    """How the caller's own runtime runs a command whose completion wakes it."""
    if runtime == "antigravity":
        return "in bg (run_command non-daemon, WaitMsBeforeAsync: 500)"
    if runtime == "claude":
        return "in bg (Bash run_in_background: true, timeout: 3600000)"
    if runtime == "opencode":
        return "in bg (shell background: true)"
    return "in bg (Claude run_in_background/3600000; OpenCode background: true; Neon run_command/500)"


# @beacon[
#   id=oc-doorbell@wake_line,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The ONE concise 🛎️ No doorbell line, printed wherever a start, a wait's return or a steer leaves a session running: reason, exact background command for the caller's own runtime (nearest ancestor; all three forms when unknown) and compact exit-code meanings. Informational, one line; never a refusal or a wait.,
# ]
def wake_line(when: str, why: str, run: str, *, codes: str = WAIT_CODES, runtime: str | None = "auto",
              env: dict | None = None) -> str:
    """Concise one-line reminder carrying the exact command, runtime bg form and exit codes.
    runtime 'auto' asks nearest_runtime; None (a human at a terminal) names all three runtimes' forms."""
    rt = nearest_runtime(os.environ if env is None else env) if runtime == "auto" else runtime
    lead = f"🛎️ No doorbell ({why}):" if run.startswith("`") else f"🛎️ No doorbell when {when} ({why}):"
    return f"{lead} {run} {background_how(rt)} · {codes}"


def seat_wake_line(target: str, why: str, *, wait: str | None = None, **kw) -> str:
    """wake_line for one `oc_seat.sh wait` doorbell; `wait` is what follows `wait` (default: target --max 3000)."""
    return wake_line(f"{target} stops", why, f"`{SEAT} wait {wait or f'{target} --max {WAKE_MAX}'}`", **kw)


def handoff_line(successor: str) -> str:
    """The self-resume form: the caller has handed off, so it needs no doorbell on its successor."""
    return f"🛎️ No doorbell on {successor} (you need none: it owns the program now). Write your final message and stop."


class Outcome(int):
    """An ordinary exit code with a presentation headline; numeric consumers keep the original code. `after` runs once
    the whole notice is written and flushed to this process's output (manager_notice): a forklift's doorbell records
    there that its report is printed, so only a receipt for a complete report settles its stop."""

    def __new__(cls, code: int, headline: str, *, normal: bool = False, after: Callable[[], object] | None = None):
        result = super().__new__(cls, code)
        result.headline = headline
        result.normal = normal
        result.after = after
        return result


def _after(code) -> None:
    """Run an Outcome's `after` hook, never failing the notice: a hook that cannot record leaves its stop to the
    inbox's batch (settle_claims never settles an unprinted delivery)."""
    hook = getattr(code, "after", None)
    if callable(hook):
        with contextlib.suppress(Exception):
            sys.stdout.flush()
            hook()


def normal_code(code: int, manager: bool) -> int:
    """Only a Manager's notification boundary turns a running or handed-over observation into a clean exit."""
    return 0 if manager and code in (EXIT_RUNNING, EXIT_HANDED_OVER) else code


# @beacon[
#   id=oc-doorbell@manager_notice,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=At a proven Manager CLI boundary print the plain outcome before retained text details and normalize only that command's known wait codes or typed normal observer outcome, then run the outcome's after hook once everything is printed and flushed (a forklift doorbell's printed mark). Internal waits workers forks and machine readers keep their codes; exceptions attention and untyped UNKNOWN stay loud.,
# ]
def manager_notice(call: Callable[[], int], *, manager: bool, target: str) -> int:
    """Outcome-first output for one Manager notification, not another wait or a blanket shell success wrapper.

    Buffer only this command's small textual report, never session history or machine output. On an exception, keep
    the report and propagate the exception unchanged. The original wait code stays available until this boundary.
    An Outcome's `after` hook runs only after the whole report is printed and flushed (never on an exception).
    """
    if not manager:
        code = call()
        _after(code)
        return code
    output = io.StringIO()
    try:
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = call()
    except BaseException:
        print(output.getvalue(), end="", flush=True)
        raise
    result = _emit_notice(code, output.getvalue(), target)
    _after(code)
    return result


async def manager_notice_async(call, *, manager: bool, target: str, normal_codes: tuple[int, ...] = (2, 9)) -> int:
    """The same notification boundary for an existing async CLI owner, without nesting event loops."""
    if not manager:
        return await call()
    output = io.StringIO()
    try:
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = await call()
    except BaseException:
        print(output.getvalue(), end="", flush=True)
        raise
    return _emit_notice(code, output.getvalue(), target, normal_codes=normal_codes)


def _emit_notice(code: int, details: str, target: str, *, normal_codes: tuple[int, ...] = (2, 9)) -> int:
    """One outcome renderer shared by the synchronous seat and asynchronous steer boundaries."""
    headline = getattr(code, "headline", None)
    if code == EXIT_HANDED_OVER and code in normal_codes:
        headline = next((line for line in details.splitlines() if "HANDED OVER" in line),
                        f"🔕 doorbell handed over: another Manager now owns {target}. Stop here.")
    elif not headline:
        headline = (f"⏳ still running: {target}; re-arm with the command below." if code == EXIT_RUNNING and code in normal_codes else
                    f"✅ outcome recorded: {target}; read the report below." if code == 0 else
                    f"❓ UNKNOWN: {target}; inspect the observation below." if code == 5 else
                    f"⚠️ needs attention: {target}; read the report below.")
    print(headline, flush=True)
    # Keep every detail, apart from the identical headline and an internal exit-code legend.
    for line in details.splitlines():
        if line == headline:
            continue
        print(line.replace(WAIT_CODES, MANAGER_CODES), flush=True)
    return 0 if getattr(code, "normal", False) or code in normal_codes else code


# ------------------------------------------------------------------------------------ who is calling

def _claude_state(eid: str) -> dict:
    """This conversation's host record. A host that is being restarted is WAITED OUT (§10.2): a new doorbell armed
    during the gap must still register as its Manager's, never silently as an ordinary caller's."""
    import oc_claude
    return oc_claude.connect(require_seats=False, wait=True).call("state", execution_id=eid)


def _opencode_session(sid: str) -> dict:
    from oc_client import oc_get
    return oc_get(f"/api/session/{sid}", timeout=20)


def _agy_state(eid: str) -> dict:
    """Read this native conversation on its existing host, waiting out the same restart gap as Claude callers."""
    import oc_agy
    return oc_agy.state(oc_agy.connect(os.environ.get("AGY_CONTEXT_HOST_SOCKET") or None, wait=True), eid)


# @beacon[
#   id=oc-doorbell@identify_caller,
#   slice_labels=opc-claude-seats,opc-manager,
#   kind=ast,
#   comment=Identify a Manager waiter through its native role or shared registered Manager-kind and agent predicate; retain parent and quick exclusions exact Neon execution and launch time and qualified unavailable-host evidence. Worker forks remain ordinary callers.,
# ]
def identify_caller(label: str, env: dict | None = None, *, runtime: str | None = None,
                    claude_state: Callable[[str], dict] = _claude_state,
                    opencode_session: Callable[[str], dict] = _opencode_session,
                    agy_state: Callable[[str], dict] = _agy_state) -> tuple[Caller | None, str | None]:
    """Typed Manager identity for all three runtimes; worker forks never register or acquire a Manager claim."""
    env = os.environ if env is None else env
    runtime = runtime or nearest_runtime(env)
    if runtime == "antigravity":
        from oc_agy import exact_id
        eid = exact_id(env.get("AGY_CONTEXT_EXECUTION_ID") or "")
        if not eid:
            return None, None
        try:
            record = agy_state(eid)
        except Exception as e:  # noqa: BLE001
            return None, (f"(note: doorbell registry skipped: could not read this native conversation "
                          f"({str(e).splitlines()[0][:160]}); waiting as an ordinary doorbell)")
        if not record or record.get("role") != "Manager":
            return None, None
        started = record.get("first_launched_at")
        if not isinstance(started, (int, float)):
            return None, "(note: doorbell registry skipped: this native Manager has no launch time)"
        return Caller(eid, "antigravity", float(started), label), None
    if runtime == "claude":
        eid = str(env.get("CC_CONTEXT_EXECUTION_ID") or "")
        if not _CC_ID.fullmatch(eid):
            return None, None                      # a Claude Code session the host did not launch: not a Manager of ours
        try:
            record = claude_state(eid)
        except Exception as e:  # noqa: BLE001
            from claude_headless.errors import EXECUTION_NOT_FOUND, error_code
            if error_code(e) == EXECUTION_NOT_FOUND and not getattr(e, "lost", False):
                return None, None                  # another host's session (an isolated test host): not ours
            return None, (f"(note: doorbell registry skipped: could not read this conversation's host record "
                          f"({str(e).splitlines()[0][:160]}); waiting as an ordinary doorbell)")
        if record.get("role") != "Manager":
            return None, None
        started = record.get("first_launched_at")
        if not isinstance(started, (int, float)):
            return None, "(note: doorbell registry skipped: this Manager's host record has no launch time)"
        return Caller(eid, "claude", float(started), label), None
    if runtime == "opencode":
        sid = str(env.get("OPENCODE_SESSION_ID") or "")
        if not sid.startswith("ses_"):
            return None, None
        try:
            s = opencode_session(sid)
        except Exception as e:  # noqa: BLE001
            return None, (f"(note: doorbell registry skipped: could not read this session ({str(e)[:160]}); "
                          "waiting as an ordinary doorbell)")
        md = (s or {}).get("metadata") or {}
        if (not is_manager_agent((s or {}).get("agent"), md.get("kind")) or s.get("parentID") or md.get("quick")
                or (md.get("kind") and not is_manager_agent(None, md.get("kind")))):
            return None, None
        created = ((s.get("time") or {}).get("created"))
        if not isinstance(created, (int, float)):
            return None, "(note: doorbell registry skipped: this Manager session has no creation time)"
        return Caller(sid, "opencode", float(created) / 1000.0, label), None
    return None, None


# ------------------------------------------------------------------------------------ the registry

def _path(target: str) -> Path:
    return state_dir() / (re.sub(r"[^A-Za-z0-9_.-]", "_", target) + ".json")


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: dict) -> None:
    tmp = path.with_suffix(f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)                          # readers outside the lock always see a whole file


class _Locked:
    def __init__(self, target: str):
        self.path = _path(target)

    def __enter__(self) -> Path:
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(str(self.path.with_suffix(".lock")), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self.path

    def __exit__(self, *exc) -> None:
        os.close(self.fd)                          # closing releases the flock


def _sweep(now: float) -> None:
    """Remove other targets' files untouched for CLAIM_TTL_S with no live waiter (best effort)."""
    for f in state_dir().glob("*.json"):
        try:
            if now - f.stat().st_mtime > CLAIM_TTL_S and not any(alive(w) for w in _load(f).get("waiters") or []):
                f.unlink()
                f.with_suffix(".lock").unlink(missing_ok=True)
        except OSError:
            pass


@dataclass
class Bell:
    """One Manager waiter's registration. `refused` holds the lines to print when it may not arm."""
    target: str
    me: dict
    lines: list
    refused: bool = False

    def handed_over(self) -> str | None:
        """The handed-over line when a newer Manager has closed this waiter; checked on every poll lap."""
        for h in _load(_path(self.target)).get("handovers") or []:
            if h.get("pid") == self.me["pid"] and h.get("pid_start") == self.me["pid_start"]:
                return handed_line(self.target, h.get("to_label"), h.get("to_conversation"), h.get("at"))
        return None

    def disarm(self) -> None:
        if self.refused:
            return
        try:
            with _Locked(self.target) as path:
                data = _load(path)
                mine = lambda e: e.get("pid") == self.me["pid"] and e.get("pid_start") == self.me["pid_start"]  # noqa: E731
                data["waiters"] = [w for w in data.get("waiters") or [] if not mine(w)]
                data["handovers"] = [h for h in data.get("handovers") or [] if not mine(h)]
                _save(path, data)
        except OSError:
            pass


def handed_line(target: str, to_label: str | None, to_conversation: str | None, at: float | None) -> str:
    return (f"🔕 doorbell on {target} HANDED OVER to {to_label or 'a newer Manager'} "
            f"({str(to_conversation or '?')[:11]}…) at {_hhmm(at)}: this conversation no longer holds it. "
            f"If you are an earlier Manager Session, write nothing about it and stop; the newer session owns it.")


# @beacon[
#   id=oc-doorbell@arm,
#   slice_labels=opc-claude-seats,opc-data-map,
#   kind=ast,
#   comment=Register one Manager waiter under the flock or record its handover to a newer claim unless force or keep-others applies; otherwise hand over earlier waiters and take the claim. Raw waits retain code 9 while the Manager CLI reports the handover cleanly with exit 0.,
# ]
def arm(target: str, caller: Caller, *, keep_others: bool = False, force: bool = False, now: float | None = None,
        pid: int | None = None) -> Bell:
    now = time.time() if now is None else now
    pid = os.getpid() if pid is None else pid
    me = {"pid": pid, "pid_start": proc_start(pid), "boot_id": _boot_id(), **asdict(caller), "armed_at": now}
    with _Locked(target) as path:
        data = _load(path) or {"target": target}
        waiters = [w for w in data.get("waiters") or [] if alive(w)]
        handovers = [h for h in data.get("handovers") or [] if alive(h)]
        claim = data.get("claim") or {}
        newer = (claim.get("conversation") not in (None, caller.conversation)
                 and float(claim.get("started") or 0) > caller.started)
        if newer and not force and not claim.get("keep_others"):
            data.update(waiters=waiters, handovers=handovers)
            _save(path, data)
            return Bell(target, me, [handed_line(target, claim.get("label"), claim.get("conversation"),
                                                 claim.get("claimed_at"))
                                     + " (--force arms it here anyway)"], refused=True)
        lines, closed = [], {}
        if not keep_others:
            for w in waiters:
                if w.get("conversation") != caller.conversation and float(w.get("started") or 0) < caller.started:
                    handovers.append({"pid": w["pid"], "pid_start": w.get("pid_start"),
                                      "boot_id": w.get("boot_id"),
                                      "conversation": w.get("conversation"), "label": w.get("label"),
                                      "to_conversation": caller.conversation, "to_label": caller.label, "at": now})
                    closed.setdefault(w.get("conversation"), (w.get("label"), []))[1].append(w["pid"])
            waiters = [w for w in waiters if w.get("conversation") not in closed]
        for conv, (label, pids) in closed.items():
            lines.append(f"🔔 closed {label} ({str(conv)[:11]}…)'s doorbell on {target} (pid "
                         f"{', '.join(map(str, pids))}): it rings here now; that conversation wakes once, told it was "
                         "handed over (--keep-others leaves earlier Managers' doorbells running)")
        if not newer:
            data["claim"] = {**asdict(caller), "claimed_at": now, "keep_others": bool(keep_others)}
        data.update(waiters=waiters + [me], handovers=handovers)
        _save(path, data)
    _sweep(now)
    return Bell(target, me, lines)
