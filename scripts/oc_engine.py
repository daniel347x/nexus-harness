#!/usr/bin/env python3
"""oc.sh engine: the Engine Room's engine (spec [ap:D0GOY0] §5), its one loop, the keeper, and the check outside it.

    oc.sh engine status [--json]     the keeper's last pass (when, its steps, its errors), its system unit's state, and
                                     the engine check's: its timer, its last look, its last alarm and recovery
    oc.sh engine pass                one pass by hand (what the service runs every five seconds)
    oc.sh engine run [--passes N]    the loop itself: the system unit oc-engine.service runs this
    oc.sh engine check [--dry-run | --drill KIND] [--json]
                                     one look from outside the keeper (oc-engine-check.timer runs it every minute): when
                                     the keeper has not been seen passing for five minutes (hung, stopped, restarting,
                                     frozen with no tripwire halt standing, or its store unreadable), or it passes but
                                     its heartbeat says it cannot read its delivery table, or that its passes have not
                                     reached Workflowy for fifteen minutes, it tells the primary Manager at once, once
                                     per outage, and once more when that ends; quiet while the tripwire's halt holds it
                                     frozen, and just after a start or the boot. --dry-run looks and prints what it
                                     would send, changing nothing; --drill KIND (hung, stopped, restarting, frozen,
                                     unreadable, table, workflowy, recovered) composes that message as of now and routes
                                     it the same way as a dry run, sending nothing.
    oc.sh engine install [--print]   write oc-engine.service and the check's oc-engine-check.service and .timer into
                                     /etc/systemd/system (sudo -n), reload, enable the keeper at boot without starting
                                     it (`sudo systemctl start oc-engine` starts it), and enable and start the check's
                                     timer. --print shows the units and the commands, changing nothing.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timezone
import fcntl
import io
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
UNIT = "oc-engine"
CHECK = "oc-engine-check"
UNIT_FILE = HERE / "systemd" / f"{UNIT}.service"
UNITS = (f"{UNIT}.service", f"{CHECK}.service", f"{CHECK}.timer")   # what install writes, in this order
UNIT_DIR = Path("/etc/systemd/system")
SHOWN = ("LoadState", "UnitFileState", "ActiveState", "SubState", "FreezerState", "NRestarts", "Result",
         "ActiveEnterTimestamp")      # unit_state's one systemctl reading
PATIENCE = 5.0     # seconds the check waits for the store: its own look, and every store read on its send path
MEMORY = "engine-check.json"          # what the check has told, beside the store and never in it
TABLE = "table"   # the outage of a keeper that passes but cannot read its delivery table (its heartbeat says so)
# The outage of a keeper that passes, but whose heartbeat has said for WORKFLOWY_AFTER that its passes cannot reach
# Workflowy (Dan, [ap:U34E1N]: fifteen minutes), counted from the first look that saw it.
WORKFLOWY = "workflowy"
WORKFLOWY_AFTER = 15 * 60.0
DRILLS = ("hung", "stopped", "restarting", "frozen", "unreadable", TABLE, WORKFLOWY, "recovered")
LAUNCHER = f"bash {HERE / 'oc.sh'}"
MEANS = ("Until it passes again nothing wakes the standing roles: no inbox batches, no program rings, no check-in or "
         "allocator wakes, no recovery of a dead standing seat. What scripts send straight to you (this, the "
         "tripwire, money warnings) still arrives.")
TABLE_MEANS = ("Until it reads one, the doubt rule holds: everything it sends you rides the inbox's batch, nothing at "
               "once (a finish, HALT or death of a program you wait on arrives up to 15 minutes late), and what the "
               "table only logs (a Conductor resting, or waiting on its own background work) reaches you too, said as "
               "what it is. Nothing is lost.")
WORKFLOWY_MEANS = ("What needs Workflowy waits for a pass that reaches it, and nothing is decided from the missing "
                   "answers: a Result that lands is not noticed, your answers are not relayed to programs, the "
                   "Switchboard's checks and its mirror wait, and a dead standing agent is not replaced. What needs none "
                   "still runs: the allocator's wakes, the inbox's nudges and its batch to you, the coverage notices. "
                   "Agents that work in Workflowy meet the same outage.")


def _at(ts) -> str:
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") if ts else "never"


def _hhmm(ts) -> str:
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%H:%M UTC") if ts else "never"


def _minutes(seconds: float) -> str:
    n = max(1, int(seconds // 60))
    return f"{n} minute{'' if n == 1 else 's'}"


# ---------------------------------------------------------------------------------------------- the units

def unit_text(name: str = f"{UNIT}.service", *, user: str | None = None, home: str | None = None) -> str:
    """One of the engine's units as it is installed: the repository's file (scripts/systemd/‹name›) with this user,
    home and launcher filled in."""
    entry = pwd.getpwuid(os.getuid())
    user, home = user or entry.pw_name, home or entry.pw_dir
    return ((HERE / "systemd" / name).read_text(encoding="utf-8").replace("@OC_SH@", str(HERE / "oc.sh"))
            .replace("@USER@", user).replace("@HOME@", home).replace("@REPO@", str(HERE.parent)))


# @beacon[
#   id=oc-engine@install_commands,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=What oc.sh engine install runs, in order, each through sudo -n: write oc-engine.service and the check's oc-engine-check.service and .timer (tee, chmod 0644), daemon-reload, enable the keeper at boot without ever starting it, enable --now the check's timer (the check only reads and tells).,
# ]
def install_commands(unit_dir: Path = UNIT_DIR) -> list[list[str]]:
    """What `install` runs, in order (each through sudo -n): write each unit, reload, enable the keeper at boot (never
    start it), enable and start the check's timer."""
    commands = []
    for name in UNITS:
        target = unit_dir / name
        commands += [["sudo", "-n", "tee", str(target)], ["sudo", "-n", "chmod", "0644", str(target)]]
    return commands + [["sudo", "-n", "systemctl", "daemon-reload"],
                       ["sudo", "-n", "systemctl", "enable", f"{UNIT}.service"],
                       ["sudo", "-n", "systemctl", "enable", "--now", f"{CHECK}.timer"]]


# @beacon[
#   id=oc-engine@unit_state,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=systemctl's one reading of a unit (systemctl show --timestamp=unix): installed, enabled, active and its sub-state, frozen (FreezerState: the tripwire's halt freezes oc-engine), restarts (NRestarts: systemd's own restarts since the unit's last start), result, since (when it last became active); a failed reading says so in error. Read by engine status and the engine check.,
# ]
def unit_state(name: str = f"{UNIT}.service") -> dict:
    """systemctl's reading of one unit: installed, enabled, active, sub, frozen, restarts (systemd's automatic restarts
    since the unit's last start), result, since (when it last became active, epoch seconds); or error."""
    try:
        done = subprocess.run(["systemctl", "show", name, "--timestamp=unix", "--property=" + ",".join(SHOWN)],
                              capture_output=True, text=True, timeout=20)
        if done.returncode:
            raise subprocess.SubprocessError((done.stderr or done.stdout).strip()[:200] or f"exit {done.returncode}")
    except (OSError, subprocess.SubprocessError) as error:
        return {"installed": (UNIT_DIR / name).exists(), "enabled": "?", "active": "?",
                "error": f"unreadable ({type(error).__name__}: {error})"[:240]}
    seen = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
    since, restarts = seen.get("ActiveEnterTimestamp", "").lstrip("@"), seen.get("NRestarts", "")
    return {"installed": seen.get("LoadState") not in (None, "", "not-found"),
            "enabled": seen.get("UnitFileState") or "?", "active": seen.get("ActiveState") or "?",
            "sub": seen.get("SubState") or "?", "frozen": seen.get("FreezerState") in ("frozen", "freezing"),
            "restarts": int(restarts) if restarts.isdigit() else None, "result": seen.get("Result") or None,
            "since": float(since) if since.replace(".", "", 1).isdigit() else None}


# ---------------------------------------------------------------------------------------------- the check

def keeper_reading(*, patience: float = PATIENCE) -> dict:
    """The keeper's newest pass as a client of the store sees it: ``Store.open`` (as every caller opens it, waiting at
    most ``patience`` for another process's transaction), then Seats' heartbeat reader (``health.keeper``, the one the
    five-minute rule reads) → {pass, at, pid, errors}; {} when the keeper never ran on this store; {error} when the store
    cannot be opened or read in time (held by a transaction, damaged, missing: a missing file is never created here)."""
    from engine import store as engine_store
    from engine.seats import health
    path = engine_store.default_path()
    if not path.exists():
        return {"error": f"no engine store at {path}"}
    try:
        with engine_store.patience(patience), engine_store.Store.open(path) as store:
            beat = health.keeper(store)
    except Exception as error:  # noqa: BLE001 — locked past patience, damaged, unreadable: said, never raised
        return {"error": f"{type(error).__name__}: {' '.join(str(error).split())[:200]}"}
    return {} if beat is None else {k: beat.get(k) for k in ("pass", "at", "pid", "errors")}


def memory_path() -> Path:
    from engine.store import default_path
    return default_path().parent / MEMORY


def recall() -> dict:
    """The check's memory (what it last saw and what it has told); {} when there is none or it cannot be read."""
    try:
        found = json.loads(memory_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def remember(memory: dict) -> None:
    """Write the check's memory whole: beside the file, then renamed into place."""
    path = memory_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = path.with_name(f"{path.name}.partial-{os.getpid()}")
    with open(partial, "w", encoding="utf-8") as f:
        json.dump(memory, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(partial, 0o600)
    os.replace(partial, path)


@contextmanager
def _alone():
    """One check at a time (the timer's and one by hand): a second finds the lock held and does nothing."""
    path = memory_path().with_name(MEMORY + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(path, "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _halt() -> str | None:
    """The tripwire's one halt check (oc_tripwire.halt_in_force): a line while its halt stands, else None."""
    try:
        import oc_tripwire
        return oc_tripwire.halt_in_force()
    except Exception:  # noqa: BLE001 — no tripwire, no halt
        return None


def diagnose(unit: dict, readable: bool, restarting: bool) -> str:
    """Why the keeper is silent, the first that applies: stopped · unreadable · restarting · frozen · hung."""
    if not unit.get("installed") or unit.get("active") in ("inactive", "failed", "deactivating"):
        return "stopped"
    if not readable:
        return "unreadable"
    if restarting or unit.get("sub") == "auto-restart":
        return "restarting"
    return "frozen" if unit.get("frozen") else "hung"


# @beacon[
#   id=oc-engine@judge,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The engine check's decision, pure: silent when the keeper has not been seen passing for five minutes (health.STALE_AFTER, the heartbeat's one rule), counted from the later of its newest pass seen (the store's heartbeat, or the check's memory while the store cannot be opened) and a deliberate start of oc-engine (a start or the boot, never systemd's own restart: NRestarts grew); systemd restarting it at every look for five minutes is silence too. Diagnosed stopped · unreadable · restarting · frozen · hung; frozen while the tripwire's halt stands is halted (quiet); a keeper that passes but whose heartbeat carries its delivery table's error (health.TABLE) is the table outage; one whose heartbeat has said its passes cannot reach Workflowy (health.WORKFLOWY) at every look for fifteen minutes (WORKFLOWY_AFTER, from the first look that saw it; a readable heartbeat without it starts the count again, an unreadable store leaves it) is the workflowy outage; else passing (with the count so far) or starting.,
# ]
def judge(now: float, unit: dict, reading: dict, halt: str | None, memory: dict) -> dict:
    """One look's verdict, pure → {state, kind (the outage's, or None), silent_since (when the outage began),
    last_pass_at, pass, reason, facts, carry (what the memory keeps from this look)}. States: an outage's kind (stopped ·
    unreadable · restarting · frozen · hung; table: it passes, but cannot read its delivery table; workflowy: it passes,
    but none of its passes has reached Workflowy for fifteen minutes) · halted (frozen by the tripwire's halt: quiet) ·
    unsure (the store cannot be opened, five minutes not yet up) · starting (started, no pass yet, within its five
    minutes) · passing."""
    from engine.seats.health import STALE_AFTER, TABLE as TABLE_ERROR, WORKFLOWY as WORKFLOWY_ERROR
    restarts, before = unit.get("restarts"), memory.get("restarts")
    auto = restarts is not None and before is not None and restarts > before   # systemd restarted it since the last look
    restarting_since = (memory.get("restarting_since") or now) if auto else None
    readable = "error" not in reading
    table = ((reading.get("errors") or {}).get(TABLE_ERROR) or [None])[0] if readable else None
    unreached = ((reading.get("errors") or {}).get(WORKFLOWY_ERROR) or [None])[0] if readable else None
    unreached_since = (((memory.get("unreached_since") or now) if unreached else None) if readable
                       else memory.get("unreached_since"))   # an unreadable store neither starts nor ends the count
    long_unreached = unreached is not None and now - unreached_since >= WORKFLOWY_AFTER
    last_pass = max([t for t in ((reading.get("at") if readable else None), memory.get("last_pass_at")) if t],
                    default=None)
    started = unit.get("since") if unit.get("active") == "active" and not auto else None
    since = max([t for t in (last_pass, started) if t], default=None) or memory.get("first_look_at") or now
    silent = now - since > STALE_AFTER
    looping = restarting_since is not None and now - restarting_since > STALE_AFTER
    number = reading.get("pass") if readable else memory.get("last_pass")
    facts = {"installed": unit.get("installed"), "active": unit.get("active"), "sub": unit.get("sub"),
             "result": unit.get("result"), "restarts": restarts, "frozen": unit.get("frozen"),
             "unit_error": unit.get("error"), "error": reading.get("error"), "last_pass_at": last_pass, "pass": number,
             "table": table, "workflowy": unreached, "unreached_since": unreached_since}
    if unit.get("frozen") and halt:
        state, kind = "halted", None
        reason = f"{UNIT} is frozen by the tripwire's halt ({halt}); the check stays quiet until it is thawed"
    elif silent or looping:
        state = kind = diagnose(unit, readable, auto)
        reason = outage_words(kind, facts, since, now)
    elif not readable:
        state, kind = "unsure", None
        reason = (f"its store cannot be opened ({reading['error']}); the last pass seen {_hhmm(last_pass)}: told if "
                  "no pass is seen for five minutes")
    elif started and (last_pass or 0) < started:
        state, kind = "starting", None
        reason = f"{UNIT} started {_hhmm(started)}; no pass yet ({_minutes(now - started)} of its five)"
    elif table:   # its passes run, on a table it could not read: the doubt rule sends everything to the batch
        state = kind = TABLE
        reason = outage_words(kind, facts, since, now)
    elif long_unreached:   # its passes run, but none has reached Workflowy at any look for fifteen minutes
        state = kind = WORKFLOWY
        reason = outage_words(kind, facts, unreached_since, now)
    else:
        state, kind = "passing", None
        reason = (f"pass {number} at {_hhmm(last_pass)}" if last_pass else "no pass yet") + (
            f"; systemd has restarted it ({restarts} automatic restarts since its last start)" if auto else "") + (
            f"; its passes have not reached Workflowy since {_hhmm(unreached_since)} ({_minutes(now - unreached_since)} "
            f"of the {WORKFLOWY_AFTER / 60:.0f} that make an outage)" if unreached else "")
    carry = {"restarts": restarts if restarts is not None else before, "restarting_since": restarting_since,
             "last_pass_at": last_pass, "last_pass": number, "first_look_at": memory.get("first_look_at") or now,
             "unreadable_since": None if readable else (memory.get("unreadable_since") or now),
             "unreached_since": unreached_since}
    return {"state": state, "kind": kind, "silent_since": unreached_since if kind == WORKFLOWY else since,
            "last_pass_at": last_pass, "pass": number, "reason": reason, "facts": facts, "carry": carry}


def outage_words(kind: str, facts: dict, since: float, now: float) -> str:
    """One outage in words, for the alarm and `engine status`."""
    if kind == TABLE:
        return (f"{UNIT} passes (pass {facts.get('pass') or '?'} at {_hhmm(facts.get('last_pass_at'))}), but it cannot "
                f"read its delivery table ({facts.get('table')})")
    if kind == WORKFLOWY:
        return (f"{UNIT} passes (pass {facts.get('pass') or '?'} at {_hhmm(facts.get('last_pass_at'))}), but none of "
                f"its passes has reached Workflowy since {_hhmm(since)} ({_minutes(now - since)}); its heartbeat says: "
                f"{facts.get('workflowy')}")
    quiet = f"no pass since {_hhmm(since)} ({_minutes(now - since)})"
    if kind == "stopped":
        if facts.get("installed") is False:
            return f"{UNIT}.service is not installed; {quiet}"
        result = f" ({facts['result']})" if facts.get("result") not in (None, "success") else ""
        return f"{UNIT} is not running: its unit reads {facts.get('active') or '?'}{result}; {quiet}"
    if kind == "unreadable":
        return (f"the engine's store cannot be opened ({facts.get('error')}): a process holding its write transaction, "
                f"or a damaged file; {quiet.replace('no pass', 'no pass seen')}")
    if kind == "restarting":
        return (f"systemd keeps restarting {UNIT} ({facts.get('restarts')} automatic restarts so far): it dies before its "
                f"passes complete; the last pass began {_hhmm(facts.get('last_pass_at'))}")
    if kind == "frozen":
        return f"{UNIT} is frozen (systemctl freeze) and no tripwire halt stands; {quiet}"
    unit = "its unit's state could not be read" if facts.get("unit_error") else \
        f"its unit reads active ({facts.get('sub') or '?'})"
    return f"the keeper is hung: {unit}, but {quiet}"


def alarm_text(outage: dict, now: float, *, drill: bool = False) -> str:
    """The alarm: what is wrong and since when, what it means, the commands to look and to put it right."""
    kind, facts, since = outage["kind"], outage.get("facts") or {}, outage["since"]
    if kind == TABLE:
        return "\n".join([("DRILL, nothing was sent. " if drill else "")
                          + f"ENGINE TABLE UNREADABLE: {outage_words(kind, facts, since, now)}.", TABLE_MEANS,
                          f"Look: {LAUNCHER} engine status · {LAUNCHER} standing delivery (the table on disk, read now) "
                          "· config/delivery.toml",
                          f"Put the table right, then restart it (it reads its table once, at its start): sudo systemctl "
                          f"restart {UNIT}",
                          "The engine check tells you once more, when it reads its table again."])
    if kind == WORKFLOWY:
        return "\n".join([("DRILL, nothing was sent. " if drill else "")
                          + f"WORKFLOWY UNREACHABLE: {outage_words(kind, facts, since, now)}.", WORKFLOWY_MEANS,
                          f"Look: {LAUNCHER} engine status (every pass says whether it reached Workflowy) · whether "
                          "Workflowy itself loads; if it does, the Workflowy daemon may be what is stuck",
                          f"Nothing to restart in {UNIT}: every pass tries Workflowy again by itself.",
                          "The engine check tells you once more, when a pass reaches Workflowy again."])
    if kind == "frozen":
        fix = f"Thaw it: sudo systemctl thaw {UNIT}"
    elif kind == "stopped" and facts.get("installed") is False:
        fix = f"Install and start it: {LAUNCHER} engine install, then sudo systemctl start {UNIT}"
    else:
        fix = f"Restart it: sudo systemctl restart {UNIT}"
    return "\n".join([("DRILL, nothing was sent. " if drill else "")
                      + f"ENGINE DOWN: {outage_words(kind, facts, since, now)}.", MEANS,
                      f"Look: {LAUNCHER} engine status · systemctl status {UNIT} · journalctl -u {UNIT} -n 50", fix,
                      "The engine check tells you once more, when passes resume."])


def recovery_text(outage: dict, now: float, *, failure: dict | None = None, drill: bool = False) -> str:
    """The recovery: passes resumed at …, after how long with none, and whether the alarm ever reached anyone."""
    since, back = outage["since"], outage.get("resumed_at") or now
    if outage["kind"] == TABLE:
        text = (("DRILL, nothing was sent. " if drill else "")
                + f"ENGINE BACK: {UNIT} reads its delivery table again (pass {outage.get('pass') or '?'} at "
                f"{_hhmm(back)}); for {_minutes(back - since)} ({_hhmm(since)} to {_hhmm(back)}) everything it sent you "
                f"rode the batch. What the table sends at once goes at once again. {LAUNCHER} engine status shows it.")
    elif outage["kind"] == WORKFLOWY:
        text = (("DRILL, nothing was sent. " if drill else "")
                + f"WORKFLOWY BACK: {UNIT}'s passes reach Workflowy again (pass {outage.get('pass') or '?'} at "
                f"{_hhmm(back)}), after {_minutes(back - since)} without it ({_hhmm(since)} to {_hhmm(back)}). What "
                f"waited for it is done in its next passes. {LAUNCHER} engine status shows it.")
    else:
        text = (("DRILL, nothing was sent. " if drill else "")
                + f"ENGINE BACK: {UNIT} passes again (pass {outage.get('pass') or '?'} at {_hhmm(back)}), quiet for "
                f"{_minutes(back - since)} ({_hhmm(since)} to {_hhmm(back)}; it was {outage['kind']}). Batches, rings "
                f"and duty wakes resume by themselves; what fell due meanwhile is done in its next passes. {LAUNCHER} "
                "engine status shows it.")
    if not outage.get("told"):
        why = f" ({failure.get('detail')})" if failure and failure.get("detail") else ""
        text += f" The engine check could not tell you when it stopped{why}."
    return text


def _family(kind: str) -> str:
    """The outage a kind belongs to: every silence of the keeper is one (hung, then stopped, is still one), its table
    another, Workflowy a third."""
    return kind if kind in (TABLE, WORKFLOWY) else "silent"


def advance(now: float, verdict: dict, memory: dict) -> tuple[dict, dict | None]:
    """The check's memory after this look, and what it owes the primary now: None, or {what: alarm | recovery,
    outage}. An alarm once per outage (owed until it is handed over), one recovery when it ends. A keeper that does not
    pass, one that cannot read its table and one whose passes cannot reach Workflowy are three outages, each told: one
    that becomes another (a silence that becomes the table as it passes again on a table it cannot read, Workflowy
    unreachable that becomes a silence) opens a new one."""
    new = {**memory, **verdict["carry"], "last_look_at": now, "state": verdict["state"], "reason": verdict["reason"]}
    outage = memory.get("outage")
    if outage and verdict["kind"] and _family(outage["kind"]) != _family(verdict["kind"]):
        outage = None
    if verdict["kind"]:
        outage = {**(outage or {"since": verdict["silent_since"], "opened_at": now, "told": None}),
                  "kind": verdict["kind"], "reason": verdict["reason"], "facts": verdict["facts"]}
        new.update(outage=outage, recovery=None)    # a new silence supersedes a recovery not yet told
        return new, (None if outage.get("told") else {"what": "alarm", "outage": outage})
    if outage and verdict["state"] == "passing":
        new.update(outage=None, recovery={**outage, "resumed_at": verdict["last_pass_at"], "pass": verdict["pass"]})
    return new, ({"what": "recovery", "outage": new["recovery"]} if new.get("recovery") else None)


class _Tee(io.TextIOBase):
    """Prints through, and keeps what was printed (the send's REFUSED or NOT SENT line, for the memory)."""

    def __init__(self, stream):
        self.stream, self.kept = stream, io.StringIO()

    def write(self, text):
        self.stream.write(text)
        self.kept.write(text)
        return len(text)

    def flush(self):
        self.stream.flush()


def _last_word(printed: str) -> str | None:
    lines = [line.strip() for line in printed.splitlines() if line.strip()]
    said = [line for line in lines if line.startswith(("REFUSED", "NOT SENT", "NOT confirmed", "❌", "LOGGED ONLY"))]
    pick = said or lines
    return pick[-1][:240] if pick else None


def send(text: str, *, dry_run: bool = False, patience: float = PATIENCE) -> dict:
    """Tell the primary Manager ``text`` at once, as the engine check, through the side channel's own path: the duty
    directory read as every notice sender reads it (``oc_memory_cap.deliver``'s recipe: ``manager_state`` with no
    caller environment, ``local_duty`` when Workflowy cannot be read) and ``oc_steer.run_manager``, whose delivery
    table sends the Engine check label at once, straight to the primary: never into the inbox's queue, which the keeper
    itself batches. The keeper is not on this path; the store is read only for side readings that may fail (the inbox's
    and the roles' health, the primary's tenure), each within ``patience``, and the primary comes from Workflowy and
    the conversations. → {outcome: delivered · dispatched (handed over, unconfirmed; never resent blindly) · refused
    (nothing handed over: still owed, tried again at the next look) · dry run, to, message_id, detail, code}."""
    import asyncio
    from engine.store import patience as store_patience
    seen: dict = {}

    async def deliver() -> int:
        import oc_managers
        import oc_steer
        from engine.seats.policy import ENGINE_CHECK
        from oc_archive_schedule import local_duty
        who = {"kind": "session", "label": ENGINE_CHECK}
        state = local_duty(await oc_managers.manager_state(who=who, env={}))
        args = oc_steer.build_parser().parse_args(["--manager", "--asks", "--file", "-"])
        args.dry_run = dry_run
        args.automated_notice = True    # the check's memory is the record: nothing is captured in Workflowy
        args.on_dispatch = lambda info: seen.setdefault("dispatched", info)
        args.on_delivered = lambda info: seen.setdefault("delivered", info)
        return await oc_steer.run_manager(args, text, args.manager, who=who, state=state)

    shown = _Tee(sys.stdout)
    try:
        with store_patience(patience), redirect_stdout(shown):
            code = asyncio.run(deliver())
    except (Exception, SystemExit) as error:  # noqa: BLE001 — a send path's SystemExit ("OpenCode unavailable") too
        code, seen["error"] = 1, f"{type(error).__name__}: {' '.join(str(error).split())[:200]}"
    code = code if isinstance(code, int) else 1
    info = seen.get("delivered") or seen.get("dispatched") or {}
    outcome = ("delivered" if "delivered" in seen else "dispatched" if "dispatched" in seen
               else "dry run" if dry_run and code == 0 else "refused")
    target = info.get("target")
    return {"outcome": outcome, "code": code, "message_id": info.get("message_id"),
            "to": f"Manager-Session-{target}" if target else info.get("conversation"),
            "detail": seen.get("error") or (None if outcome in ("delivered", "dry run")
                                            else _last_word(shown.kept.getvalue()))}


# @beacon[
#   id=oc-engine@check,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=oc.sh engine check, run every minute by oc-engine-check.timer from outside the keeper: reads oc-engine's unit (unit_state), the keeper's heartbeat through a store opened within 5 s (keeper_reading) and the tripwire's halt; judge decides; it tells the primary Manager at once (send: oc_steer.run_manager as the Engine check notice sender, at once by the delivery table, never the inbox's queue) ONE alarm per outage, what is wrong since when, what it means, the commands to look and restart, and ONE recovery when passes resume; a keeper that passes but whose heartbeat says it cannot read its delivery table is an outage of its own (table), and so is one whose heartbeat has said at every look for fifteen minutes that its passes cannot reach Workflowy (workflowy; the keeper keeps that error on both beats through an outage), each told once and recovered once like the rest; quiet while the tripwire's halt freezes the keeper and for five minutes after a deliberate start or the boot. A send refused before it was handed over stays owed for the next look. Its memory is engine-check.json beside the store (write-then-rename); it never restarts, stops or thaws oc-engine and never writes its store. --dry-run changes nothing.,
# ]
def check(now: float | None = None, *, dry_run: bool = False, world: dict | None = None,
          patience: float = PATIENCE) -> dict:
    """One look → {state, reason, told (alarm · recovery · None), sent, owed, memory}. ``world`` (tests) passes the
    unit's reading (``unit``), the one thing read from systemd."""
    world = world or {}
    now = time.time() if now is None else now
    with _alone() as alone:
        if not alone:
            return {"state": "busy", "reason": "another engine check is looking now: nothing done", "told": None,
                    "sent": None, "owed": False, "memory": recall()}
        memory = recall()
        unit = world["unit"] if "unit" in world else unit_state()
        verdict = judge(now, unit, keeper_reading(patience=patience), _halt(), memory)
        new, owed = advance(now, verdict, memory)
        sent = None
        if owed is not None:
            text = (alarm_text(owed["outage"], now) if owed["what"] == "alarm" else
                    recovery_text(owed["outage"], now, failure=memory.get("last_failure")))
            sent = send(text, dry_run=dry_run, patience=patience)
            record = {"at": now, "kind": owed["outage"]["kind"], "since": owed["outage"]["since"], **sent}
            if sent["outcome"] in ("delivered", "dispatched"):
                if owed["what"] == "alarm":
                    new["outage"] = {**new["outage"], "told": record}
                    new["last_alarm"] = record
                else:
                    new["recovery"] = None
                    new["last_recovery"] = {**record, "resumed_at": owed["outage"].get("resumed_at")}
            elif sent["outcome"] == "refused":
                new["last_failure"] = {**record, "what": owed["what"]}
        if not dry_run:
            remember(new)
    return {"state": verdict["state"], "reason": verdict["reason"], "told": owed and owed["what"], "sent": sent,
            "owed": bool(sent and sent["outcome"] == "refused"), "memory": new}


def drill(kind: str, now: float | None = None, *, patience: float = PATIENCE) -> dict:
    """--drill KIND: that outage's message as of now, from made-up facts marked as a drill, routed through the real path
    as a dry run (the primary it resolves and the at-once route are printed); nothing is sent, the memory untouched."""
    from engine.seats.health import STALE_AFTER
    now = time.time() if now is None else now
    since = now - (WORKFLOWY_AFTER if kind == WORKFLOWY else STALE_AFTER) - 60
    facts = {"installed": True, "active": "failed" if kind == "stopped" else "active",
             "sub": {"stopped": "failed", "restarting": "auto-restart"}.get(kind, "running"),
             "result": "exit-code" if kind == "stopped" else "success", "restarts": 12 if kind == "restarting" else 0,
             "frozen": kind == "frozen", "error": "OperationalError: database is locked (a drill)" if kind == "unreadable"
             else None, "last_pass_at": now if kind in (TABLE, WORKFLOWY) else since, "pass": 1000,
             "table": "TableError: config/delivery.toml row 5 senders: unknown 'Engine check' (a drill)"
             if kind == TABLE else None,
             "workflowy": "unreachable at pass 999, the last to end: no answer to node read within 25 s; this pass "
             "tries again (a drill)" if kind == WORKFLOWY else None}
    outage = {"kind": "hung" if kind == "recovered" else kind, "since": since, "facts": facts,
              "told": {"at": since + STALE_AFTER} if kind == "recovered" else None}
    text = (recovery_text({**outage, "resumed_at": now, "pass": 1001}, now, drill=True) if kind == "recovered"
            else alarm_text(outage, now, drill=True))
    return {"drill": kind, "text": text, "sent": send(text, dry_run=True, patience=patience)}


# ---------------------------------------------------------------------------------------------- status

def status(as_json: bool) -> int:
    """`engine status`: the keeper's heartbeat and unit, and the check's timer and memory."""
    from engine.keeper import Keeper
    from engine.seats.health import STALE_AFTER
    from engine.store import Store, patience
    try:
        with patience(PATIENCE), Store.open() as store:
            beat, error = Keeper(store, boot_at=None).heartbeat(), None
    except Exception as e:  # noqa: BLE001 — a store that cannot be opened is said, and the rest still shown
        beat, error = None, f"{type(e).__name__}: {' '.join(str(e).split())[:200]}"
    unit, timer, memory = unit_state(), unit_state(f"{CHECK}.timer"), recall()
    fresh = beat is not None and time.time() - max(beat["started_at"] or 0, beat["ended_at"] or 0) <= STALE_AFTER
    if as_json:
        print(json.dumps({"heartbeat": beat, "fresh": fresh, "store_error": error, "unit": unit,
                          "check": {"timer": timer, "memory": memory}}, ensure_ascii=False, indent=1))
        return 0 if fresh else 2
    if error:
        print(f"Keeper: ⚠️ the engine's store could not be opened within {PATIENCE:g} s ({error})")
    elif beat is None:
        print("Keeper: has never run on this store (nothing wakes the standing roles' duties)")
    else:
        print(f"Keeper: pass {beat['pass']} · started {_at(beat['started_at'])} · ended {_at(beat['ended_at'])}"
              + ("" if fresh else f" · ⚠️ silent over {STALE_AFTER // 60:.0f} minutes: every role reads unknown"))
        for name, said in (beat.get("steps") or {}).items():
            print(f"  {name}: " + "; ".join(said))
        for name, errors in (beat.get("errors") or {}).items():
            print(f"  ⚠️ {name}: " + "; ".join(errors))
    print(f"Unit: {UNIT}.service · installed {'yes' if unit['installed'] else 'no'} · enabled {unit['enabled']} · "
          f"active {unit['active']}" + (" · ❄️ frozen" if unit.get("frozen") else ""))
    print(f"Check: {CHECK}.timer · installed {'yes' if timer['installed'] else 'no'} · enabled {timer['enabled']} · "
          f"active {timer['active']} · last look "
          + (f"{_at(memory['last_look_at'])}: {memory.get('state')} ({memory.get('reason')})"
             if memory.get("last_look_at") else "never"))
    if memory.get("outage"):
        o = memory["outage"]
        print(f"  ⚠️ outage since {_at(o['since'])} ({o['kind']}): "
              + (f"told {(o.get('told') or {}).get('to') or 'the primary'} at {_at(o['told']['at'])} "
                 f"({o['told'].get('outcome')})" if o.get("told") else "NOT yet told the primary"))
    for key, label in (("last_alarm", "last alarm"), ("last_recovery", "last recovery"), ("last_failure",
                                                                                         "last send refused")):
        if memory.get(key):
            x = memory[key]
            print(f"  {label}: {_at(x['at'])} · {x.get('kind')} → {x.get('to') or '?'} ({x.get('outcome')})"
                  + (f" · {x['detail']}" if x.get("detail") else ""))
        elif key != "last_failure":
            print(f"  {label}: none")
    return 0 if fresh else 2


# @beacon[
#   id=oc-engine@main,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=oc.sh engine status · pass · run · check · install (spec D0GOY0 §5): status reads the keeper's heartbeat (stale past five minutes; each step's errors, an unreadable delivery table's among them), its unit, and the engine check's timer and memory (last look, last alarm and recovery); pass runs one keeper pass by hand; run is the loop oc-engine.service keeps alive; check is one look from outside the keeper that tells the primary when it stops passing, cannot read its delivery table or has not reached Workflowy for fifteen minutes (--dry-run, --drill KIND send nothing); install writes the keeper's unit and the check's service and timer (sudo -n, this user's User/HOME and launcher), reloads, enables the keeper at boot without starting it and starts the check's timer (--print changes nothing).,
# ]
def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(prog="oc.sh engine", description=__doc__.split("\n\n")[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    status_ = verbs.add_parser("status", help="the keeper's last pass, its unit, and the engine check")
    status_.add_argument("--json", action="store_true")
    verbs.add_parser("pass", help="one keeper pass by hand")
    run = verbs.add_parser("run", help="the keeper's loop (the service)")
    run.add_argument("--passes", type=int, help="stop after this many passes")
    check_ = verbs.add_parser("check", help="one look from outside the keeper: tell the primary, once, when it stops "
                                            "passing, cannot read its table or has not reached Workflowy for 15 "
                                            "minutes, and once when that ends")
    how = check_.add_mutually_exclusive_group()
    how.add_argument("--dry-run", action="store_true", help="look, and print what it would send; change nothing")
    how.add_argument("--drill", choices=DRILLS, help="compose that outage's message as of now and route it as a dry "
                                                     "run; nothing is sent")
    check_.add_argument("--json", action="store_true")
    install = verbs.add_parser("install", help="install oc-engine.service (enabled, not started) and the check's timer "
                                               "(enabled and started)")
    install.add_argument("--print", action="store_true", help="show the units and the commands; change nothing")
    args = parser.parse_args(argv)

    if args.verb == "install":
        commands = install_commands()
        if args.print:
            for name in UNITS:
                print(f"# {UNIT_DIR / name}\n{unit_text(name)}")
            for command in commands:
                print("$ " + " ".join(command))
            return 0
        if os.getuid() == 0:
            print("oc.sh engine install: run it as the user the keeper runs as (it uses sudo -n itself)",
                  file=sys.stderr)
            return 2
        for command in commands:
            done = subprocess.run(command, input=unit_text(Path(command[3]).name) if command[2] == "tee" else None,
                                  capture_output=True, text=True, timeout=120)
            if done.returncode:
                print(f"oc.sh engine install: {' '.join(command)}: {(done.stderr or done.stdout).strip()[:300]}",
                      file=sys.stderr)
                return 2
        print(f"{UNIT}.service installed and enabled at boot (not started): sudo systemctl start {UNIT}\n"
              f"{CHECK}.timer installed, enabled and started: the engine check looks every minute "
              f"(oc.sh engine status shows it)")
        return 0

    if args.verb == "check":
        result = drill(args.drill) if args.drill else check(dry_run=args.dry_run)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=1, default=str))
        elif args.drill:
            print(f"Engine check drill ({args.drill}): {result['sent']['outcome']}"
                  + (f" · {result['sent']['detail']}" if result["sent"].get("detail") else ""))
        else:
            said, sent = f"Engine check: {result['state']} · {result['reason']}", result.get("sent")
            if sent:
                said += (f" · {result['told']} to the primary: {sent['outcome']}"
                         + (f" ({sent['to']})" if sent.get("to") else "")
                         + (f" · {sent['detail']}" if sent.get("detail") else ""))
            print(said)
        if args.drill:
            return 0 if result["sent"]["outcome"] == "dry run" else 1
        return 1 if result.get("owed") else 0

    if args.verb == "status":
        return status(args.json)
    from engine.keeper import Keeper, line
    from engine.store import Store
    store = Store.open()
    if args.verb == "run":
        Keeper(store).run(passes=args.passes, out=lambda text: print(text, flush=True))
        return 0
    report = Keeper(store).run_pass()
    print(line(report))
    return 2 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
