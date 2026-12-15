#!/usr/bin/env python3
"""oc.sh engine: the Engine Room's engine (spec [ap:D0GOY0] §5), its one loop, the keeper, and the check outside it.

    oc.sh engine status [--json]     the keeper's last pass (when, its steps, its errors) and the source it says it
                                     runs (cross-checked against its /proc cmdline), its system unit's state, and
                                     the engine check's: its timer, its last look, its last alarm and recovery, and the
                                     background jobs it watches
    oc.sh engine pass                one pass by hand (what the service runs every five seconds)
    oc.sh engine run [--passes N]    the loop itself: the system unit oc-engine.service runs this; it arms the keeper's
                                     capture (engine.capture) before its first pass
    oc.sh engine capture [--json]    save what the running keeper is doing now (every thread's stack, its pending asyncio
                                     tasks, its pass and step) in a folder of its own under the engine's captures/
                                     folder, and say where, or precisely why it could not; it restarts nothing
    oc.sh engine restart [--json]    the hung keeper's one remedy (Dan, [ap:16HJLP]): the capture first, then sudo -n
                                     systemctl restart oc-engine. A capture that fails is said first and never holds the
                                     restart. From a published snapshot it then waits briefly for the new MainPID's
                                     /proc cmdline (or refreshed heartbeat) to name the bound commit and says what it
                                     observed. Exit 0 captured and restarted · 3 restarted, the capture failed · 2 not
                                     restarted
    oc.sh engine check [--dry-run | --drill KIND] [--json]
                                     one look from outside the keeper (oc-engine-check.timer runs it every minute): when
                                     the keeper has not been seen passing for five minutes (hung, stopped, restarting,
                                     frozen with no tripwire halt standing, or its store unreadable), or it passes but
                                     its heartbeat says it cannot read its delivery table, or that its passes have not
                                     reached Workflowy for fifteen minutes, or that a step of its passes failed at one
                                     look and still fails at the next, it tells the primary Manager at once, once per
                                     outage, and once more when that ends; quiet while the tripwire's halt holds it
                                     frozen, and just after a start or the boot. The same look watches the background
                                     jobs (JOBS: the systemd rows of what should be running) from systemd's own record,
                                     and the parts with no systemd unit (OpenCode, the payload proxy, the Manager App,
                                     the Claude host, the NEXUS daemon, Dan's Workflowy workspace tab, two Windows
                                     tasks) by whether each answers, and tells the primary, once a job's runs keep
                                     failing, a run hangs, no run has ended well for too long, a unit in JOBS is not
                                     installed (LoadState=not-found), a service stays down, or
                                     the exporter's bookmark stands still, and once when it runs well again (a unit
                                     installed and deliberately switched off stays quiet); the Claude
                                     host's unowned processes, policy-overdue owners and stranded ineligible
                                     sessions are a row of their own, told again at each 20 more leaks than
                                     last told. With no Workflowy
                                     page registered it opens one replacement tab, once while that lasts (stray pages
                                     count as a tab: Dan's accepted limitation). --dry-run looks and prints what it would
                                     send, changing nothing; --drill KIND (hung, stopped, restarting, frozen,
                                     unreadable, table, workflowy, step, recovered) composes that message as of now and
                                     routes it the same way as a dry run, sending nothing.
    oc.sh engine daily [--dry-run]   the daily pass (oc-engine-daily.timer runs it once a day): one fresh frontier-model
                                     seat, started through the Desk's launcher, looks at the background jobs for what a
                                     script gets wrong: the system up and documented, the documentation against the
                                     scripts, the scripts against their files, the files against the databases, the
                                     listed sentinels present, the health of the parts with no systemd unit through
                                     their own status commands, landed-vs-live drift (installed unit templates, pinned
                                     copies, resident daemon commit lag, and expired dated policy exceptions), the runs,
                                     Git, the archives and the sizes. It may fix
                                     documentation, never a script, and tells the inbox when something is really wrong.
                                     --dry-run prints what it would look at; it starts nothing and writes nothing.
    oc.sh engine install [--print]   write oc-engine.service, the check's oc-engine-check.service and .timer, the
                                     daily pass's oc-engine-daily.service and .timer, the three on-demand mail worker
                                     templates oc-mail-{claude,opencode,antigravity}.service (never enabled) and the
                                     Desk sweep's oc-desk-sweep.{service,timer} into /etc/systemd/system (sudo -n),
                                     reload, enable the keeper at boot without starting it (`sudo systemctl start
                                     oc-engine` starts it), and enable and start the check, daily and sweep timers.
                                     --print shows the units and the commands, changing nothing.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import copy
import json
import math
import os
from pathlib import Path
import pwd
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from typing import NamedTuple
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import proc_witness as _proc_witness
from proc_witness import proc_witness, witness_matches
from published_source import commit_from_cmdline, identity_from_file, stable_entry

HERE = Path(__file__).resolve().parent
UNIT = "oc-engine"
CHECK = "oc-engine-check"
DAILY = "oc-engine-daily"
SWEEP = "oc-desk-sweep"
MAIL_UNITS = ("oc-mail-claude.service", "oc-mail-opencode.service", "oc-mail-antigravity.service")
MAIL_READBACK_S = 10.0
MAIL_SUDOERS = Path("/etc/sudoers.d/92-oc-mail-workers")
MAIL_SUDOERS_BOOTSTRAP = (
    'wsl.exe -d Ubuntu -u root -- bash -c "sed \'s/@USER@/daniel347x/\' '
    '/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/sudoers/92-oc-mail-workers '
    '> /etc/sudoers.d/92-oc-mail-workers.tmp && visudo -cf /etc/sudoers.d/92-oc-mail-workers.tmp '
    '&& install -o root -g root -m 0440 /etc/sudoers.d/92-oc-mail-workers.tmp '
    '/etc/sudoers.d/92-oc-mail-workers && rm /etc/sudoers.d/92-oc-mail-workers.tmp"')
UNIT_FILE = HERE / "systemd" / f"{UNIT}.service"
UNITS = (f"{UNIT}.service", f"{CHECK}.service", f"{CHECK}.timer",
         f"{DAILY}.service", f"{DAILY}.timer",
         *MAIL_UNITS,
         f"{SWEEP}.service", f"{SWEEP}.timer")                      # what install writes, in this order
UNIT_DIR = Path("/etc/systemd/system")
SHOWN = ("LoadState", "UnitFileState", "ActiveState", "SubState", "FreezerState", "NRestarts", "Result",
         "ActiveEnterTimestamp", "ExecMainStartTimestamp", "ExecMainExitTimestamp", "ExecMainStatus",
         "MainPID")      # unit_state's one systemctl reading
RESTART_WAIT = 180.0   # seconds `engine restart` gives systemctl (a hung Python ends at SIGTERM; systemd's stop wait)
CAPTURE_FIRST = ("hung", "unreadable")   # outages whose remedy restarts a live keeper: `engine restart` captures first
PATIENCE = 5.0     # seconds the check waits for the store: its own look, and every store read on its send path
MEMORY = "engine-check.json"          # what the check has told, beside the store and never in it
TABLE = "table"   # the outage of a keeper that passes but cannot read its delivery table (its heartbeat says so)
# The outage of a keeper that passes, but whose heartbeat has said for WORKFLOWY_AFTER that its passes cannot reach
# Workflowy (Dan, [ap:U34E1N]: fifteen minutes), counted from the first look that saw it.
WORKFLOWY = "workflowy"
WORKFLOWY_AFTER = 15 * 60.0
# The outage of a keeper that passes, but one of whose steps (any error its heartbeat carries but the table's and
# Workflowy's) raised at a look and still raises at a later look, two passes on (Desk-041, [ap:X4EJPL]).
STEP = "step"
STEP_SAID = 600   # characters of the failing steps' errors an alarm quotes: the whole alarm stays under the send's cap
DRILLS = ("hung", "stopped", "restarting", "frozen", "unreadable", TABLE, WORKFLOWY, STEP, "recovered")
LAUNCHER = f"bash {stable_entry('scripts/oc.sh', origin=__file__)}"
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
STEP_MEANS = ("Its other steps still run at every pass; this one does none of its work, and raises again at every "
              "pass, until what it names is put right.")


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
    home and launcher filled in. The launcher and the repository path are the canonical stable entries, never this
    snapshot's own path: a unit installed from a published snapshot still names the checkout every tick re-enters."""
    entry = pwd.getpwuid(os.getuid())
    user, home = user or entry.pw_name, home or entry.pw_dir
    return ((HERE / "systemd" / name).read_text(encoding="utf-8")
            .replace("@OC_SH@", str(stable_entry("scripts/oc.sh", origin=__file__)))
            .replace("@USER@", user).replace("@HOME@", home)
            .replace("@REPO@", str(stable_entry("", origin=__file__))))


# @beacon[
#   id=oc-engine@install_commands,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Engine installation starts with three read-only sudo -n -l preflights for literal system mail worker starts, never sudoers writes. It then installs every Engine unit including the halt-conditioned mail workers, reloads PID 1, enables the keeper without starting it and enables the check, daily and sweep timers; on-demand workers are never enabled.,
# ]
def install_commands(unit_dir: Path = UNIT_DIR) -> list[list[str]]:
    """Read-only mail launch preflight, then unit installation; sudoers is root-bootstrap authority only."""
    commands = [["sudo", "-n", "-l", "/usr/bin/systemctl", "start", "--no-block", unit] for unit in MAIL_UNITS]
    for name in UNITS:
        target = unit_dir / name
        commands += [["sudo", "-n", "tee", str(target)], ["sudo", "-n", "chmod", "0644", str(target)]]
    return commands + [["sudo", "-n", "systemctl", "daemon-reload"],
                       ["sudo", "-n", "systemctl", "enable", f"{UNIT}.service"],
                       ["sudo", "-n", "systemctl", "enable", "--now", f"{CHECK}.timer"],
                       ["sudo", "-n", "systemctl", "enable", "--now", f"{DAILY}.timer"],
                       ["sudo", "-n", "systemctl", "enable", "--now", f"{SWEEP}.timer"]]


# @beacon[
#   id=oc-engine@unit_state,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=systemctl's one reading of a unit (systemctl show --timestamp=unix; a user unit through systemctl --user, its manager found at XDG_RUNTIME_DIR, which a system unit's environment lacks): installed, enabled, active and its sub-state, frozen (FreezerState: the tripwire's halt freezes oc-engine), restarts (NRestarts: systemd's own restarts since the unit's last start), result, since (when it last became active), started (when its current or last run began), exited and status (ExecMainExitTimestamp, ExecMainStatus: when its last run's main process ended and its exit status, None while a run goes or before any: the engine check's record of a job whose journal holds no runs), main_pid (MainPID, None when there is none: for oc-engine the keeper's Python, since oc.sh execs it, which engine capture verifies); a failed reading says so in error. Read by engine status, the engine check (the keeper's unit, and each background job's service and timer) and engine capture/restart.,
# ]
def unit_state(name: str = f"{UNIT}.service", *, user: bool = False) -> dict:
    """systemctl's reading of one unit (``user``: of the user's own manager): installed, enabled, active, sub, frozen,
    restarts (systemd's automatic restarts since the unit's last start), result, since (when it last became active),
    started (when its current or last run began; both epoch seconds), exited and status (when its last run's main
    process ended, and its exit status; None while a run goes, systemd clears them at a start), main_pid (its main
    process, None when none: a candidate engine.capture verifies from /proc, never trusted alone); or error."""
    try:
        done = subprocess.run(["systemctl", *(["--user"] if user else []), "show", name, "--timestamp=unix",
                               "--property=" + ",".join(SHOWN)], capture_output=True, text=True, timeout=20,
                              env=_user_env() if user else None)
        if done.returncode:
            raise subprocess.SubprocessError((done.stderr or done.stdout).strip()[:200] or f"exit {done.returncode}")
    except (OSError, subprocess.SubprocessError) as error:
        return {"installed": None if user else (UNIT_DIR / name).exists(), "enabled": "?", "active": "?",
                "error": f"unreadable ({type(error).__name__}: {error})"[:240]}
    seen = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)

    def stamp(key):
        value = seen.get(key, "").lstrip("@")
        return float(value) if value.replace(".", "", 1).isdigit() else None
    restarts, main, status = seen.get("NRestarts", ""), seen.get("MainPID", ""), seen.get("ExecMainStatus", "")
    exited = stamp("ExecMainExitTimestamp")
    return {"installed": seen.get("LoadState") not in (None, "", "not-found"),
            "enabled": seen.get("UnitFileState") or "?", "active": seen.get("ActiveState") or "?",
            "sub": seen.get("SubState") or "?", "frozen": seen.get("FreezerState") in ("frozen", "freezing"),
            "restarts": int(restarts) if restarts.isdigit() else None, "result": seen.get("Result") or None,
            "since": stamp("ActiveEnterTimestamp"), "started": stamp("ExecMainStartTimestamp"),
            "exited": exited or None, "status": int(status) if exited and status.isdigit() else None,
            "main_pid": int(main) if main.isdigit() and int(main) > 0 else None}


def _user_env() -> dict:
    """The environment a user unit's reading needs: systemctl --user finds the user's manager at XDG_RUNTIME_DIR, which
    a system unit's process (the check runs as one) does not have."""
    return {**os.environ, "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"}


# ---------------------------------------------------------------------------------------------- the keeper's source

def _cmdline(pid: int | None) -> list[str]:
    """A live process's argv from /proc ([] when it cannot be read: gone, or not ours)."""
    if not pid:
        return []
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except (OSError, ValueError):
        return []
    return [part for part in raw.decode("utf-8", "replace").split("\0") if part]


def short(commit: str | None) -> str:
    """A commit as operator text: its first eight hex digits, or 'unknown'."""
    return (commit or "")[:8] or "unknown"


def beat_source(beat: dict | None) -> dict | None:
    """The identity a heartbeat carries: its own `source` key (status moves the steps entry there) or the steps JSON's,
    when one is an identity dict; None for an older keeper or one started outside a published snapshot."""
    found = (beat or {}).get("source")
    steps = (beat or {}).get("steps")
    if found is None and isinstance(steps, dict):
        found = steps.get("source")
    return found if isinstance(found, dict) else None


def heartbeat_source(*, patience: float = PATIENCE) -> dict | None:
    """The identity the running keeper wrote into its heartbeat JSON when it started, or None: an older keeper, one
    started outside a published snapshot, or a store that cannot be read now."""
    from engine.keeper import Keeper
    from engine.store import Store, patience as wait
    try:
        with wait(patience), Store.open() as store:
            beat = Keeper(store, boot_at=None).heartbeat()
    except Exception:  # noqa: BLE001 — an unreadable store is the caller's own status line, never this read's
        return None
    return beat_source(beat)


def _evidence(own: dict | None, live: str | None) -> dict:
    """One source record: the heartbeat's identity dict, its commit, the live process's commit, and whether they agree
    (None when either side is unknown: a disagreement is never inferred from a guess)."""
    commit = (own or {}).get("commit")
    return {"heartbeat": own, "commit": commit, "live": live,
            "agree": None if not commit or not live else commit == live}


def keeper_source(beat: dict | None, unit: dict | None) -> dict:
    """The keeper's source as `engine status` reports it: the commit its heartbeat says it started from, cross-checked
    against /proc/‹MainPID›/cmdline through commit_from_cmdline (the runtime-store or root-install path the live process
    names)."""
    return _evidence(beat_source(beat), commit_from_cmdline(_cmdline((unit or {}).get("main_pid"))))


def source_text(source: dict) -> str:
    """`engine status`'s and `engine restart`'s one source line: the heartbeat's commit and the live MainPID's own."""
    said = (f"heartbeat {short(source.get('commit'))}" if source.get("commit")
            else "heartbeat says no source (an older keeper)")
    live = (f"the MainPID's cmdline {short(source.get('live'))}" if source.get("live")
            else "no live MainPID names one")
    if source.get("agree") is True:
        return f"Source: {said} · {live}"
    if source.get("agree") is False:
        return f"Source: ⚠️ {said} · {live}: the live keeper does not run the heartbeat's commit"
    return f"Source: {said} · {live}"


# ---------------------------------------------------------------------------------------------- the check

# @beacon[
#   id=oc-engine@keeper_reading,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=The check's one read of the keeper's newest pass as a client of the store: Store.open within patience, then Seats' heartbeat reader (health.keeper) giving pass, at, pid and errors; an empty dict when the keeper never ran on this store, an error when it cannot be opened or read in time (a missing file is never created).,
# ]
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


def remember(memory: dict, path: Path | None = None) -> None:
    """Write the check's memory (or another record at ``path``: a daily pass's run.json) whole: beside the file, then
    renamed into place."""
    path = path or memory_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = path.with_name(f"{path.name}.partial-{os.getpid()}")
    with open(partial, "w", encoding="utf-8") as f:
        json.dump(memory, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(partial, 0o600)
    os.replace(partial, path)


@contextmanager
def _alone(path: Path | None = None):
    """One check at a time (the timer's and one by hand), or one daily pass's start (``path``, its lock): a second
    finds the lock held and does nothing."""
    path = path or memory_path().with_name(MEMORY + ".lock")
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


# ---------------------------------------------------------------------------------------------- the background jobs

class Job(NamedTuple):
    """One background job the check watches beside the keeper."""
    unit: str                    # its systemd unit (UNIT.service, and UNIT.timer for a timer's job); else its name
    what: str                    # what it is and when it runs, in the words of ✅ A HEALTHY SYSTEM [ap:813C0E]
    every: float | None = None   # a scheduled job: how often it runs, in seconds; None: a continuous service
    user: bool = False           # a user unit (systemctl --user)
    bookmark: bool = False       # the exporter: its bookmark in the write journal is watched too
    answers: str | None = None   # a part with no systemd unit: where it answers (answer), never read from systemd
    timer: str | None = None     # schedule source when not UNIT.timer, e.g. a parent's timer for an OnSuccess oneshot


MINUTE, HOUR, DAY = 60.0, 3600.0, 86400.0
# The Claude host's own answer, judged apart from its process count (Desk-108, [ap:R0UWHX]): both rows read the one
# answer the host gives at each look (job_readings), so neither outage hides the other.
CLAUDE_HEALTH = "claude-host-health"
# What the check watches beside the keeper: the systemd rows of ✅ A HEALTHY SYSTEM [ap:813C0E] (what should be
# running), less the keeper and this check, and the vendor's cloudflared-update; the daily pass among them (a start it
# could not make fails its unit). A timer's job is watched while its timer runs (an installed timer switched off, as
# `oc.sh export timer --off` leaves the exporter, is Dan's switch: quiet); a continuous service while it is enabled; a
# JOBS row whose unit is not installed (LoadState=not-found) raises once after five minutes until installed. The rows with no
# systemd unit (OpenCode, the payload proxy, the Manager App, the Claude host, the NEXUS daemon, Dan's Workflowy
# workspace tab, and the Windows tasks that leave a file behind) are watched by the fact their row's check reads
# (answer); the workspace tab's row also opens one replacement tab when none is registered (replace_workspace_tab). The
# one left out, the sign-in task agent-ecosystem-start-after-reboot, runs once at sign-in, and whether it is switched on
# only Task Scheduler can say, through Windows: the daily pass looks at it. The Claude host's answer is judged twice:
# CLAUDE_HEALTH, whether the host answers in time (its row of ✅ A HEALTHY SYSTEM), and claude-host, its native
# processes against its live sessions, plus owners overdue under its collection policy — both eligible and settled,
# unblocked ineligible ones ([ap:827QN4], [ap:TAISCC]).
JOBS = (
    Job("oc-export", "nexus-data, every program in Git, every minute", MINUTE, bookmark=True),
    Job("oc-vitals", "the once-a-minute system vitals log, every minute", MINUTE),   # oc.sh vitals --install
    Job("oc-history-capture", "the compact conversation copy to History, every 15 minutes", 15 * MINUTE),
    Job("oc-census", "the store census and bookkeeping pack, daily at 19:30 UTC", DAY),
    Job("oc-history-sweep", "the daily History Keep trim and verified originals", DAY),
    Job("oc-mem-ingest", "the Manager memory ingest, every 15 minutes", 15 * MINUTE),
    Job("oc-mem-claims", "the Manager memory claim writer, daily", DAY),
    Job("wsl-backup-15m", "the WSL file and conversation snapshot, every 15 minutes", 15 * MINUTE),
    Job("wsl-backup-1h", "the Workflowy cache copy and Library catch-up, hourly", HOUR),
    Job("wsl-backup-6h", "the usage and Claude host database copies, every 6 hours", 6 * HOUR),
    Job("wsl-backup-daily", "the daily base and local Git set, daily", DAY),
    Job("wsl-backup-library", "the Library set, daily on its own timer", DAY,
        timer="wsl-backup-library.timer"),
    Job("wsl-backup-weekly", "the backup read-back test, weekly", 7 * DAY),
    Job("oc-archive-daily", "the Workflowy archive, daily", DAY),
    Job(DAILY, "the engine's daily pass, a frontier model's look at the background jobs, daily", DAY),
    Job("oc-optimizer", "the wall-clock optimizer's doorbell and once-over across programs, every 30 minutes",
        30 * MINUTE),   # oc.sh optimizer install
    Job("oc-tripwire", "the WSL sentinel watcher, continuous"),
    Job("oc-memory-cap-watch", "the agent command memory cap and OOM watcher, continuous"),
    Job("cloudflared", "the Cloudflare phone door, continuous"),
    Job("usage-db-sample", "the usage meter readings, every 5 minutes", 5 * MINUTE, user=True),
    Job("usage-db-build", "the usage call ledger load, every 15 minutes", 15 * MINUTE, user=True),
    Job("usage-db-backup", "the usage ledger copy to the Library, daily", DAY, user=True),
    Job("oc-strands", "the waker of OpenCode sessions a restart left waiting, every 2 minutes", 2 * MINUTE, user=True),
    Job("oc-upgrade-watch", "the check for software upgrades, weekly", 7 * DAY, user=True),
    Job("oc-base-warm", "the keeper of warm Claude fork bases, every minute", MINUTE, user=True),
    Job("oc-phone-links", "the phone links and HTML reports server, continuous", user=True),
    Job("opencode", "the OpenCode background service, 127.0.0.1:4096, continuous", answers="opencode"),
    Job("payload-proxy", "the payload proxy for OpenCode provider traffic, 127.0.0.1:4097, continuous",
        answers="127.0.0.1:4097"),
    Job("manager-app", "the Manager App, desktop and phone, 127.0.0.1:9911, continuous", answers="127.0.0.1:9911"),
    Job("tailscale", "Windows Tailscale service, backend and health, every minute", answers="tailscale"),
    *(Job(f"tailscale-{port}", f"Tailscale Serve HTTPS on {port}, every minute", answers="tailscale")
      for port in ("443", "8501", "8505")),
    Job("claude-host", "the Claude processes not host-owned or overdue for collection, every minute",
        answers="claude-host"),
    Job(CLAUDE_HEALTH, "the Claude Code host, which supervises the native sessions, continuous", answers="claude-host"),
    Job("nexus-daemon", "the Workflowy MCP daemon (NEXUS), port 8766 on Windows, continuous", answers="workflowy"),
    Job("workflowy-tab", "Dan's Workflowy workspace tab, connected to the NEXUS broker from Chrome on Windows, "
        "continuous", answers="workflowy-tab"),
    Job("native-surface", "the native surface of Claude Code, Antigravity and OpenCode against the reviewed inventory, "
        "every minute", answers="native-surface"),
    Job("oc-tripwire-e", "the E: sentinel watcher, a Windows task, its heartbeat every 5 minutes", 5 * MINUTE,
        answers="file:/mnt/c/ProgramData/oc-tripwire/state.json"),
    Job("wsl-backup-watchdog", "the backup watchdog, a Windows task, hourly at :07", HOUR,
        answers="file:/mnt/e/WSL-Backup/receipts/watchdog-last.json"),
    Job("oc-desk-sweep", "the Desk's recovery sweep for pending deliveries, offer transfers and explain runs, "
        "every minute", MINUTE),
    Job("desk-health", "the Desk's post-cutover database health and retired Git path guard, every minute", MINUTE,
        answers="desk-health"),
    Job("mail-health", "the durable mailbox queue, stuck attempts, and system mail worker units, every minute", MINUTE,
        answers="mail-health"),
)
FAILING_AFTER = 15 * MINUTE   # failing: every run for this long has failed (two at least, for a job run hourly or more)
CALM_AFTER = 15 * MINUTE      # well again: its newest run passed, and none has failed for this long
STUCK_AFTER = HOUR            # the exporter's bookmark unmoved through an hour of its runs, the journal grown past it
RUNS_READ = 200               # the newest runs read from the journal at each look
POSITIONS_WAIT = 20.0         # seconds the exporter's two positions may take (its Git, on E:)
ANSWER_WAIT = 3.0             # seconds a part with no systemd unit has to answer (start_after_reboot.sh gives 3 s)
# Manager-Session-357's reading under Dan's approval, [ap:D21SGS]; not Dan's own numbers.
REAL_ANSWER_WAIT = 5.0        # total seconds for a real answer, not merely a connection or response headers
CLAUDE_PROCESS_EXCESS = 20   # unowned processes plus policy-overdue owners (eligible and stranded ineligible:
#                              [ap:827QN4], [ap:T2NC4O], [ap:TAISCC]); while that alarm stands told, also how far above
#                              the count it last told it tells again
CLAUDE_CLIMB_LOOKS = 3       # consecutive minute looks with rising counts, already above the excess line
CLAUDE_REFUSAL_TOP = 2       # top collection_refusal reasons named beside stranded ineligible sessions
CLAUDE_REFUSAL_CHARS = 120   # max characters per refusal reason so alarms stay comfortably under MANAGER_CAP
WORKSPACE_TAB = "workflowy-tab"   # Dan's workspace tab ([ap:CJAZVV]): the broker's pages through the workspace seam
WATCHDOG_ANSWERS = ("opencode", "workflowy", "claude-host", WORKSPACE_TAB, "native-surface", "mail-health")
TAILSCALE = "/mnt/c/Program Files/Tailscale/tailscale.exe"
WINDOWS_POWERSHELL = "/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe"
WINDOWS_CURL = "/mnt/c/WINDOWS/System32/curl.exe"
TAILSCALE_HOST = "workstation1.tailnet42a.ts.net"
TAILSCALE_SERVE = {"443": 9911, "8501": 8501, "8505": 8505}
TAILSCALE_WAIT = 12.0          # one shared, parallel Windows reading; each subprocess also has its own deadline
TAILSCALE_PAUSE = 3.0          # recheck before a repair, and after it, rather than resetting a passing service
PROC = Path("/proc")
# systemd's own record of a run's end, by its catalogued message ids (sd-messages.h), never by the words it logs:
SUCCEEDED = {False: "7ad2d189f7e94e70a38c781354912448",   # a system unit: "Deactivated successfully"
             True: "39f53479d3a045ac8e11786248231fbf"}    # a user manager logs that at debug only: its start job done
FAILED = "d9b373ed55a64feb8242e02dbe79a49c"               # "Failed with result '…'", with UNIT_RESULT, either manager
ENABLED = ("enabled", "enabled-runtime", "linked", "linked-runtime", "alias", "indirect")
OK = "ok"


def _late(job: Job) -> float:
    """How long a timer's job may go without a run that ended well: its period, and an hour or a quarter of it more."""
    return job.every + max(job.every / 4, HOUR)


def job_runs(name: str, *, user: bool = False) -> dict:
    """A unit's newest runs as systemd recorded them (journalctl, matched on its catalogued message ids: SUCCEEDED,
    FAILED) → {last_good, last_failure, result (the newest failure's UNIT_RESULT), failed (runs failed since the last
    good one), failing_since (the first of them), more (more failed than were read)}; {error} when unreadable."""
    match = ["--user", f"USER_UNIT={name}"] if user else ["_PID=1", f"UNIT={name}"]   # systemd's own records of it

    def read(ids, limit):
        done = subprocess.run(["journalctl", "--no-pager", "-o", "json", "--output-fields=MESSAGE_ID,UNIT_RESULT",
                               "-n", str(limit), *match, *(f"MESSAGE_ID={i}" for i in ids)],
                              capture_output=True, text=True, timeout=20)
        if done.returncode:
            raise subprocess.SubprocessError((done.stderr or done.stdout).strip()[:200] or f"exit {done.returncode}")
        rows = [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]
        return sorted((int(r["__REALTIME_TIMESTAMP"]) / 1e6, r.get("MESSAGE_ID") != FAILED, r.get("UNIT_RESULT"))
                      for r in rows)
    try:
        runs = read((SUCCEEDED[user], FAILED), RUNS_READ)
        good = [t for t, ok, _ in runs if ok]
        if not good and len(runs) >= RUNS_READ:     # every run read failed: its last good one is older
            good = [t for t, _, _ in read((SUCCEEDED[user],), 1)]
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        return {"error": f"unreadable ({type(error).__name__}: {' '.join(str(error).split())[:200]})"}
    last_good = good[-1] if good else None
    failed = [(t, word) for t, ok, word in runs if not ok]
    streak = [t for t, _ in failed if last_good is None or t > last_good]
    return {"last_good": last_good, "last_failure": failed[-1][0] if failed else None,
            "result": failed[-1][1] if failed else None, "failed": len(streak),
            "failing_since": streak[0] if streak else None, "more": len(streak) >= RUNS_READ}


def unit_last_run(service: dict) -> dict:
    """systemd's own record of a unit's newest run, from its one systemctl reading (unit_state: Result,
    ExecMainExitTimestamp, ExecMainStatus), for a unit whose journal holds no run records (its LogLevelMax keeps
    systemd's catalogued messages out, as oc-vitals' notice does) → job_runs' shape for that one run: {last_good}, or
    {last_failure, result, failed: 1, failing_since}; {} while a run goes (systemd clears them at a start) or before
    any has ended."""
    ended = service.get("exited")
    if not ended:
        return {}
    if service.get("result") == "success":
        return {"last_good": ended}
    word = service.get("result") or f"status {service.get('status')}"
    return {"last_failure": ended, "result": word, "failed": 1, "failing_since": ended}


def export_positions() -> dict:
    """The exporter's bookmark and the write journal's end, read as `oc.sh export status` reads them (its own Exporter
    and Journal), and only compared, never parsed → {cursor, end}; {} when the export is not set up; {error}."""
    try:
        import oc_export
        from oc_export_git import Repo
        settings = oc_export.load_settings()
        if not settings.configured:
            return {}
        exporter = oc_export.Exporter(Repo(settings.repository), None, settings,
                                      journal=oc_export.Journal(oc_export.journal_folder()))
        return {"cursor": exporter.cursor(), "end": exporter.journal.end()}
    except Exception as error:  # noqa: BLE001 — a reader that moved or broke is said, never raised
        return {"error": f"{type(error).__name__}: {' '.join(str(error).split())[:200]}"}


def _tailscale_command(argv: list[str], *, timeout: float = 8.0) -> dict:
    """One bounded Windows command; recover WSL interop for the system timer, which has no login-shell environment."""
    env = dict(os.environ)
    interop = env.get("WSL_INTEROP")
    if not interop or not Path(interop).exists():
        candidates = [Path("/run/WSL/1_interop"), *sorted(Path("/run/WSL").glob("*_interop"))]
        interop = next((str(path) for path in candidates if path.exists()), None)
    if interop:
        env["WSL_INTEROP"] = interop
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)
        # Neither an HTTP body nor Tailscale's AuthURL / peer keys may escape onto the alarm or action log.
        return {"code": done.returncode, "text": done.stdout.strip(),
                "error": f"exit {done.returncode}" if done.returncode else None}
    except (OSError, UnicodeError, subprocess.SubprocessError) as error:
        return {"code": None, "text": "", "error": type(error).__name__}


# @beacon[
#   id=oc-engine@tailscale_read,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=The minute check's one shared Windows Tailscale snapshot: service state, backend and health, persistent Serve handlers, and complete HTTPS GETs through all three watched tailnet addresses. Windows curl verifies TLS and finishes each body within five seconds; a separate loopback /m GET distinguishes an App failure. Independent JOBS rows keep one broken dashboard from hiding a later Manager App outage. Reads only; never copies authentication or peer data into check memory.,
# ]
def tailscale_read() -> dict:
    """Read the desktop's Tailscale and Serve path, not just listening ports. No request or body goes to a model."""
    commands = {
        "service": [WINDOWS_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'; (Get-Service -Name Tailscale).Status.ToString()"],
        "status": [TAILSCALE, "status", "--json"],
        "config": [TAILSCALE, "serve", "status", "--json"],
    }
    urls = {port: f"https://{TAILSCALE_HOST}" + ("" if port == "443" else f":{port}")
                 + ("/m" if port == "443" else "/") for port in TAILSCALE_SERVE}
    for key, url in {**urls, "local": "http://127.0.0.1:9911/m"}.items():
        commands[key] = [WINDOWS_CURL, "--silent", "--show-error", "--noproxy", "*", "--max-time", "5",
                         "--output", "NUL", "--write-out", "%{http_code}", url]
    with ThreadPoolExecutor(max_workers=len(commands)) as pool:
        pending = {key: pool.submit(_tailscale_command, argv) for key, argv in commands.items()}
        read = {key: future.result() for key, future in pending.items()}

    def document(key):
        try:
            value = json.loads(read[key]["text"]) if not read[key]["error"] else None
            if isinstance(value, dict):
                return value
        except (ValueError, TypeError):
            pass
        return None

    def http(key):
        result = read[key]
        code = int(result["text"]) if result["text"].isdigit() else None
        return {"ok": not result["error"] and code == 200, "status": code, "error": result["error"]}

    status, config = document("status"), document("config")
    if config is not None and any(not isinstance(config.get(key, {}), dict) for key in ("TCP", "Web")):
        config = None
    service = read["service"]["text"] if not read["service"]["error"] else None
    backend = status.get("BackendState") if status is not None else None
    health = status.get("Health") if status is not None else None
    faults = []
    if service != "Running":
        faults.append(f"Windows service {service or 'unreadable'}")
    if backend != "Running":
        faults.append(f"BackendState {backend or 'unreadable'}")
    if status is None or "Health" not in status or (health is not None and not isinstance(health, list)):
        faults.append("health unreadable")
    elif health:
        faults.append("health: " + "; ".join(" ".join(str(item).split())[:240] for item in health))
    self_status = status.get("Self") if status is not None else None
    if not isinstance(self_status, dict) or self_status.get("Online") is not True:
        faults.append("desktop not online in its tailnet")
    missing, endpoints = [], {}
    local = http("local")
    for port, target in TAILSCALE_SERVE.items():
        tcp = ((config or {}).get("TCP") or {}).get(port) or {}
        tcp = tcp if isinstance(tcp, dict) else {}
        web = ((config or {}).get("Web") or {}).get(f"{TAILSCALE_HOST}:{port}") or {}
        handlers = web.get("Handlers") if isinstance(web, dict) else None
        handler = handlers.get("/") if isinstance(handlers, dict) else None
        absent = config is not None and (not tcp.get("HTTPS") or handler is None)
        if absent:
            missing.append(port)
        mapped = bool(tcp.get("HTTPS")) and isinstance(handler, dict) and handler.get("Proxy") == \
            f"http://127.0.0.1:{target}"
        response = http(port)
        said = (f"{urls[port]}: HTTP {response['status'] or 'unavailable'}"
                + (f" ({response['error']})" if response["error"] else "")
                + ("" if mapped else "; Serve entry missing" if absent else
                   "; Serve configuration unreadable" if config is None else "; Serve target differs"))
        if port == "443":
            said += f"; Windows loopback /m: HTTP {local['status'] or 'unavailable'}"
            if local["error"]:
                said += f" ({local['error']})"
        endpoints[port] = {**response, "ok": mapped and response["ok"], "said": said}
    return {"ok": not faults, "said": "; ".join(faults) if faults else
            "Windows Tailscale service Running; BackendState Running; health clear; desktop online",
            "service_state": service, "backend_state": backend, "missing": missing,
            "urls": endpoints, "local_app": local}


# @beacon[
#   id=oc-engine@repair_tailscale,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Extend the existing minute check with Tailscale recovery, never a new daemon: pause and reread a failed snapshot, restart a non-running Windows service and restore only absent Serve entries, log each attempt and outcome to the existing journal, pause and verify again. A running service is not bounced for a backend state, health warning, App error or dashboard error; those still alarm. Dry runs only describe the proposed recheck; existing alarm and recovery delivery stays the owner.,
# ]
def repair_tailscale(seen: dict, *, dry_run: bool = False) -> dict:
    """Retry before healing a non-running Windows service or missing mapping; journal every attempted action."""
    if seen.get("ok") and all(row.get("ok") for row in seen["urls"].values()):
        return seen
    if dry_run:
        return {**seen, "said": seen["said"] + "; dry run: would pause, recheck and repair a down service or missing entry"}

    def log(action, **facts):
        record = {"at": _at(time.time()), "action": action, **facts}
        print("TAILSCALE WATCH " + json.dumps(record, ensure_ascii=False), flush=True)
        return record

    log("retry after a failed Tailscale or Serve reading", pause_s=TAILSCALE_PAUSE)
    time.sleep(TAILSCALE_PAUSE)
    current = tailscale_read()
    actions = []
    service = current.get("service_state")
    commands = []
    if service is not None and service != "Running":
        commands.append(("restart the non-running Windows Tailscale service",
                         [WINDOWS_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
                          "$ErrorActionPreference='Stop'; Restart-Service -Name Tailscale -ErrorAction Stop"]))
    for port in current.get("missing") or []:
        commands.append((f"restore Tailscale Serve HTTPS on {port}",
                         [TAILSCALE, "serve", "--bg", "--yes", f"--https={port}",
                          f"http://127.0.0.1:{TAILSCALE_SERVE[port]}"]))
    for action, argv in commands:
        log(action, outcome="attempting")
        done = _tailscale_command(argv, timeout=15.0)
        actions.append(log(action, outcome="failed" if done["error"] else "completed",
                           code=done["code"], error=done["error"]))
    if commands:
        log("verify Tailscale after repairs", pause_s=TAILSCALE_PAUSE)
        time.sleep(TAILSCALE_PAUSE)
        current = tailscale_read()
        log("Tailscale repair readback", service_ok=current["ok"],
            urls_ok={port: row["ok"] for port, row in current["urls"].items()})
    summary = "; ".join(f"{row['action']}: {row['outcome']}" for row in actions)
    return {**current, "actions": actions, "said": current["said"] + (f"; {summary}" if summary else "")}


# @beacon[
#   id=oc-engine@answer,
#   slice_labels=opc-engine,opc-host-callers,opc-engine-check,
#   kind=ast,
#   comment=Read-only component probes for the external minute check, including Room.mail_health plus failed system mail units, never paging on durable parked uncertainty. An unreadable mailbox is unknown, not healthy. Claude and Tailscale rows share their respective snapshots; other native, Desk, broker, port and file probes keep their existing readers. job_readings bounds each complete read; this function starts or repairs nothing.,
# ]
def answer(job: Job) -> dict:
    """Read a real cheap answer for the four watchdog parts, including full-body latency and count facts (the Claude
    host's, read once a look, is judged by two rows: CLAUDE_HEALTH and claude-host).

    job_readings imposes REAL_ANSWER_WAIT over this whole read, not an idle socket timeout. The daemon control GET
    only observes its snapshot: never POST, drain or restart. Tailscale has its shared bounded Windows reading;
    other ports and Windows files retain their old checks.
    Claude's alarm population is live excess plus settled, unblocked owners past the host's threshold and one
    collection cadence (with no shared collection hold or readback in progress), both collector-eligible (`overdue`)
    and collector-ineligible (`ineligible_overdue`, with the top one or two `collection_refusal` reasons). These are
    native settlement facts, not assignment-completion judgments: a session meant to be kept is marked a settlement
    blocker at its source, and normal idle retention within threshold is not a leak. One live record selection supplies
    both counts and policy facts; no second busy inventory is needed. The workspace tab reads the broker's roster
    (system.broker.status, oc_workflowy_tab's reader) and only the workspace seam says which registered page is Dan's
    workspace tab; this read opens nothing (replace_workspace_tab acts, from check). The native surface row reads
    ``oc_native.reading`` (its own host health call included); that reading opens nothing and starts no check
    (start_native_checks acts, from check). The desk-health row returns ``desk_health_reading()``: quiet ``off`` until
    the Desk cutover is live, then the one read-only health reading (sweep heartbeat, delivery counts, retired Git
    paths); it writes nothing either.
    """
    where = job.answers
    started = time.monotonic()
    try:
        if where == "tailscale":
            return tailscale_read()
        if where == WORKSPACE_TAB:
            import asyncio
            import oc_workflowy_tab as tab

            async def read():
                client = tab.TabClient()
                client.deadline = started + REAL_ANSWER_WAIT   # its handshake and the read, within the same bound
                async with client as wf:
                    return await tab.broker_status(wf)
            status = asyncio.run(read())
            found = tab.workspace_endpoints(status)
            elapsed = time.monotonic() - started
            strays = Counter(_page_name(e.get("url") if isinstance(e, dict) else None)
                             for e in status["endpoints"] if not any(e is f for f in found))
            pages = ", ".join(f"{name} ×{n}" if n > 1 else name for name, n in strays.most_common())[:240]
            if found:
                seen = found[0].get("seconds_since_seen")
                said = (f"a workspace tab is registered: {found[0].get('url')}"
                        + (f" (seen {seen:g} s ago)" if type(seen) in (int, float) else "")
                        + (f" and {len(found) - 1} more" if len(found) > 1 else "")
                        + (f"; other pages: {pages}" if pages else ""))
            elif status["endpoints"]:
                said = (f"no workspace tab: the broker lists {len(status['endpoints'])} pages, none of them a workspace "
                        f"tab ({pages})")
            else:
                said = "no workspace tab: the broker lists no Workflowy page at all"
            return {"ok": elapsed < REAL_ANSWER_WAIT, "elapsed_s": elapsed, "pages": len(status["endpoints"]),
                    "workspace": [{"url": e.get("url"), "seconds_since_seen": e.get("seconds_since_seen"),
                                   "connection_id": e.get("connection_id")} for e in found],
                    "said": f"{said}; the broker answered in {elapsed:.3f} s"}
        if where.startswith("file:"):
            path = Path(where[5:])
            if not path.parent.is_dir():
                return {"off": f"{path.parent} is not here: not set up on this machine"}
            try:
                return {"written": path.stat().st_mtime, "said": str(path)}
            except FileNotFoundError:
                return {"written": None, "said": str(path)}
        if where == "claude-host":
            from oc_backend import connect, question_pages, seat_busy
            from claude_headless.client import ask_live
            from claude_headless.settlement import settlement_blockers
            host = connect(require_seats=False, wait=False)
            rows = question_pages(ask_live, host.call, fields="record")
            live, busy = len(rows), sum(seat_busy(row) for row in rows)
            cadence = (host.health or {}).get("collection_cadence_seconds")
            if type(cadence) not in (int, float) or not math.isfinite(cadence) or cadence <= 0:
                raise ValueError("the host returned no collection cadence")
            overdue = ineligible = ineligible_overdue = 0
            refusals: Counter[str] = Counter()
            for row in rows:
                eligible = row.get("collection_eligible")
                if type(eligible) is not bool:
                    raise ValueError("the host returned no collection eligibility")
                age, threshold = row.get("settled_age_seconds"), row.get("collection_threshold_seconds")
                if ("settled_age_seconds" not in row or type(row.get("collection_check_in_progress")) is not bool
                        or type(threshold) not in (int, float) or not math.isfinite(threshold) or threshold < 0
                        or (age is not None and
                            (type(age) not in (int, float) or not math.isfinite(age) or age < 0))):
                    raise ValueError("the host returned an unreadable collection age or threshold")
                past = (age is not None and age >= threshold + cadence
                        and not row.get("collection_check_in_progress")
                        and not settlement_blockers(row, require_native=True))
                if eligible:
                    if past:
                        overdue += 1
                else:
                    ineligible += 1
                    if past:
                        ineligible_overdue += 1
                        refusals[_refusal_reason(row)] += 1
            top_refusals = [{"reason": reason, "count": n}
                            for reason, n in sorted(refusals.items(), key=lambda item: (-item[1], item[0]))
                            [:CLAUDE_REFUSAL_TOP]]
            refusal_text = _format_refusals(top_refusals, ineligible_overdue)
            ineligible_said = (f"{ineligible} ineligible ({ineligible_overdue} overdue"
                               + (f": {refusal_text}" if refusal_text else "") + ")")
            count = claude_processes()
            elapsed = time.monotonic() - started
            return {"ok": elapsed < REAL_ANSWER_WAIT, "elapsed_s": elapsed, "processes": count, "live": live,
                    "busy": busy, "idle": live - busy, "overdue": overdue, "ineligible": ineligible,
                    "ineligible_overdue": ineligible_overdue, "ineligible_refusals": top_refusals,
                    "gap_against_live": count - live, "gap_against_busy": count - busy,
                    "said": f"its health and session counts answered in {elapsed:.3f} s; "
                            f"{count} Claude processes; {live} host-live sessions "
                            f"({busy} busy/active, {live - busy} idle); {overdue} overdue for collection; "
                            f"{ineligible_said}"}
        if where == "opencode":
            from oc_client import oc_get
            info = oc_get("/api/info", timeout=REAL_ANSWER_WAIT)
            if not isinstance(info, dict) or type(info.get("pid")) is not int or info["pid"] <= 0:
                raise ValueError("OpenCode info returned no process PID")
            elapsed = time.monotonic() - started
            return {"ok": elapsed < REAL_ANSWER_WAIT, "elapsed_s": elapsed, "pid": info["pid"],
                    "said": f"its API info answered in {elapsed:.3f} s"}
        if where == "workflowy":
            from oc_view import _mcp_url, _token
            token = _token()
            request = Request(_mcp_url().rstrip("/") + "/_nexus/drain",
                              headers={"Accept": "application/json",
                                       **({"Authorization": f"Bearer {token}"} if token else {})})
            with urlopen(request, timeout=REAL_ANSWER_WAIT) as response:
                snapshot = json.load(response)
                if response.status != 200 or not isinstance(snapshot, dict) or not (
                        snapshot.get("instance_id") and snapshot.get("pid")):
                    raise ValueError("the daemon returned no usable control snapshot")
            elapsed = time.monotonic() - started
            return {"ok": elapsed < REAL_ANSWER_WAIT, "elapsed_s": elapsed,
                    "said": f"its read-only control snapshot answered in {elapsed:.3f} s"}
        if where == "native-surface":
            import oc_native
            return oc_native.reading()      # the one reading; the row's one act runs from check, never here
        if where == "desk-health":
            return desk_health_reading()
        if where == "mail-health":
            from engine.room import Room
            from engine.store import Store, patience as store_patience
            with store_patience(REAL_ANSWER_WAIT), Store.reader() as store:
                health = _mail_data(Room(store).mail_health())
            failed = []
            for unit in MAIL_UNITS:
                done = subprocess.run(["systemctl", "is-failed", unit], capture_output=True, text=True,
                                      timeout=max(0.001, REAL_ANSWER_WAIT - (time.monotonic() - started)))
                state = done.stdout.strip()
                if state == "failed":
                    failed.append(unit)
                elif state not in ("active", "inactive", "activating", "deactivating", "reloading"):
                    raise OSError(f"mail worker state is unreadable: {unit}")
            bad = any(health[key] for key in ("overdue_pending", "stuck_sending", "actionable_uncertain")) or bool(failed)
            return {"ok": not bad, "state": "unhealthy" if bad else OK, **health, "failed_units": failed,
                    "said": f"mail queue: {len(health['overdue_pending'])} overdue pending, "
                            f"{len(health['stuck_sending'])} stuck sending, "
                            f"{len(health['actionable_uncertain'])} overdue uncertain probes; "
                            f"{len(failed)} failed mail units; "
                            f"{health['durable_uncertain_count']} durable uncertain messages (informational)"}
        host, _, port = where.rpartition(":")
        socket.create_connection((host, int(port)), timeout=ANSWER_WAIT).close()
        return {"ok": True, "said": f"it takes a connection at {where}"}
    except Exception as error:  # noqa: BLE001 — refused, timed out, gone, unreadable: said as the fault, never raised
        if where == "mail-health":
            return {"ok": False, "state": "unknown", "said": f"mail health is unknown ({type(error).__name__})"}
        if where in WATCHDOG_ANSWERS:
            # Do not quote a remote body, URL or auth exception: credentials never belong on the status line.
            return {"ok": False, "elapsed_s": time.monotonic() - started,
                    "said": f"its real answer failed ({type(error).__name__})"}
        said = f"{type(error).__name__}: {' '.join(str(error).split())}"[:200]
        return {"ok": False, "said": ("it does not answer its health call" if where == "claude-host" else
                                      f"{where[5:]} cannot be read" if where.startswith("file:") else
                                      f"nothing answers at {where}") + f" ({said})"}


# @beacon[
#   id=oc-engine@desk_health_reading,
#   slice_labels=opc-engine,opc-desk-rulings,
#   kind=ast,
#   comment=Read-only Desk health in production Before (origin/main 2e344e4ea): delegates live delivery judgments to Room.mail_health scoped to Desk ruling and notice mail alongside sweep heartbeat, abandoned-run, and retired-Git checks. Inactive on staging d2/part2 where Room.mail_health is removed in rebuilt Room.,
# ]
def desk_health_reading(*, cfg=None, desk=None, now_ms=None) -> dict:
    """The Desk's post-cutover health, read-only: ``off`` only when the store is genuinely absent, pre-D-1 (its
    ``engine_schema`` lacks ``desk``), or not at the exact live protocol; otherwise the sweep's heartbeat, the
    deliveries that need it, the abandoned runs, and whether the retired Git paths still resolve.

    ``cfg`` (the memory config) supplies ``engine_store_path`` and ``nexus_data``; with no ``desk`` seam the reader
    is opened here and closed. Every other unreadable store fails closed (``ok: False``), never ``off``. The
    retired-path guard asks Git only once the store records an archive commit: missing ``nexus_data``, a nonzero
    ``git ls-tree`` exit, an ``OSError`` or a ``TimeoutExpired`` (``timeout=5``) appends a concrete problem and sets
    ``ok: False``, while only an empty successful listing proves the retired paths absent. Nothing here writes: one
    read snapshot, and the answer ``_job_verdict`` judges for the ``desk-health`` row.
    """
    if cfg is None:
        try:
            from memory import config as memory_config
            cfg = memory_config.load()
        except Exception:  # noqa: BLE001 — no readable config: the store path and nexus_data are simply absent
            cfg = {}
    at = int(time.time() * 1000) if now_ms is None else int(now_ms)
    owned = desk is None
    if owned:
        import sqlite3
        from engine.desk import Desk
        from engine.store import Store, StoreError, WriteRefused, default_path
        raw_path = (cfg or {}).get("engine_store_path")
        try:
            store_path = (Path(raw_path) if raw_path else default_path()).expanduser().resolve()
            exists = store_path.exists()
        except OSError as error:
            problem = f"Desk store path cannot be inspected ({type(error).__name__}: {error})"
            return {"ok": False, "said": problem, "problems": [problem]}
        if not exists:
            return {"off": "Desk cutover is not live yet"}
        try:
            desk = Desk.reader(raw_path)
        except WriteRefused as error:
            lacks_desk = False
            try:
                with Store.reader(raw_path) as st:
                    lacks_desk = not bool(st.read("SELECT 1 FROM engine_schema WHERE name='desk'"))
            except (StoreError, sqlite3.Error, OSError):
                lacks_desk = False
            if lacks_desk:
                return {"off": "Desk cutover is not live yet"}
            problem = f"Desk store cannot be read ({type(error).__name__}: {error})"
            return {"ok": False, "said": problem, "problems": [problem]}
        except (StoreError, sqlite3.Error, OSError) as error:
            problem = f"Desk store cannot be read ({type(error).__name__}: {error})"
            return {"ok": False, "said": problem, "problems": [problem]}
    try:
        from engine.desk import PROTOCOL_VERSION
        if desk.cutover_status() != (PROTOCOL_VERSION, "live"):
            return {"off": "Desk cutover is not live yet"}
        with desk.store.read_snapshot() as snap:
            counters = {row["key"]: dict(row) for row in snap.read(
                "SELECT key, value, text_value FROM desk_counters"
                " WHERE key IN ('archive_commit','sweep_heartbeat')")}
            heartbeat_row = counters.get("sweep_heartbeat")
            heartbeat = heartbeat_row["value"] if heartbeat_row is not None else None
            archive_commit = (counters.get("archive_commit") or {}).get("text_value") or ""
            from engine.room import Room
            mail_answer = Room(desk.store).mail_health(
                now=at / 1000.0, sender="desk", kinds=("ruling", "notice"),
                overdue_pending_s=600.0, stuck_sending_s=600.0, unresolved_uncertain_s=600.0)
            mail = mail_answer.get("data") or {}
            mail_problem = ((mail_answer.get("error") or {}).get("message")
                            if mail_answer.get("error") else None)
            if mail_problem:
                active_work, stalled, troubled = 0, 0, 0
            elif mail.get("available") is False:
                active_work = snap.read(
                    "SELECT COUNT(*) FROM desk_rulings WHERE legacy_imported=0"
                    " AND delivery_state IN ('pending','claimed','dispatched','uncertain')")[0][0]
                stalled = snap.read(
                    "SELECT COUNT(*) FROM desk_rulings WHERE legacy_imported=0"
                    " AND delivery_state IN ('pending','dispatched') AND updated_at_ms <= ?", (at - 600_000,))[0][0]
                troubled = snap.read(
                    "SELECT COUNT(*) FROM desk_rulings WHERE legacy_imported=0"
                    " AND delivery_state IN ('uncertain','failed','returned')")[0][0]
            else:
                active_work = mail["active_work_count"]
                stalled = len(mail["overdue_pending"]) + len(mail["stuck_sending"])
                troubled = len(mail["actionable_uncertain"]) + len(mail["returned"])
            abandoned_runs = snap.read("SELECT COUNT(*) FROM desk_runs WHERE state='abandoned'")[0][0]
        problems, git_paths_present = [], []
        if mail_problem:
            problems.append(f"mail health is unknown: {mail_problem}")
        if heartbeat is None:
            problems.append("no sweep heartbeat has been stamped")
        elif active_work > 0 and at - heartbeat > 300_000:
            problems.append(f"the sweep's heartbeat is {_minutes((at - heartbeat) / 1000)} old "
                            f"with {active_work} active work")
        if stalled:
            problems.append(f"{stalled} delivery(ies) stuck past ten minutes")
        if troubled:
            problems.append(f"{troubled} uncertain or failed delivery(ies)")
        if abandoned_runs:
            problems.append(f"{abandoned_runs} abandoned run(s)")
        nexus_data = (cfg or {}).get("nexus_data")
        if archive_commit:
            if not nexus_data or not Path(nexus_data).is_dir():
                problems.append(f"retired Git path check unreadable: nexus_data missing ({nexus_data!r})")
            else:
                try:
                    found = subprocess.run(
                        ["git", "-C", str(nexus_data), "ls-tree", "-z", "--name-only", "HEAD",
                         "--", "memory/rulings", "memory/desk-modes.yaml"],
                        capture_output=True, text=True, timeout=5)
                except (OSError, subprocess.TimeoutExpired) as error:
                    problems.append(f"retired Git path check unreadable ({type(error).__name__}: {error})")
                else:
                    if found.returncode != 0:
                        err = " ".join((found.stderr or found.stdout or "").split())[:200]
                        problems.append(
                            f"retired Git path check failed (git ls-tree exit {found.returncode}"
                            + (f": {err}" if err else "") + ")"
                        )
                    else:
                        for path in (p for p in found.stdout.split("\x00") if p):
                            git_paths_present.append(path)
                            problems.append(f"retired Git path still present: {path}")
        return {"ok": not problems,
                "said": "; ".join(problems) if problems else "Desk live, sweep healthy, retired Git paths absent",
                "problems": problems, "sweep_heartbeat_ms": heartbeat, "active_work": active_work,
                "stalled": stalled, "troubled": troubled, "abandoned_runs": abandoned_runs,
                "waiting_no_holder_count": mail.get("waiting_no_holder_count", 0),
                "sealed_returned_count": mail.get("sealed_returned_count", 0),
                "durable_uncertain_count": mail.get("durable_uncertain_count", 0),
                "git_paths_present": git_paths_present}
    finally:
        if owned:
            desk.close()


def _page_name(url) -> str:
    """A registered page in a few words for a status line: its host and path, never its fragment or query."""
    try:
        parts = urlsplit(url) if isinstance(url, str) else None
        return f"{parts.hostname}{parts.path or '/'}"[:60] if parts and parts.hostname else "a page with no URL"
    except ValueError:
        return "a page with an unreadable URL"


def _clip_refusal(text: str) -> str:
    cleaned = " ".join(text.split())
    return cleaned if len(cleaned) <= CLAUDE_REFUSAL_CHARS else cleaned[:CLAUDE_REFUSAL_CHARS - 1] + "…"


def _refusal_reason(row: dict) -> str:
    """One ineligible session's collection_refusal text, single-line and bounded for status and alarm lines."""
    raw = row.get("collection_refusal")
    if isinstance(raw, dict):
        raw = raw.get("text") or raw.get("code")
    text = _clip_refusal(raw) if isinstance(raw, str) else ""
    return text or "unspecified refusal"


def _format_refusals(raw, total: int = 0) -> str:
    """Top one or two collection_refusal reasons and their counts (e.g. ``unknown_env_names: FOO ×119``)."""
    items: list[tuple[str, int]] = []
    if isinstance(raw, dict):
        for reason, n in raw.items():
            if isinstance(reason, str) and reason.strip() and type(n) is int and n > 0:
                items.append((_clip_refusal(reason), n))
    elif isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                reason, n = entry.get("reason"), entry.get("count")
                if isinstance(reason, str) and reason.strip() and type(n) is int and n > 0:
                    items.append((_clip_refusal(reason), n))
            elif (isinstance(entry, (list, tuple)) and len(entry) == 2
                  and isinstance(entry[0], str) and entry[0].strip() and type(entry[1]) is int and entry[1] > 0):
                items.append((_clip_refusal(entry[0]), entry[1]))
    if not items:
        return ""
    top = sorted(items, key=lambda item: (-item[1], item[0]))[:CLAUDE_REFUSAL_TOP]
    shown = ", ".join(f"{reason} ×{n}" for reason, n in top)
    rest = max(0, total - sum(n for _, n in top)) if total else 0
    return f"{shown} (+{rest} other)" if rest else shown


# @beacon[
#   id=oc-engine@claude_processes,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Count native Claude processes cheaply from proc by exact comm or executable argument basename; never count context MCP children or a shell merely mentioning Claude. Exiting processes are normal races; unreadable coverage is a failed reading rather than a fabricated low count.,
# ]
def claude_processes() -> int:
    """Native Claude count, not its Python context children or shell command substrings."""
    count = 0
    for path in PROC.iterdir():
        if not path.name.isdigit():
            continue
        try:
            name = (path / "comm").read_text(encoding="utf-8").strip()
            if name == "claude":
                count += 1
            else:
                argv0 = (path / "cmdline").read_bytes().split(b"\0", 1)[0]
                count += os.path.basename(os.fsdecode(argv0)) == "claude"
        except (FileNotFoundError, ProcessLookupError):
            continue
    return count


# @beacon[
#   id=oc-engine@process_cpu,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Read OpenCode process identity and CPU counters through the shared proc_witness owner without a sleep or PowerShell, honoring the caller's explicit proc root. A saved PID and start identity must match witness_matches before the counter sample; replaced, mismatched or unreadable processes stay unavailable rather than becoming alarms.,
# ]
def process_cpu(pid: int, expected: dict | None = None) -> dict:
    """One cheap CPU counter sample; the process identity comes from proc_witness and a saved identity is checked
    for exact PID match and through witness_matches, so interval percent is calculated only from the previous
    minute's same process."""
    custom_proc = PROC != Path("/proc")
    if custom_proc:
        prev_proc = _proc_witness.PROC
        prev_boot = _proc_witness.BOOT_ID_PATH
        _proc_witness.PROC = PROC
        _proc_witness.BOOT_ID_PATH = PROC / "sys" / "kernel" / "random" / "boot_id"
    try:
        witness = proc_witness(pid)
        if witness is None:
            return {"error": "the saved OpenCode process has been replaced"}
        if expected is not None:
            expected_pid = expected.get("pid")
            if type(expected_pid) is not int or expected_pid != witness["pid"]:
                return {"error": "the saved OpenCode process has been replaced"}
            saved = {"pid": expected_pid, "start_ticks": expected.get("start_ticks"),
                     "boot_id": expected.get("boot")}
            if witness_matches(saved) is not True:
                return {"error": "the saved OpenCode process has been replaced"}
    finally:
        if custom_proc:
            _proc_witness.PROC = prev_proc
            _proc_witness.BOOT_ID_PATH = prev_boot
    try:
        return {"pid": witness["pid"], "start_ticks": witness["start_ticks"],
                "boot": witness["boot_id"],
                **_proc_witness.read_cpu_counters(pid, proc=PROC)}
    except (OSError, ValueError, IndexError):
        return {"error": "OpenCode CPU counters are unavailable in proc"}


# @beacon[
#   id=oc-engine@job_readings,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Read each JOBS service and its own or declared timer, reading journal runs only while that timer is active (note: unported JOBS still lists oc-base-warm with user=True, diverging from rebuilt oc_base_warm.install's /etc/systemd/system unit). Answer rows share one bounded probe per address, including all four Tailscale rows sharing one parallel Windows service/backend/Serve snapshot within TAILSCALE_WAIT. OpenCode CPU uses the answering or remembered PID.,
# ]
def job_readings(memory: dict | None = None) -> dict:
    """What systemd says of every job of JOBS → {unit: {service, timer, runs, positions}}: each unit's one reading
    (unit_state), and while its schedule timer runs (its own or a parent's for an OnSuccess oneshot), its service's
    runs from the journal (job_runs) and the exporter's positions; a
    watchdog rows → {answer}, a real answer within REAL_ANSWER_WAIT across the complete call. OpenCode CPU comes from
    proc using the answering PID, or the previous identity if its API is hung. Other parts retain twice ANSWER_WAIT.
    Rows that answer at one place share its one answer: the Claude host is asked once a look, and claude-host and
    CLAUDE_HEALTH each judge that answer. The four Tailscale rows share one TAILSCALE_WAIT reading."""
    memory = memory or {}
    readings, heard_at = {}, {}
    for job in JOBS:
        if job.answers in heard_at:     # asked already at this look: the same answer, judged by this row too
            readings[job.unit] = {"answer": heard_at[job.answers]}
            continue
        if job.answers:
            watchdog = job.answers in WATCHDOG_ANSWERS
            wait = TAILSCALE_WAIT if job.answers == "tailscale" else REAL_ANSWER_WAIT if watchdog else 2 * ANSWER_WAIT
            heard = _within(wait, lambda job=job: answer(job))
            if watchdog and "error" in heard:
                heard = {"ok": False, "elapsed_s": REAL_ANSWER_WAIT,
                         "said": f"no real answer within {REAL_ANSWER_WAIT:g} s"}
            if job.answers == "opencode":
                before = (memory.get(job.unit) or {}).get("answer") or {}
                old = before.get("cpu_sample") or {}
                pid = heard.get("pid") or before.get("pid")
                if pid:
                    heard.update(pid=pid, cpu_sample=process_cpu(pid, None if heard.get("pid") else old))
                else:
                    heard["cpu_sample"] = {"error": "no OpenCode process PID has been read yet"}
            readings[job.unit] = {"answer": heard}
            heard_at[job.answers] = heard
            continue
        seen = readings[job.unit] = {"service": unit_state(f"{job.unit}.service", user=job.user)}
        if job.every:
            seen["timer"] = unit_state(job.timer or f"{job.unit}.timer", user=job.user)
            if seen["timer"].get("active") == "active":
                seen["runs"] = job_runs(f"{job.unit}.service", user=job.user)
                if job.bookmark:
                    seen["positions"] = _within(POSITIONS_WAIT, export_positions)
    return readings


def _within(seconds: float, read) -> dict:
    """read(), or {error} when it has not answered within ``seconds``: the exporter's Git runs on E:, whose stall must not
    hold this oneshot unit (and so the next minute's look at the keeper); a read left behind ends with the unit."""
    box: dict = {}
    thread = threading.Thread(target=lambda: box.update(value=read()), daemon=True, name="engine-check-read")
    thread.start()
    thread.join(seconds)
    return box.get("value", {"error": f"no answer within {seconds:g} s"})


# @beacon[
#   id=oc-engine@diagnose,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Why a silent keeper is silent, the first that applies: stopped, unreadable, restarting, frozen or hung, from systemd's unit record, whether the store could be read, and whether systemd restarted it since the last look.,
# ]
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
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=The engine check's decision, pure: silent when the keeper has not been seen passing for five minutes (health.STALE_AFTER, the heartbeat's one rule), counted from the later of its newest pass seen (the store's heartbeat, or the check's memory while the store cannot be opened) and a deliberate start of oc-engine (a start or the boot, never systemd's own restart: NRestarts grew); systemd restarting it at every look for five minutes is silence too. Diagnosed stopped · unreadable · restarting · frozen · hung; frozen while the tripwire's halt stands is halted (quiet); a keeper that passes but whose heartbeat carries its delivery table's error (health.TABLE) is the table outage; one whose heartbeat has said its passes cannot reach Workflowy (health.WORKFLOWY) at every look for fifteen minutes (WORKFLOWY_AFTER, from the first look that saw it; a readable heartbeat without it starts the count again, an unreadable store leaves it) is the workflowy outage; one with any other error on its heartbeat (a step that raised, whatever the keeper names it) at a look and still there at a later look two passes on (the keeper says a pass's errors until the next pass ends, so one failing pass is gone by then) is the step outage, never a single look's; a look that cannot tell (an unreadable store, or a pass that missed Workflowy, whose steps' errors are the workflowy outage's) leaves that count, a readable heartbeat without the error ends it, a silent keeper starts it again; else passing (with the counts so far) or starting.,
# ]
def judge(now: float, unit: dict, reading: dict, halt: str | None, memory: dict) -> dict:
    """One look's verdict, pure → {state, kind (the outage's, or None), silent_since (when the outage began),
    last_pass_at, pass, reason, facts, carry (what the memory keeps from this look)}. States: an outage's kind (stopped ·
    unreadable · restarting · frozen · hung; table: it passes, but cannot read its delivery table; workflowy: it passes,
    but none of its passes has reached Workflowy for fifteen minutes; step: it passes, but a step of its passes raised
    at a look and still raises at a later one) · halted (frozen by the tripwire's halt: quiet) · unsure (the store cannot
    be opened, five minutes not yet up) · starting (started, no pass yet, within its five minutes) · passing."""
    from engine.seats.health import STALE_AFTER, TABLE as TABLE_ERROR, WORKFLOWY as WORKFLOWY_ERROR
    restarts, before = unit.get("restarts"), memory.get("restarts")
    auto = restarts is not None and before is not None and restarts > before   # systemd restarted it since the last look
    restarting_since = (memory.get("restarting_since") or now) if auto else None
    readable = "error" not in reading
    errors = (reading.get("errors") or {}) if readable else {}
    table = (errors.get(TABLE_ERROR) or [None])[0]
    unreached = (errors.get(WORKFLOWY_ERROR) or [None])[0]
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
    # Every other error on the heartbeat is a step that raised: each kept with the look that first saw it and the first
    # and last pass it was seen on. Two passes on, the row no longer holds the first pass's errors (the keeper says them
    # until the next pass ends), so the step failed again. Kept as it was at a look that cannot tell; started again by a
    # silence, or by pass numbers that went back (a store restored).
    steps, at = ({} if silent or looping else memory.get("steps") or {}), int(number or 0)
    if readable and not unreached and not (silent or looping):
        steps = {name: {**(steps[name] if name in steps and steps[name]["first"] <= at else
                           {"since": now, "first": at}), "last": at, "error": "; ".join(map(str, said))[:300]}
                 for name, said in sorted(errors.items()) if said and name not in (TABLE_ERROR, WORKFLOWY_ERROR)}
    failing = {name: step for name, step in steps.items() if step["last"] - step["first"] >= 2}
    step_since = min([step["since"] for step in failing.values()], default=None)
    facts = {"installed": unit.get("installed"), "active": unit.get("active"), "sub": unit.get("sub"),
             "result": unit.get("result"), "restarts": restarts, "frozen": unit.get("frozen"),
             "unit_error": unit.get("error"), "error": reading.get("error"), "last_pass_at": last_pass, "pass": number,
             "table": table, "workflowy": unreached, "unreached_since": unreached_since,
             "steps": {name: step["error"] for name, step in failing.items()}}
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
    elif failing:   # its passes run, but a step of them raised at a look and still raises at a later one
        state = kind = STEP
        reason = outage_words(kind, facts, step_since, now)
    else:
        state, kind = "passing", None
        reason = (f"pass {number} at {_hhmm(last_pass)}" if last_pass else "no pass yet") + (
            f"; systemd has restarted it ({restarts} automatic restarts since its last start)" if auto else "") + (
            f"; its passes have not reached Workflowy since {_hhmm(unreached_since)} ({_minutes(now - unreached_since)} "
            f"of the {WORKFLOWY_AFTER / 60:.0f} that make an outage)" if unreached else "") + (
            f"; its {' and '.join(steps)} step{'s' if len(steps) > 1 else ''} raised at "
            f"{_hhmm(min(step['since'] for step in steps.values()))}: told if still raising at the next look"
            if steps else "")
    carry = {"restarts": restarts if restarts is not None else before, "restarting_since": restarting_since,
             "last_pass_at": last_pass, "last_pass": number, "first_look_at": memory.get("first_look_at") or now,
             "unreadable_since": None if readable else (memory.get("unreadable_since") or now),
             "unreached_since": unreached_since, "steps": steps}
    return {"state": state, "kind": kind, "last_pass_at": last_pass, "pass": number, "reason": reason, "facts": facts,
            "silent_since": {WORKFLOWY: unreached_since, STEP: step_since}.get(kind, since), "carry": carry}


def judge_jobs(now: float, readings: dict, halt: str | None, memory: dict) -> dict:
    """The background jobs' decision, pure, judge's twin for the rows of JOBS → {unit: verdict, in the shape advance
    reads}, from facts a person sees in systemctl and journalctl, or for a part with no systemd unit whether it answers
    (job_readings), and the check's memory of each job:
    failing (every run for fifteen minutes has failed: two at least for a job run hourly or more often, its one run for
    a rarer job); hung or late (no run has ended well for its period and an hour more, a run going or none: a run that
    hangs never fails); stuck (the exporter's bookmark has not moved through an hour of its runs while the write journal
    grew past it); stopped (its timer enabled but not running), uninstalled (a systemd unit in JOBS with
    LoadState=not-found), down (a continuous service not running, or restarted at every look; a part with no unit that
    does not answer, or a Windows task's file older than two of its periods and a minute) and unreadable, each once it
    has lasted five minutes; else watching (a fault not yet past its limit), ok (its newest run passed and none has
    failed for fifteen minutes), off (installed and switched off — Dan's switch — or omitted from a partial reading) or
    halted (the tripwire's halt stands: quiet). The real-answer watchdogs (OpenCode, the NEXUS daemon, the
    Claude host's answer, CLAUDE_HEALTH, and its count, claude-host, and Dan's Workflowy workspace tab) use FAILING_AFTER
    and CALM_AFTER, not the older connection-only rows' five-minute rule; the count holds its episode at a look without
    a count, and while its alarm stands told asks for it again at CLAUDE_PROCESS_EXCESS above the leaks last told
    (again). With no workspace tab registered, the workspace tab's verdict also carries launch, the route check opens
    once per episode (until the row is ok again)."""
    return {job.unit: _job_verdict(now, job, readings.get(job.unit) or {}, halt, memory.get(job.unit) or {})
            for job in JOBS}


# @beacon[
#   id=oc-engine@_job_verdict,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=One job's verdict under judge_jobs: halted while tripwire halt stands; systemd JOBS distinguish missing units, omitted readings and disabled schedules, and judge scheduled runs or continuous services. Answer rows retain separate Claude latency and leak verdicts, one workspace replacement per episode, port or task-file freshness, and the native-surface row: any item tells at once as kind unreviewed, unread alone is watching, and its unchecked check items ride out as the verdict's checks (a sibling of facts, never persisted); a retell on a told outage lists the keys the last alarm did not hand over first. Tailscale service and three HTTPS rows judge their own facts from one shared snapshot under the existing five-minute outage and one-recovery rule; a broken dashboard cannot hide a later App failure.,
# ]
def _job_verdict(now: float, job: Job, seen: dict, halt: str | None, memory: dict) -> dict:
    """One job's verdict; Tailscale's independent service and HTTPS rows share a reading, never an outage episode."""
    from engine.seats.health import STALE_AFTER
    service, timer, runs = seen.get("service") or {}, seen.get("timer") or {}, seen.get("runs") or {}
    switch = timer if job.every else service       # scheduled jobs: own or parent timer; continuous jobs: service
    carry = {"first_look_at": memory.get("first_look_at") or now, "trouble_since": None, "restarts": None,
             "bookmark": None, "bookmark_since": None, "unit_good": None}
    launch = None    # the workspace tab row's one act, the route to open: judged here, done by check's replace_workspace_tab

    def said(state, reason, *, kind=None, since=None, good=None, **facts):
        return {"state": state, "kind": kind, "silent_since": since, "reason": reason, "carry": carry, "pass": None,
                "last_pass_at": good, "launch": launch, "facts": {k: v for k, v in facts.items() if v is not None}}

    if halt:
        carry.update({k: memory.get(k) for k in carry if k != "first_look_at"})
        return said("halted", "quiet while the tripwire's halt stands")
    if job.answers:
        heard = seen.get("answer") or {"off": "not read at this look"}
        if "off" in heard:
            return said("off", heard["off"])
        if job.answers == "native-surface":
            # The native surface's one reading (§7.2): any item tells, unread alone holds a standing outage, and an
            # unchecked check item asks check() for the row's one act (start_native_checks' transient unit).
            items, unread = heard.get("items"), heard.get("unread")
            if not isinstance(items, list) or not isinstance(unread, list):
                carried = str(heard.get("said") or heard.get("error") or "the reading did not answer")[:200]
                carry["trouble_since"] = memory.get("trouble_since")
                carry["answer"] = carried
                return said("watching", f"the native-surface reading is unreadable at this look: {carried}")
            if not items and unread:       # a source it could not read is unread, never clean: no recovery here
                carried = f"{len(unread)} source(s) unread: {', '.join(str(source) for source in unread)}"[:200]
                carry["trouble_since"] = memory.get("trouble_since")
                carry["answer"] = carried
                return said("watching", f"no unreviewed item; {carried}")
            if not items:
                carry["answer"] = "no unreviewed item"
                return said(OK, "no unreviewed item on the native surface", good=now)
            standing = memory.get("outage") or {}
            standing_outage = standing if standing.get("kind") == "unreviewed" else None
            since = standing_outage["since"] if standing_outage else now    # tells at the first look: no 5-minute wait
            carry["trouble_since"] = since
            open_keys = sorted(item["key"] for item in items if isinstance(item, dict)
                               and isinstance(item.get("key"), str) and item["key"])
            told = memory.get("keys_told") or {}
            told_keys = set(told.get("keys") or ())
            valid_items = [item for item in items if isinstance(item, dict)
                           and isinstance(item.get("key"), str) and item["key"]]
            if standing_outage and standing_outage.get("told"):
                # A retell: the keys the last alarm did not hand over come first (alphabetical within each group), so
                # the item that triggered it is never buried past the 20 the memory keeps.
                valid_items.sort(key=lambda item: (0 if item["key"] not in told_keys else 1, item["key"]))
            else:
                valid_items.sort(key=lambda item: item["key"])
            shown = [{"key": item["key"], "kind": item.get("kind"),
                      "say": str(item.get("say") or item["key"])[:200]} for item in valid_items][:20]
            facts = {"open": open_keys, "items": shown, "total": len(items), "unread": list(unread)}
            told_at = told.get("at") or 0.0
            again = bool(standing_outage and standing_outage.get("told")) and (
                any(key not in told_keys for key in open_keys) or now - told_at >= DAY)
            started = memory.get("check_started") or {}
            checks = []                     # the row's one act, from the full list: an unchecked binary, never started
            for item in items:
                if not isinstance(item, dict) or item.get("kind") != "check" or item.get("state") != "unchecked":
                    continue
                sha12, key = item.get("sha12"), item.get("key")
                if not (isinstance(sha12, str) and sha12 and isinstance(key, str) and key.startswith("check:")):
                    continue
                runtime = key[6:]
                if runtime in ("claude", "antigravity") and (started.get(runtime) or {}).get("sha12") != sha12:
                    checks.append({"runtime": runtime, "sha12": sha12})
            reason = f"{len(items)} unreviewed item(s) on the native surface" + (
                f"; {len(unread)} source(s) unread" if unread else "")
            carry["answer"] = (f"{len(items)} unreviewed: {', '.join(open_keys[:3])}"[:200] if open_keys
                               else f"{len(items)} unreviewed item(s)")[:200]
            verdict = said("failing", reason, kind="unreviewed", since=since, **facts)
            verdict["checks"] = checks      # a sibling of facts, never inside it: it must not reach engine-check.json
            if again:
                verdict["again"] = True
            return verdict
        if job.answers == "tailscale":
            carry["answer"] = heard
            if job.unit != "tailscale":
                heard = (heard.get("urls") or {}).get(job.unit.removeprefix("tailscale-")) or {
                    "ok": False, "said": heard.get("error") or heard.get("said") or "Tailscale HTTPS reading unavailable"}
        watchdog = job.answers in WATCHDOG_ANSWERS
        if watchdog:
            carry["answer"] = heard
            carry["probe_bad_at"] = memory.get("probe_bad_at")
            carry["probe_good_since"] = memory.get("probe_good_since")
        if "written" in heard:     # a Windows task's file: fresh within two of its periods and a minute
            fresh = heard["written"] is not None and now - heard["written"] <= 2 * job.every + MINUTE
            fact = (f"its {heard['said']} was last written {_when(heard['written'], now)}" if heard["written"]
                    else f"it has never written {heard['said']}")
        else:
            fresh, fact = heard.get("ok") is True, heard.get("said") or heard.get("error") or "no reading"
        if job.answers == "opencode":
            sample = heard.get("cpu_sample") or {}
            old = (memory.get("answer") or {}).get("cpu_sample") or {}
            cpu = sample.get("error") or "no CPU sample"
            percent = None
            if "ticks" in sample:
                same = all(sample.get(k) == old.get(k) for k in ("pid", "start_ticks", "boot", "hz"))
                elapsed = sample["at"] - old.get("at", sample["at"])
                ticks = sample["ticks"] - old.get("ticks", sample["ticks"])
                if same and elapsed > 0 and ticks >= 0:
                    percent = 100 * ticks / sample["hz"] / elapsed
                cpu = (f"{percent:.1f}% of one core" if percent is not None else
                       f"{sample['ticks'] / sample['hz']:.3f} CPU s total; interval pending")
            carry["cpu_percent"] = percent
            fact += f"; CPU: {cpu}"
        count_row = job.answers == "claude-host" and job.unit != CLAUDE_HEALTH   # the host's own answer: CLAUDE_HEALTH
        again, counted = False, {}
        if count_row:
            count, live, overdue = heard.get("processes"), heard.get("live"), heard.get("overdue")
            ineligible_overdue = heard.get("ineligible_overdue", 0)
            ineligible = heard.get("ineligible",
                                   ineligible_overdue if type(ineligible_overdue) is int and ineligible_overdue >= 0
                                   else 0)
            previous = memory.get("claude_count") or {}
            carry["claude_count"] = None
            if not all(type(value) is int and value >= 0
                       for value in (count, live, overdue, ineligible, ineligible_overdue)):
                # No count at this look: the host did not answer (CLAUDE_HEALTH tells that) or answered without one. No
                # outage begins or ends here: an episode stands as it was, its quiet minutes waiting for a count seen
                # below the line again.
                carry["trouble_since"] = memory.get("trouble_since")
                if memory.get("outage") or memory.get("trouble_since") or memory.get("probe_bad_at"):
                    carry.update(probe_bad_at=now, probe_good_since=None)
                return said("watching", f"{fact}; the process, live-session, overdue or ineligible count is unreadable "
                                        f"at this look (whether the host answers is {CLAUDE_HEALTH}'s to tell)",
                            answer=fact)
            leaks = max(0, count - live) + overdue + ineligible_overdue
            above = leaks >= CLAUDE_PROCESS_EXCESS
            minute = int(now // MINUTE)
            consecutive = previous.get("minute") == minute - 1 and "leaks" in previous
            rises = (previous.get("rising_looks", 0) + 1 if consecutive and previous.get("above") and
                     leaks > previous["leaks"] else 1) if above else 0
            if previous.get("minute") == minute and "leaks" in previous:
                rises = previous.get("rising_looks", 0) if above and previous.get("above") else int(above)
            carry["claude_count"] = {"minute": minute, "leaks": leaks, "above": above, "rising_looks": rises}
            fresh = not above   # its count alone: an answer that came late but counted is CLAUDE_HEALTH's fault
            refusal_text = (_format_refusals(heard.get("ineligible_refusals"), ineligible_overdue)
                            if ineligible_overdue else "")
            ineligible_part = f"ineligible overdue {ineligible_overdue} ({ineligible} ineligible"
            if refusal_text and refusal_text not in fact:
                ineligible_part += f": {refusal_text}"
            ineligible_part += ")"
            fact += (f"; live excess {count - live}; overdue {overdue}; {ineligible_part}; leaks {leaks} "
                     f"(alarm line {CLAUDE_PROCESS_EXCESS}; busy/idle counts are not an alarm)")
            if rises >= CLAUDE_CLIMB_LOOKS:
                fact += f"; leak count rising across {rises} consecutive minute looks above that line"
            # Retelling and climbing measure leaks, not ordinary launches. A handed-over alarm alone moves the
            # baseline (_settle); old raw-process memory adopts this look's leak basis without a new ring.
            told = (memory.get("outage") or {}).get("told")
            base = memory.get("count_told") if told else None
            if base and base.get("basis") != "leaks":
                base = None
            if told and not base:
                base = carry["count_told"] = {"count": leaks, "basis": "leaks", "at": now, "told": False}
            again = bool(base) and above and leaks >= base["count"] + CLAUDE_PROCESS_EXCESS
            counted = {"leaks": leaks, "processes": count, "baseline": base, "ineligible": ineligible,
                       "ineligible_overdue": ineligible_overdue,
                       "ineligible_refusals": heard.get("ineligible_refusals") or None}
        if job.answers == WORKSPACE_TAB:
            # One replacement per episode: from the first look with no workspace tab until the row is ok again (a
            # workspace tab back for CALM_AFTER). A broker read that failed is no absence and opens nothing.
            from oc_workflowy_tab import replacement_url
            tabs, record = heard.get("workspace"), memory.get("tab_launch")
            carry["tab_launch"] = record
            carry["workspace_url"] = (tabs[0].get("url") if tabs else None) or memory.get("workspace_url")
            if fresh and tabs == []:      # read in time, and no registered page is a workspace tab
                fresh = False
                if record and record.get("launched"):
                    fact += f"; {tab_words(record, now)}; no second one while this lasts"
                else:                     # this episode's one replacement is still owed (check opens it)
                    launch = replacement_url(carry["workspace_url"])
                    if record:
                        fact += f"; {tab_words(record, now)}"
            elif fresh and not isinstance(tabs, list):
                fresh = False
                fact += "; the broker's page list is unreadable"
            elif record and record.get("launched"):
                fact += f"; {tab_words(record, now)}"
        if fresh:
            good = now
            if watchdog and carry["probe_bad_at"] is not None:
                carry["probe_good_since"] = memory.get("probe_good_since") or now
                if now - carry["probe_bad_at"] < CALM_AFTER:
                    return said("watching", fact + "; well again after fifteen quiet minutes", answer=fact)
                good = carry["probe_good_since"]
            if count_row:
                carry["count_told"] = None   # an ok look ends its episode (advance tells the one recovery)
            if job.answers == WORKSPACE_TAB:
                carry["tab_launch"] = None    # the episode is over: a later absence may open one replacement again
            return said(OK, fact, good=good)
        if watchdog:
            carry.update(probe_bad_at=now, probe_good_since=None)
        since = carry["trouble_since"] = memory.get("trouble_since") or now
        words = job_words(job, "down", {"answer": fact}, since, now)
        after = FAILING_AFTER if watchdog else STALE_AFTER
        if now - since < after and not again:
            return said("watching", f"{words}: told if it lasts {_minutes(after)}", answer=fact)
        verdict = said("down", words, kind="down", since=since, answer=fact, **counted)
        if again:
            verdict["again"] = True
        return verdict
    error = switch.get("error") or service.get("error") or runs.get("error")
    checked = (((job.timer or f"{job.unit}.timer", timer), (f"{job.unit}.service", service))
               if job.every else ((f"{job.unit}.service", service),))
    missing = [name for name, reading in checked if reading.get("installed") is False]
    if not error and missing:
        since = carry["trouble_since"] = memory.get("trouble_since") or now
        facts = {"missing": ", ".join(missing)}
        words = job_words(job, "uninstalled", facts, since, now)
        if now - since < STALE_AFTER:
            return said("watching", f"{words}: told if it lasts five minutes", **facts)
        return said("uninstalled", words, kind="uninstalled", since=since, **facts)
    if not error and switch.get("installed") is None:
        return said("off", "not read at this look")
    if not error and switch.get("active") != "active" and switch.get("enabled") not in ENABLED:
        return said("off", f"{'its timer is' if job.every else 'it is'} switched off ({switch.get('enabled')})")
    restarts, before = service.get("restarts"), memory.get("restarts")
    restarted = not job.every and None not in (restarts, before) and restarts > before
    carry["restarts"] = restarts if restarts is not None else before
    if error or switch.get("active") != "active" or restarted:    # unreadable · a timer stopped · a service down
        since = carry["trouble_since"] = memory.get("trouble_since") or now
        kind = "unreadable" if error else "stopped" if job.every else "down"
        facts = {"error": error, "active": switch.get("active"), "sub": switch.get("sub"),
                 "result": switch.get("result"), "restarts": restarts if restarted else None}
        words = job_words(job, kind, facts, since, now)
        if now - since < STALE_AFTER:
            return said("watching", f"{words}: told if it lasts five minutes", **facts)
        return said(kind, words, kind=kind, since=since, **facts)
    if not job.every:
        return said(OK, f"running since {_when(service.get('since'), now)}", good=service.get("since") or now)
    if not runs.get("last_good") and not runs.get("last_failure"):   # its journal holds no run: systemd's own last
        runs = {**runs, **unit_last_run(service)}                    # result is its newest run, the journal first
        good = [t for t in (runs.get("last_good"), memory.get("unit_good")) if t]
        runs["last_good"] = carry["unit_good"] = max(good, default=None)   # remembered: cleared while a run goes
    last_good, last_bad, streak = runs.get("last_good"), runs.get("last_failure"), runs.get("failing_since")
    started = service.get("started") if service.get("active") in ("activating", "active", "deactivating") else None
    since = max([t for t in (last_good, timer.get("since")) if t], default=None) or carry["first_look_at"]
    failing = streak is not None and now - streak >= FAILING_AFTER and (
        (runs.get("failed") or 0) >= 2 or job.every > HOUR)
    late = now - since > _late(job)
    at, stuck = seen.get("positions") or {}, False
    if job.bookmark and "error" in at:              # unread at this look: the count so far stands
        carry.update(bookmark=memory.get("bookmark"), bookmark_since=memory.get("bookmark_since"))
    elif job.bookmark and at.get("cursor") and at.get("end") not in (None, at["cursor"]):   # the journal grew past it
        same = at["cursor"] == memory.get("bookmark")
        carry.update(bookmark=at["cursor"], bookmark_since=(memory.get("bookmark_since") or now) if same else now)
        stuck = max(last_good or 0, last_bad or 0) - carry["bookmark_since"] >= STUCK_AFTER   # runs ended, unmoved
    kind = "failing" if failing else ("hung" if started else "late") if late else "stuck" if stuck else None
    facts = {"last_good": last_good, "last_failure": last_bad, "result": runs.get("result"),
             "failed": runs.get("failed") or None, "more": runs.get("more") or None, "started": started}
    if kind:
        since = streak if kind == "failing" else carry["bookmark_since"] if kind == "stuck" else since
        return said(kind, job_words(job, kind, facts, since, now), kind=kind, since=since, good=last_good, **facts)
    if last_bad is not None and not (last_good and last_good > last_bad and now - last_bad >= CALM_AFTER):
        return said("watching", f"a run failed at {_when(last_bad, now)} ({runs.get('result') or '?'}): " + (
            "told if its runs keep failing" if streak else "its newest passed; well again after fifteen quiet minutes"),
            good=last_good, **facts)
    unread = f"; its bookmark cannot be read ({at['error']})" if job.bookmark and "error" in at else ""
    return said(OK, (f"its last good run {_when(last_good, now)}" if last_good else "no run yet") + unread,
                good=last_good, **facts)


def outage_words(kind: str, facts: dict, since: float, now: float) -> str:
    """One outage in words, for the alarm and `engine status`."""
    if kind == TABLE:
        return (f"{UNIT} passes (pass {facts.get('pass') or '?'} at {_hhmm(facts.get('last_pass_at'))}), but it cannot "
                f"read its delivery table ({facts.get('table')})")
    if kind == WORKFLOWY:
        return (f"{UNIT} passes (pass {facts.get('pass') or '?'} at {_hhmm(facts.get('last_pass_at'))}), but none of "
                f"its passes has reached Workflowy since {_hhmm(since)} ({_minutes(now - since)}); its heartbeat says: "
                f"{facts.get('workflowy')}")
    if kind == STEP:
        steps = facts.get("steps") or {}
        said = "; ".join(steps.values()) if len(steps) == 1 else "; ".join(f"{n}: {e}" for n, e in steps.items())
        return (f"{UNIT} passes (pass {facts.get('pass') or '?'} at {_hhmm(facts.get('last_pass_at'))}), but its "
                f"{' and '.join(steps) or 'a'} step{'s have' if len(steps) > 1 else ' has'} raised at every look since "
                f"{_hhmm(since)} ({_minutes(now - since)}): "
                + (said if len(said) <= STEP_SAID else said[:STEP_SAID - 1] + "…"))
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
    """The alarm: what is wrong and since when, what it means, the commands to look and to put it right. A keeper
    whose remedy restarts a live process (CAPTURE_FIRST: hung, or its store held) is given the one command that saves
    what it is stuck on first ([ap:16HJLP]); the folder is named, never the stacks."""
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
    if kind == STEP:
        return "\n".join([("DRILL, nothing was sent. " if drill else "")
                          + f"ENGINE STEP FAILING: {outage_words(kind, facts, since, now)}.", STEP_MEANS,
                          f"Look: {LAUNCHER} engine status (every pass's errors) · journalctl -u {UNIT} -n 50",
                          f"If code it runs changed on disk after it started (a merge to main), restart it to load that "
                          f"code: sudo systemctl restart {UNIT}. Otherwise put right what the error names, then "
                          "restart it.",
                          "The engine check tells you once more, when a look finds its steps running clean."])
    if kind == "frozen":
        fix = f"Thaw it: sudo systemctl thaw {UNIT}"
    elif kind == "stopped" and facts.get("installed") is False:
        fix = f"Install and start it: {LAUNCHER} engine install, then sudo systemctl start {UNIT}"
    elif kind in CAPTURE_FIRST:
        from engine.capture import default_folder
        fix = (f"Capture it, then restart it, in one command: {LAUNCHER} engine restart. It saves what the keeper is "
               f"stuck on (every thread's stacks, its pending asyncio tasks) under {default_folder()}, says where or "
               f"why the capture failed, then runs sudo systemctl restart {UNIT}; restarted any other way, that is "
               "lost.")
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
    elif outage["kind"] == STEP:
        steps = list((outage.get("facts") or {}).get("steps") or {})
        text = (("DRILL, nothing was sent. " if drill else "")
                + f"ENGINE BACK: {UNIT}'s steps run clean again (pass {outage.get('pass') or '?'} at {_hhmm(back)}); "
                f"its {' and '.join(steps) or 'failing'} step{'s' if len(steps) > 1 else ''} raised at every look for "
                f"{_minutes(back - since)} ({_hhmm(since)} to {_hhmm(back)}). What was held back is done in its next "
                f"passes. {LAUNCHER} engine status shows it.")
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


def _span(seconds: float) -> str:
    """A length of time in words: minutes under two hours, hours under two days, else days."""
    if seconds < 2 * HOUR:
        return _minutes(seconds)
    return f"{int(seconds // HOUR)} hours" if seconds < 2 * DAY else f"{int(seconds // DAY)} days"


def _when(ts, now: float) -> str:
    """A moment in words: its time, and its date when that is not today's (UTC)."""
    if not ts:
        return "never"
    at, today = (datetime.fromtimestamp(float(t), timezone.utc) for t in (ts, now))
    return at.strftime("%H:%M UTC" if at.date() == today.date() else "%Y-%m-%d %H:%M UTC")


# The send path composes one notice as "Engine check writes: … (from Engine check, not Dan)": 50 characters added
# after oc_steer checks MANAGER_CAP on the text itself. The native-surface block keeps that (and a little more)
# headroom, so the message as delivered stays inside the cap too — never refused, never compacted away.
SEND_WRAPPER_RESERVE = 64


def job_words(job: Job, kind: str, facts: dict, since: float, now: float, *, cap: int | None = None) -> str:
    """One background job's fault in words, for the alarm and `engine status`. The native surface's block packs as many
    item lines as fit its budget (``cap``, else MANAGER_CAP less the send's wrapper) so its 🧬 head, its count and its
    review line always survive; a tight budget keeps the head, "- and N more" and the review line alone."""
    if kind == "unreviewed":
        import oc_steer
        budget = cap if cap is not None else getattr(oc_steer, "MANAGER_CAP", 1500) - SEND_WRAPPER_RESERVE
        items = [item for item in (facts.get("items") or []) if isinstance(item, dict)]
        total = facts.get("total") if type(facts.get("total")) is int else len(items)
        head = (f"🧬 RUNTIME COMPATIBILITY: {total} unreviewed item(s) on the native surface "
                f"(since {_when(since, now)})")
        footer = "Review: oc.sh native status · docs/native-surface.md"
        lines = [f"- {str(item.get('say') or item.get('key') or '?')[:200]}" for item in items]
        for keep in range(len(lines), -1, -1):     # as many item lines as fit, then how many more
            more = [f"- and {total - keep} more"] if total > keep else []
            candidate = "\n".join([head, *lines[:keep], *more, footer])
            if len(candidate) <= budget:
                return candidate
        return "\n".join([head, *([f"- and {total} more"] if total else []), footer])
    if kind == "failing":
        good = (f"its last good run was at {_when(facts['last_good'], now)}" if facts.get("last_good") else
                "no good run is on record")
        n = facts.get("failed") or 0
        return (f"every run since {_when(since, now)} has failed ({n}{' or more' if facts.get('more') else ''} "
                f"run{'' if n == 1 else 's'} in {_span(now - since)}; the newest at "
                f"{_when(facts.get('last_failure'), now)}: {facts.get('result') or '?'}); {good}")
    if kind == "hung":
        return (f"a run has been going since {_when(facts.get('started'), now)} "
                f"({_span(now - (facts.get('started') or now))}), and none has ended well since {_when(since, now)}")
    if kind == "late":
        return f"no run has ended well since {_when(since, now)} ({_span(now - since)}), and none is going"
    if kind == "stuck":
        return (f"its runs end, but its bookmark in the write journal has not moved since {_when(since, now)} "
                f"({_span(now - since)}) while the journal grew past it: what was written since is not in Git")
    if kind == "stopped":
        return f"its timer is enabled but not running (it reads {facts.get('active') or '?'}) since {_when(since, now)}"
    if kind == "uninstalled":
        missing = facts.get("missing") or ((job.timer or f"{job.unit}.timer") if job.every else f"{job.unit}.service")
        return (f"unit not installed ({missing}, LoadState=not-found) since {_when(since, now)}: "
                "in JOBS on origin/main but absent from systemd")
    if kind == "unreadable":
        return f"systemd's record of it cannot be read since {_when(since, now)}: {facts.get('error')}"
    if facts.get("answer"):     # a part with no systemd unit
        if job.answers in WATCHDOG_ANSWERS:
            return f"unhealthy since {_when(since, now)}: {facts['answer']}"
        return f"not seen running since {_when(since, now)}: {facts['answer']}"
    if facts.get("restarts"):
        return f"systemd keeps restarting it ({facts['restarts']} automatic restarts so far) since {_when(since, now)}"
    result = f", {facts['result']}" if facts.get("result") not in (None, "success") else ""
    return (f"it is not running since {_when(since, now)}: its unit reads {facts.get('active') or '?'} "
            f"({facts.get('sub') or '?'}{result})")


def job_alarm_text(job: Job, outage: dict, now: float, *, again: bool = False) -> str:
    """One job's alarm: what is wrong since when, and where to look. The Claude count's says when it tells again, and
    told again (``again``: CLAUDE_PROCESS_EXCESS above the leaks it last told) leads with the rise. Tailscale names the
    independent Cloudflare door and the existing journal of retries and repairs. The native surface's is the row's own
    block (§7.2): the 🧬 head, one line per item, and the review line — no BACKGROUND JOB prefix, no Look line — packed
    to the send's cap so the head, the count and the review line always survive (job_words)."""
    if job.answers == "native-surface" or outage.get("kind") == "unreviewed":
        return job_words(job, "unreviewed", outage.get("facts") or {}, outage["since"], now)
    user = " --user" if job.user else ""
    look = ("Look: its row on ✅ A HEALTHY SYSTEM [ap:813C0E]: its read-only check, and the guide that brings it back"
            if job.answers else
            f"Look: its row on ✅ A HEALTHY SYSTEM [ap:813C0E] (install command, or remove from JOBS if retired) · "
            f"systemctl{user} status {job.unit}"
            if outage["kind"] == "uninstalled" else
            f"Look: journalctl{user} -u {job.unit} -n 50 --no-pager · systemctl{user} status {job.unit}"
             + (f" · {LAUNCHER} export status" if job.bookmark else "") + " · its row on ✅ A HEALTHY SYSTEM [ap:813C0E]")
    if job.answers == "tailscale":
        look = ("Look: oc.sh engine status · journalctl -u oc-engine-check --no-pager · Tailscale guide [ap:G4HIZ0]. "
                "Use https://mgr.example-app.test/m without Tailscale; Splashtop is the other way to the desktop. "
                "The check retries and repairs a non-running Tailscale service or missing Serve entry, not the App or A100.")
    facts = outage.get("facts") or {}
    count, base = facts.get("leaks"), facts.get("baseline") or {}
    head = f"BACKGROUND JOB {outage['kind'].upper()}: {job.unit} ({job.what}): "
    if again and count is not None and base:
        head = (f"BACKGROUND JOB {outage['kind'].upper()}, RISEN AGAIN: {job.unit} ({job.what}): {count} Claude "
                f"leaks now, {count - base['count']} above the {base['count']} "
                f"{'it told you' if base.get('told') else 'it counted'} at {_when(base.get('at'), now)}; ")
    tail = ("The engine check tells you once more when it runs well again." if count is None else
            f"The engine check tells you again if the leak count rises {CLAUDE_PROCESS_EXCESS} above {count}, and once "
            "more when it runs well again.")
    return "\n".join([head + f"{job_words(job, outage['kind'], facts, outage['since'], now)}.", look, tail])


def job_recovery_text(job: Job, outage: dict, now: float, *, failure: dict | None = None) -> str:
    """One job's recovery: since when it runs well, after how long, and whether its alarm ever reached anyone. The
    native surface's is one 🧬 cleared sentence (NP8-clean: no name, no value, none of what was open)."""
    since = outage["since"]
    back = max(outage.get("resumed_at") or now, since)
    if job.answers == "native-surface":
        text = (f"🧬 RUNTIME COMPATIBILITY CLEARED: no unreviewed item on the native surface of Claude Code, "
                f"Antigravity and OpenCode (read at {_when(back, now)}), after {_span(back - since)} "
                f"(it was unreviewed).")
        if not outage.get("told"):
            why = f" ({failure.get('detail')})" if failure and failure.get("detail") else ""
            text += f" The engine check could not tell you when it began{why}."
        return text
    seen = ("seen running again" if job.answers else
            ("its last good run" if outage.get("resumed_at") else "timer active since") if job.every else
            "running since")
    text = (f"BACKGROUND JOB BACK: {job.unit} ({job.what}) runs well again ({seen} {_when(back, now)}), after "
            f"{_span(back - since)} ({_when(since, now)} to {_when(back, now)}; it was {outage['kind']}).")
    if not outage.get("told"):
        why = f" ({failure.get('detail')})" if failure and failure.get("detail") else ""
        text += f" The engine check could not tell you when it began{why}."
    return text


def tab_words(record: dict, now: float) -> str:
    """The workspace tab row's replacement attempt in words, for its line, its alarm and engine status."""
    at, outcome = _when(record.get("at"), now), record.get("outcome")
    where = f" in Chrome profile {record['profile']}" if record.get("profile") else ""
    if outcome == "opened":
        return f"one replacement tab launched at {at}{where} at {record.get('url')}"
    if outcome == "failed":
        return f"the one replacement launch at {at}{where} failed ({record.get('detail')})"
    if outcome == "returned":
        return f"a workspace tab came back at {at}, before a replacement was opened"
    return f"no replacement could be opened at {at} ({record.get('detail')}); the next look tries again"


# @beacon[
#   id=oc-engine@replace_workspace_tab,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=The minute check's one act on Dan's desktop: when the workspace tab row's verdict asks (no workspace tab in a broker read made in time, none launched this episode, no halt), one oc_workflowy_tab.replace_tab under the workspace seam: read the broker so a returning tab wins, resolve the one enabled personal NEXUS profile, read again, then one open_tab at the replacement route; no wait for registration (the next look sees it). Its outcome rides the row's memory and words: opened or failed spends the episode's one launch until the row is ok again; a broker or profile failure before any launch is said and tried again at the next look. A dry run opens nothing. Never closes or changes a tab.,
# ]
def replace_workspace_tab(now: float, verdict: dict, *, dry_run: bool = False) -> dict:
    """The workspace tab row's verdict after its one act (judged in _job_verdict, done here) → that verdict with the
    attempt in its memory (carry: tab_launch), its reason and its alarm words. A dry run says what a look would open."""
    url = verdict["launch"]
    if dry_run:
        return {**verdict, "reason": f"{verdict['reason']}; a look that is not a dry run opens one replacement tab at "
                                     f"{url}"}
    import asyncio
    import oc_workflowy_tab as tab

    async def attempt():
        client = tab.TabClient()
        client.deadline = time.monotonic() + REAL_ANSWER_WAIT   # its handshake and both reads (open_tab bounds itself)
        async with client as wf:
            return await tab.replace_tab(wf, present=tab.workspace_endpoints, url=url)

    def named(profile) -> str | None:
        return f"{profile.directory} ({profile.name})" if profile else None

    record = {"at": now, "url": url, "launched": False}
    try:
        done = asyncio.run(attempt())
        opened = done["outcome"] == "opened"
        record.update(outcome="opened" if opened else "returned", launched=opened, profile=named(done.get("profile")))
    except tab.LaunchFailed as error:      # open_tab was reached: its one attempt is spent, whatever became of it
        record.update(outcome="failed", launched=True, detail=str(error)[:240], profile=named(error.profile))
    except Exception as error:  # noqa: BLE001 — the broker or the profile, before any launch: said, tried again
        # Only this code's own words and local file errors are quoted; a transport's remote body never is.
        quoted = isinstance(error, (ValueError, OSError))
        record.update(outcome="not opened", detail=(type(error).__name__ + (
            f": {' '.join(str(error).split())}" if quoted else ""))[:240])
    words = tab_words(record, now)
    facts = verdict.get("facts") or {}
    return {**verdict, "carry": {**verdict["carry"], "tab_launch": record}, "reason": f"{verdict['reason']}; {words}",
            "facts": {**facts, "answer": f"{facts['answer']}; {words}" if facts.get("answer") else words}}


# @beacon[
#   id=oc-engine@start_native_checks,
#   slice_labels=opc-engine,opc-engine-check,opc-runtime-compat,
#   kind=ast,
#   comment=Start each unchecked native-surface runtime static check as its own detached transient user unit oc-native-check-<runtime>-<sha12> (timeout 600 over stable_entry claude_version.sh or agy_version.sh; never agy itself or a model), recording check_started in engine-check memory; a failed start records nothing so the next look retries.,
# ]
def start_native_checks(now: float, row: dict, row_memory: dict, *, dry_run: bool = False) -> dict:
    """The native-surface row's one act (§6.4): for each ``check`` item the reading says is unchecked, start that
    runtime's static check as its own detached transient unit ``oc-native-check-‹runtime›-‹sha12›`` (``timeout 600``
    in front of the wrapper; never ``agy`` itself, never a model or a session). The wrapper is resolved through the
    already-imported ``stable_entry``; a start that raises records nothing, so the next look retries, and never
    crashes the check. → the row, its reason naming what started (a dry run starts nothing)."""
    entries = row.get("checks") or []
    if not entries or dry_run:
        return row
    import oc_usage_wake
    at_iso = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    started, failed = [], []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        runtime, sha12 = entry.get("runtime"), entry.get("sha12")
        if runtime not in ("claude", "antigravity") or not isinstance(sha12, str) or not sha12:
            continue
        script = "scripts/claude_version.sh" if runtime == "claude" else "scripts/agy_version.sh"
        try:
            wrapper = stable_entry(script, origin=__file__)
            oc_usage_wake.spawn_detached(["timeout", "600", "bash", str(wrapper), "check"],
                                         unit_name=f"oc-native-check-{runtime}-{sha12}")
        except Exception as error:  # noqa: BLE001 — a start that failed records nothing: the next look retries it
            failed.append(f"{runtime} ({type(error).__name__})")
            continue
        box = row_memory.get("check_started")
        if not isinstance(box, dict):
            box = row_memory["check_started"] = {}
        box[runtime] = {"sha12": sha12, "at": at_iso}
        started.append(f"{runtime} {sha12}")
    notes = []
    if started:
        notes.append(f"started a static check for {', '.join(started)}")
    if failed:
        notes.append(f"could not start a check for {', '.join(failed)}")
    if not notes:
        return row
    reason = row.get("reason") or ""
    return {**row, "reason": f"{reason}; {'; '.join(notes)}" if reason else "; ".join(notes)}


def _family(kind: str) -> str:
    """The outage a kind belongs to: every silence of the keeper is one (hung, then stopped, is still one), its table
    another, Workflowy a third, a step that keeps raising a fourth (whichever steps raise)."""
    return kind if kind in (TABLE, WORKFLOWY, STEP) else "silent"


# @beacon[
#   id=oc-engine@advance,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Pure alarm and recovery memory transition with no Store or Room I/O. Pending attempts suppress duplicate sends, fresh incidents and recoveries start at sequence 1, escalations increment the sequence and returned retries reuse their already-advanced next sequence. Fault-family changes keep independent incidents; caller reconciliation settles receipts before any verdict.,
# ]
def advance(now: float, verdict: dict, memory: dict) -> tuple[dict, dict | None]:
    """Pure memory transition; committed pending Mail is not delivery and never owes a duplicate attempt."""
    new = {**copy.deepcopy(memory), **verdict["carry"], "last_look_at": now,
           "state": verdict["state"], "reason": verdict["reason"]}
    outage = new.get("outage")
    if outage and verdict["kind"] and _family(outage["kind"]) != _family(verdict["kind"]):
        outage = None
    if verdict["kind"]:
        outage = {**(outage or {"since": verdict["silent_since"], "opened_at": now, "told": None,
                               "send_seq": 1, "pending": None}),
                  "kind": verdict["kind"], "reason": verdict["reason"], "facts": verdict["facts"]}
        outage.setdefault("send_seq", 1)
        outage.setdefault("pending", None)
        new.update(outage=outage, recovery=None)    # a new silence supersedes a recovery not yet told
        if outage["pending"] is not None:
            return new, None
        if outage.pop("retry_owed", False):
            return new, {"what": "alarm", "outage": outage, "again": bool(outage.get("told"))}
        if not outage.get("told"):
            return new, {"what": "alarm", "outage": outage}
        if verdict.get("again"):
            outage["send_seq"] = (outage.get("send_seq") or 1) + 1
            return new, {"what": "alarm", "outage": outage, "again": True}
        return new, None
    if outage and verdict["state"] in ("passing", OK):
        new.update(outage=None, recovery={**outage, "resumed_at": verdict["last_pass_at"], "pass": verdict["pass"],
                                         "send_seq": 1, "pending": None, "retry_owed": False})
    if new.get("recovery"):
        new["recovery"].setdefault("send_seq", 1)
        new["recovery"].setdefault("pending", None)
        if new["recovery"]["pending"] is not None:
            return new, None
    return new, ({"what": "recovery", "outage": new["recovery"]} if new.get("recovery") else None)


def _mail_data(answer: dict) -> dict:
    """Unwrap Room's read envelope without mistaking unknown coverage for a positive answer."""
    from engine.store import StoreError
    if answer.get("error") or (answer.get("coverage") or {}).get("store", "ok") != "ok":
        raise StoreError(str(answer.get("error") or answer.get("coverage")))
    if not answer.get("ok") or not isinstance(answer.get("data"), dict):
        raise StoreError("mail read returned no data")
    return answer["data"]


def _primary_runtime(room) -> tuple[str | None, dict]:
    """Read the primary role, never the covering inbox or a native duty-directory fallback."""
    answer = room.holder("primary", index_only=True)
    data = answer.get("data") or {}
    runtime = data.get("backend")
    readable = (answer.get("ok") and not answer.get("error")
                and (answer.get("coverage") or {}).get("store", "ok") == "ok")
    live = data.get("status") == "live" and data.get("session") and data.get("state") in ("open", "closed")
    return (runtime if readable and live and runtime in ("claude", "opencode", "antigravity") else None), data


def _mail_key(scope: str, due: dict) -> str:
    slot = due["outage"]
    return f"engine-{due['what']}:{scope}:{int(round(slot['opened_at'] * 1000))}:{slot.get('send_seq') or 1}"


# @beacon[
#   id=oc-engine@send,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Commit one keyed engine notice directly to Mail recipient role:primary, immediately kick that holder's system worker even with the keeper stopped, then poll Room read-only for at most ten seconds. Only a delivered row is delivery; missing holders remain committed pending and store or live-gate failures never fall back to native sends.,
# ]
def send(text: str, *, key: str, kind: str = "notice", dry_run: bool = False, patience: float = PATIENCE) -> dict:
    """Commit once, kick outside the keeper and read its receipt; never call the native side channel."""
    from engine.msg import Mail, MailNotLive
    from engine.room import Room
    from engine.store import Store, StoreError, default_path, patience as store_patience
    result = {"outcome": "dry run" if dry_run else "refused", "code": 0 if dry_run else 1, "to": "role:primary",
              "message_id": None, "mail_row_id": None, "mail_key": key, "worker_launch": None, "detail": None}
    if dry_run:
        print(f"Dry run: Mail notice → role:primary · {key}\n{text}")
        return result
    try:
        path = default_path()
        if not path.exists():
            raise StoreError(f"no engine store at {path}")
        with store_patience(patience), Store.open(path) as store:
            mail = Mail(store)
            mail.require_live()
            row = mail.send(key=key, recipient="role:primary", body=text, sender="engine", authority="system",
                            sender_actor="engine", sender_class="system", author_kind="system_notice",
                            kind=kind, when="now", policy_kinds=("notice",))
    except (StoreError, sqlite3.Error, OSError, MailNotLive) as error:
        result["detail"] = f"{type(error).__name__}: {' '.join(str(error).split())[:200]}"
        return result
    result.update(outcome="pending", code=0, message_id=f"M-{row['id']}", mail_row_id=int(row["id"]))
    try:
        with store_patience(patience), Store.reader(path) as reader:
            runtime, holder = _primary_runtime(Room(reader))
        if runtime is None:
            return {**result, "detail": "no_primary_holder_to_kick"}
        result["to"] = holder.get("page") or holder["session"]
        result["worker_launch"] = Mail.launch_worker(runtime)
        deadline = time.monotonic() + min(10.0, max(0.0, MAIL_READBACK_S))
        while True:
            remaining = max(0.0, deadline - time.monotonic())
            with store_patience(min(patience, remaining)), Store.reader(path) as reader:
                current = _mail_data(Room(reader).mail_get(result["mail_row_id"]))
            if current["state"] in ("delivered", "returned"):
                return {**result, "outcome": current["state"], "detail": current.get("why")}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return result
            time.sleep(min(0.1, remaining))
    except (StoreError, sqlite3.Error, OSError) as error:
        # Admission already committed: preserve its pending identity even if the readback cannot be obtained now.
        return {**result, "detail": f"mail_readback_store_error: {error}"[:240]}


# @beacon[
#   id=oc-engine@check,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=The minute check outside the keeper reconciles pending receipts for the keeper and every known job before BOTH judges, then advances pure memory and commits independent keyed Mail notices to role:primary. Pending attempts are re-kicked without duplicate rows; only delivery settles baselines. Existing Tailscale repairs, native checks and memory mirrors remain in their owning paths, with no keeper restart here. Dry runs never write or launch; JSON retains engine-check/1.,
# ]
def check(now: float | None = None, *, dry_run: bool = False, world: dict | None = None,
          patience: float = PATIENCE) -> dict:
    """One look → {schema: "engine-check/1", state, reason, told (alarm · recovery · None), sent, owed, memory,
    jobs ({unit: state}), jobs_told ([(unit, alarm · recovery)]: an alarm told again is an alarm), jobs_sent}.
    ``world`` (tests) passes the unit's reading (``unit``) and the jobs' (``jobs``), what is read from systemd or
    real-answer probes. Prior job memory supplies the CPU baseline and the same stored job verdict machinery carries
    count trends, the count told and sustained trouble; no second alarm path. Tailscale recovery runs here, outside the
    read-only answer thread."""
    world = world or {}
    now = time.time() if now is None else now
    with _alone() as alone:
        if not alone:
            return {"schema": "engine-check/1",
                    "state": "busy", "reason": "another engine check is looking now: nothing done", "told": None,
                    "sent": None, "owed": False, "memory": recall(), "jobs": None, "jobs_told": [], "jobs_sent": None}
        memory = copy.deepcopy(recall())
        known = memory.get("jobs") or {}
        _reconcile_pending(memory, now, patience=patience, dry_run=dry_run)
        for prior in known.values():
            _reconcile_pending(prior, now, patience=patience, dry_run=dry_run)
        unit = world["unit"] if "unit" in world else unit_state()
        halt = _halt()
        verdict = judge(now, unit, keeper_reading(patience=patience), halt, memory)
        new, owed = advance(now, verdict, memory)
        sent = None
        if owed is not None:
            text = (alarm_text(owed["outage"], now) if owed["what"] == "alarm" else
                    recovery_text(owed["outage"], now, failure=memory.get("last_failure")))
            sent = send(text, key=_mail_key("keeper", owed), dry_run=dry_run, patience=patience)
            _settle(new, owed, sent, now)
        # The background jobs, once the keeper's word is out: nothing they read (journalctl, the exporter's Git on E:)
        # can delay or stop it.
        readings = world["jobs"] if "jobs" in world else job_readings(known)
        tailscale = (readings.get("tailscale") or {}).get("answer") or {}
        if not halt and "urls" in tailscale:
            healed = repair_tailscale(tailscale, dry_run=dry_run)
            readings = {**readings, **{job.unit: {"answer": healed} for job in JOBS if job.answers == "tailscale"}}
        jobs = judge_jobs(now, readings, halt, known)
        for unit, row in list(jobs.items()):
            if row.get("launch"):        # the workspace tab row: none registered, this episode's one replacement owed
                jobs[unit] = replace_workspace_tab(now, row, dry_run=dry_run)
            if row.get("checks") and not halt and not dry_run:   # the native row's one act: the unchecked checks
                jobs[unit] = start_native_checks(now, row, known.setdefault(unit, {}), dry_run=False)
        new["jobs"], told, jobs_sent = _tell_jobs(now, jobs, known, dry_run=dry_run, patience=patience)
        if not dry_run:
            # The locked V2b↔V3 row-memory mirror: oc_native.py reads this directly, without importing oc_engine.
            new["native-surface"] = {
                "check_started": dict((new["jobs"].get("native-surface") or {}).get("check_started") or {})}
            remember(new)
    refused = [s for s in [sent, *(jobs_sent or [])] if s and s["outcome"] == "refused"]
    return {"schema": "engine-check/1",
            "state": verdict["state"], "reason": verdict["reason"], "told": owed and owed["what"], "sent": sent,
            "owed": bool(refused), "memory": new, "jobs": {u: v["state"] for u, v in jobs.items()},
            "jobs_told": told, "jobs_sent": jobs_sent}


# @beacon[
#   id=oc-engine@_reconcile_pending,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Before either judge, read the pending alarm or recovery receipt through Room, settle delivered facts and baselines or advance returned retries, and re-kick pending workers at sixty seconds without new Mail rows. Store failures retain the pending record untouched and record an explicit failure.,
# ]
def _reconcile_pending(memory: dict, now: float, *, patience: float, dry_run: bool) -> None:
    """Reconcile the committed identity before verdicts can request an escalation from stale told facts."""
    from engine.msg import Mail
    from engine.room import Room
    from engine.store import Store, StoreError, patience as store_patience
    slot = memory.get("outage") or memory.get("recovery")
    pending = (slot or {}).get("pending")
    if pending is None:
        return
    try:
        with store_patience(patience), Store.reader() as store:
            room = Room(store)
            row = _mail_data(room.mail_get(pending["mail_row_id"]))
            if row["state"] in ("delivered", "returned"):
                due = {"what": pending["what"], "again": pending["again"],
                       "outage": {**slot, "facts": pending["facts"]}}
                sent = {"outcome": row["state"], "code": 0, "message_id": pending["message_id"],
                        "mail_row_id": pending["mail_row_id"], "mail_key": pending["key"],
                        "to": row.get("delivered_to") or "role:primary", "detail": row.get("why")}
                _settle(memory, due, sent, now)
            elif row["state"] in ("pending", "delivering", "held") and not dry_run \
                    and now - pending["last_kick_at"] >= 60.0:
                runtime, _ = _primary_runtime(room)
                if runtime is not None:
                    launch = Mail.launch_worker(runtime)
                    slot["pending"] = {**pending, "last_kick_at": now, "worker_launch": launch}
    except (StoreError, sqlite3.Error, OSError) as error:
        memory["last_failure"] = {"at": now, "what": pending["what"], "mail_row_id": pending["mail_row_id"],
                                  "detail": f"pending_check_store_error: {error}"[:240]}


# @beacon[
#   id=oc-engine@_settle,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Settle one alarm or recovery only from delivered Mail; pending commits retain their exact row key sequence and facts without advancing told baselines. Returned attempts clear pending and owe the next sequence; refusals preserve the obligation.,
# ]
def _settle(memory: dict, owed: dict, sent: dict, now: float) -> None:
    """Delivery alone updates told baselines; pending is symmetric for alarms and recoveries."""
    record = {"at": now, "kind": owed["outage"]["kind"], "since": owed["outage"]["since"], **sent}
    slot = memory["outage" if owed["what"] == "alarm" else "recovery"]
    if sent["outcome"] == "pending":
        slot["pending"] = {
            "what": owed["what"], "again": bool(owed.get("again")), "message_id": sent["message_id"],
            "mail_row_id": sent["mail_row_id"], "key": sent["mail_key"], "seq": slot["send_seq"],
            "committed_at": now, "last_kick_at": now, "facts": copy.deepcopy(owed["outage"].get("facts"))}
    elif sent["outcome"] == "delivered":
        slot["pending"] = None
        slot.pop("retry_owed", None)
        if owed["what"] == "alarm":
            memory["outage"] = {**memory["outage"], "told": record}
            memory["last_alarm"] = record
            count = (owed["outage"].get("facts") or {}).get("leaks")
            if count is not None:
                memory["count_told"] = {"count": count, "basis": "leaks", "at": now, "told": True}
            if owed["outage"].get("kind") == "unreviewed":
                # Every key the alarm handed over, and when: a new key tells at once, and the 24-hour clock restarts.
                memory["keys_told"] = {"keys": sorted((owed["outage"].get("facts") or {}).get("open") or []),
                                       "at": now}
        else:
            memory["recovery"] = None
            memory["last_recovery"] = {**record, "resumed_at": owed["outage"].get("resumed_at")}
    elif sent["outcome"] in ("refused", "returned"):
        memory["last_failure"] = {**record, "what": owed["what"]}
        if sent["outcome"] == "returned":
            slot["send_seq"] = ((slot.get("pending") or {}).get("seq") or slot.get("send_seq") or 1) + 1
            slot["pending"] = None
            slot["retry_owed"] = True


# @beacon[
#   id=oc-engine@_tell_jobs,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Advance jobs in deterministic JOBS order and send one capped keyed Mail notice per owed job, settling each pending alarm or recovery independently and returning every send result for refusal checks.,
# ]
def _tell_jobs(now: float, verdicts: dict, memory: dict, *, dry_run: bool, patience: float):
    """Independent per-job sends in JOBS order → (memory, [(unit, what)], list of sends or None)."""
    new, told, sent = {}, [], []
    for job in JOBS:
        unit = job.unit
        if unit not in verdicts:
            continue
        new[unit], due = advance(now, verdicts[unit], memory.get(unit) or {})
        if due is None:
            continue
        text = (job_alarm_text(job, due["outage"], now, again=due.get("again", False)) if due["what"] == "alarm"
                else job_recovery_text(job, due["outage"], now,
                                       failure=(memory.get(unit) or {}).get("last_failure")))
        delivery = send(_within_cap(text, [(unit, due)], now), key=_mail_key(unit, due),
                        dry_run=dry_run, patience=patience)
        _settle(new[unit], due, delivery, now)
        told.append((unit, due["what"]))
        sent.append({"unit": unit, **delivery})
    return new, told, sent or None


def _risen(due: dict) -> str:
    """The brief form's words for an alarm told again: Claude leaks now, and the leak count they rose from."""
    facts = due["outage"].get("facts") or {}
    count, base = facts.get("leaks"), facts.get("baseline") or {}
    if not due.get("again") or count is None or not base:
        return ""
    return f", risen again to {count} Claude leaks ({count - base['count']} above {base['count']})"


def _within_cap(text: str, owed: list, now: float) -> str:
    """Cap a job's notice using the existing compact formatter (``_tell_jobs`` passes one owed job).

    A Tailscale notice retains the independent Cloudflare address even in its compact form.
    """
    import oc_steer
    cap = getattr(oc_steer, "MANAGER_CAP", 1500)
    if len(text) <= cap:
        return text
    head = f"BACKGROUND JOBS: {len(owed)} to tell at once, in brief ({LAUNCHER} engine status gives each in full):"
    tail = ("Look: journalctl -u ‹unit› -n 50 --no-pager (--user for a user unit) · each one's row on ✅ A HEALTHY "
            "SYSTEM [ap:813C0E]\nThe engine check tells you once more when each runs well again.")
    if any(unit == "tailscale" or unit.startswith("tailscale-") for unit, _ in owed):
        tail += "\nWithout Tailscale: https://mgr.example-app.test/m (the Cloudflare backup door)."
    if any(unit == "native-surface" for unit, _ in owed):
        tail += "\nReview: oc.sh native status · docs/native-surface.md"

    def line(unit: str, due: dict) -> str:
        if due["what"] != "alarm":
            return (f"- {unit}: runs well again (it was {due['outage']['kind']} from "
                    f"{_when(due['outage']['since'], now)})")
        since_words = f"since {_when(due['outage']['since'], now)}"
        total = (due["outage"].get("facts") or {}).get("total")
        if unit == "native-surface" and type(total) is int:     # the count survives the brief form; its items do not
            return f"- {unit}: {due['outage']['kind'].upper()} ({total} item(s)) {since_words}"
        return f"- {unit}: {due['outage']['kind'].upper()} {since_words}" + _risen(due)

    lines = [line(unit, due) for unit, due in owed]
    for keep in range(len(lines), 0, -1):    # as many as fit, then how many more
        shown = lines[:keep] + ([f"- … and {len(lines) - keep} more"] if keep < len(lines) else [])
        if len("\n".join([head, *shown, tail])) <= cap:
            break
    return "\n".join([head, *shown, tail])[:cap]


def drill(kind: str, now: float | None = None, *, patience: float = PATIENCE) -> dict:
    """--drill KIND: print that outage's synthetic message and role:primary Mail key; no admission or worker kick."""
    from engine.seats.health import STALE_AFTER
    now = time.time() if now is None else now
    since = now - {WORKFLOWY: WORKFLOWY_AFTER, STEP: MINUTE}.get(kind, STALE_AFTER) - 60
    facts = {"installed": True, "active": "failed" if kind == "stopped" else "active",
             "sub": {"stopped": "failed", "restarting": "auto-restart"}.get(kind, "running"),
             "result": "exit-code" if kind == "stopped" else "success", "restarts": 12 if kind == "restarting" else 0,
             "frozen": kind == "frozen", "error": "OperationalError: database is locked (a drill)" if kind == "unreadable"
             else None, "last_pass_at": now if kind in (TABLE, WORKFLOWY, STEP) else since, "pass": 1000,
             "table": "TableError: config/delivery.toml row 5 senders: unknown 'Engine check' (a drill)"
             if kind == TABLE else None,
             "workflowy": "unreachable at pass 999, the last to end: no answer to node read within 25 s; this pass "
             "tries again (a drill)" if kind == WORKFLOWY else None,
             "steps": {"seats": "inbox:batch: ImportError: cannot import name 'prose_flag' from 'oc_common' (a drill)"}
             if kind == STEP else {}}
    outage = {"kind": "hung" if kind == "recovered" else kind, "since": since, "facts": facts,
              "told": {"at": since + STALE_AFTER} if kind == "recovered" else None}
    text = (recovery_text({**outage, "resumed_at": now, "pass": 1001}, now, drill=True) if kind == "recovered"
            else alarm_text(outage, now, drill=True))
    return {"drill": kind, "text": text,
            "sent": send(text, key=f"engine-alarm:keeper:{int(round(now * 1000))}:1",
                         dry_run=True, patience=patience)}


# ---------------------------------------------------------------------------------------------- capture, then restart

def capture_keeper(why: str, *, patience: float = PATIENCE) -> dict:
    """One capture of the running keeper (engine.capture.take): its candidates are the heartbeat's pid (the process
    that wrote the last beat: a hung keeper's own) and systemd's MainPID (when the store cannot be read), each verified
    from /proc, never trusted alone; both readings are kept in the capture's record. → the capture's receipt."""
    from engine import capture
    reading, unit = keeper_reading(patience=patience), unit_state()
    facts = {"heartbeat": {k: reading.get(k) for k in ("pass", "at", "pid", "error") if reading.get(k) is not None},
             "unit": {k: unit.get(k) for k in ("active", "sub", "main_pid", "since", "error")
                      if unit.get(k) is not None}}
    return capture.take([("heartbeat", reading.get("pid")), ("unit", unit.get("main_pid"))], why=why, facts=facts)


CONFIRM_SOURCE_S = 15.0   # seconds `engine restart` waits for the new keeper's own evidence of its source


def _restarted_source(before_pid: int | None, target: str | None, *, confirm: float = CONFIRM_SOURCE_S,
                      sleep=time.sleep) -> dict:
    """The source the restarted keeper names, observed briefly and honestly: the new MainPID's /proc cmdline (through
    commit_from_cmdline) and the heartbeat a fresh keeper writes. With no published target there is nothing to confirm:
    one look, no waiting. → the shared source record plus {target, main_pid, confirmed, replaced, waited_s}."""
    began = time.monotonic()
    seen: dict = {**_evidence(None, None), "target": target, "main_pid": None, "confirmed": None,
                  "replaced": False, "waited_s": 0.0}

    def found() -> bool:
        return bool(target) and (seen["live"] == target or (seen["heartbeat"] or {}).get("commit") == target)

    while True:
        unit = unit_state()
        seen.update(_evidence(heartbeat_source() if target is not None else None,
                              commit_from_cmdline(_cmdline(unit.get("main_pid")))))
        seen["main_pid"] = unit.get("main_pid")
        if found() or target is None or time.monotonic() - began >= confirm:
            break
        sleep(min(1.0, max(0.0, confirm - (time.monotonic() - began))))
    if target is not None:
        seen["confirmed"] = found()
    seen["replaced"] = before_pid is not None and seen["main_pid"] != before_pid
    seen["waited_s"] = round(time.monotonic() - began, 1)
    return seen


# @beacon[
#   id=oc-engine@restart,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=oc.sh engine restart, the hung keeper's remedy: capture_keeper first (engine.capture.take: stacks and pending asyncio tasks saved under captures/), then sudo -n systemctl restart oc-engine; the restart's outcome is added to capture.json and, from a published snapshot, the new MainPID's /proc cmdline or refreshed heartbeat must name the bound commit. A failed capture is said first and never holds the restart; run= is the restart's runner, faked in tests.,
# ]
def restart(*, run=None, patience: float = PATIENCE, confirm: float = CONFIRM_SOURCE_S, sleep=time.sleep) -> dict:
    """`engine restart` → {capture: its receipt, restart: {ok, command, detail, source}}. The capture always comes
    first and is always attempted. A capture that fails (no live keeper, one that never armed, no dump) is said and
    recorded, and the restart still runs: a hung keeper wakes no standing role while it waits, and a second try would
    find the same process in the same state. ``run`` is subprocess.run's stand-in (tests: nothing reaches systemd);
    from a published snapshot the new keeper's own source is awaited briefly and reported as observed, never assumed."""
    from engine import capture
    captured = capture_keeper("restart", patience=patience)
    before = ((captured.get("facts") or {}).get("unit") or {}).get("main_pid")
    command = ["sudo", "-n", "systemctl", "restart", f"{UNIT}.service"]
    try:
        done = (run or subprocess.run)(command, capture_output=True, text=True, timeout=RESTART_WAIT)
        restarted = {"ok": done.returncode == 0, "command": " ".join(command),
                     "detail": " ".join(((done.stderr or "") + " " + (done.stdout or "")).split())[:300] or None}
    except (OSError, subprocess.SubprocessError) as error:
        restarted = {"ok": False, "command": " ".join(command), "detail": f"{type(error).__name__}: {error}"[:300]}
    restarted["at"] = time.time()
    target = (identity_from_file(__file__) or {}).get("commit")
    restarted["source"] = _restarted_source(before, target, confirm=confirm, sleep=sleep)
    capture.record(captured, restart=restarted)   # the capture's own record says what followed it
    return {"capture": captured, "restart": restarted}


def restart_words(result: dict) -> str:
    """`engine capture`'s and `engine restart`'s receipt: the capture's line first (its folder, or precisely why it
    failed), then the restart's and the source it was observed to run; never a stack."""
    from engine import capture
    lines = [capture.summary(result["capture"])]
    done = result.get("restart")
    if done is not None:
        lines.append(f"Restarted {UNIT} ({done['command']})." if done["ok"] else
                     f"⚠️ {UNIT} NOT restarted: {done['command']}: {done.get('detail') or 'failed'}")
        source = done.get("source")
        if source:
            lines.append(source_text(source))
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------- the daily pass

DAILY_KIND = "engine-daily"   # the seat's kind: memory.seats.start_seat reads its doctrine, agents/memory/‹kind›.md
DAILY_SEAT = {"model": "anthropic/claude-opus-5-5", "effort": "xhigh", "context_target": 0.6}   # frontier, as the Desk's
REPO = HERE.parent


def daily_dir() -> Path:
    """Where the daily passes keep their runs (DP-‹UTC stamp›/: run.json, brief.md, the seat's report.md): beside the
    engine's store, never in it."""
    from engine.store import default_path
    return default_path().parent / "daily"


def last_daily() -> dict | None:
    """The newest daily pass on record: its run.json, with its folder and its report (report.md, once written)."""
    for path in sorted(daily_dir().glob("DP-*/run.json"), reverse=True):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        report = path.parent / "report.md"
        written = report.stat().st_mtime if report.exists() else None
        return {**record, "folder": str(path.parent), "report": str(report) if written else None,
                "reported_at": written}
    return None


def _booted() -> float | None:
    try:
        return time.time() - float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return None


def _check_word(memory: dict) -> str:
    """The minute check's word at its last look: the keeper's state, the jobs counted, each job not ok on its own line."""
    if not memory.get("last_look_at"):
        return "it has not looked yet."
    jobs = memory.get("jobs") or {}
    counts = Counter((jobs.get(job.unit) or {}).get("state") or "unseen" for job in JOBS)
    faults = [f"   - {job.unit}: {(jobs.get(job.unit) or {}).get('state')} · {(jobs.get(job.unit) or {}).get('reason')}"
              for job in JOBS if (jobs.get(job.unit) or {}).get("state") not in (OK, None)]
    return "\n".join([f"at its last look ({_at(memory['last_look_at'])}): the keeper {memory.get('state')} "
                      f"({memory.get('reason')}); jobs " + " · ".join(f"{n} {state}" for state, n in
                                                                       counts.most_common()) + ".", *faults])


# @beacon[
#   id=oc-engine@daily_brief,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Build the daily pass's first message with canonical stable_entry paths, the minute check's latest summary (so known alarms are not repeated), non-systemd status commands, landed-vs-live unit/pinned-copy/daemon drift checks, and dated policy-expiry inspections.,
# ]
def daily_brief(run: str, folder: Path, now: float, memory: dict, previous: dict | None,
                booted: float | None) -> str:
    """The daily pass's first message: its run, where to look, what to check, and the minute check's word at its last
    look (what the pass never tells again). What it may change (documentation only, never a script), how it tells the
    inbox and its report are its doctrine, agents/memory/engine-daily.md, the system prompt start_seat gives it."""
    repo = stable_entry("", origin=__file__)
    scripts = repo / "scripts"
    oc = f"bash {stable_entry('scripts/oc.sh', origin=__file__)}"
    before = ("This is the first daily pass." if previous is None else
              f"The previous pass: {previous.get('run')}, started {_at(previous.get('started_at'))}; "
              + (f"its report: {previous['report']}." if previous.get("report") else
                 f"it wrote no report (it was {previous.get('state')})."))
    return "\n".join([
        f"Daily pass {run} · run folder {folder}",
        f"Now {_at(now)}" + (f"; this machine booted {_at(booted)}" if booted else "") + f". {before}",
        f"Run every oc_* command as {oc} ‹name›; never python on a script.",
        "",
        "Dan ([ap:ZHTJD0], 2026-12-03): \"just be smart, be smart, be smart. Just look to make sure: the system is up, "
        "that it's documented; the documentation is consistent with the scripts; the scripts are consistent with the "
        "files on disk; the files on disk are consistent with the databases\" … \"if there are sentinel files listed, "
        "they actually exist on disk.\"",
        "",
        "## Where to look",
        "1. What should be running, each row with its read-only check and its guide: ✅ A HEALTHY SYSTEM [ap:813C0E]. "
        "Read it whole; its one-minute check commands only read.",
        f"2. What the minute check already watches and tells: {oc} engine status (its Jobs line; the list is JOBS in "
        f"{scripts / 'oc_engine.py'}). Its word " + _check_word(memory),
        "   It tells the primary itself when a job keeps failing, hangs, runs late, is not installed or stays down, or the exporter's "
        "bookmark stands still: never tell those again. Look for what it cannot see.",
        "3. The six with no systemd unit: the minute check sees only whether each answers; their health is in their own "
        "status commands. OpenCode: ~/.opencode/bin/opencode service status. The payload proxy: bash "
        f"{repo / 'proxy' / 'oc_payload_proxy.sh'} status. The Manager App: bash "
        f"{repo / 'transcription-pane' / 'start.sh'} status. The Claude host: printf '{{}}' | bash "
        f"{scripts / 'claude_host.sh'} call health. The Windows tasks: schtasks.exe /query /tn ‹task› /v /fo list for "
        "oc-tripwire-e, wsl-backup-watchdog and agent-ecosystem-start-after-reboot (the sign-in task: Ready means "
        f"switched on, and the minute check cannot see it), and {oc} tripwire status (its E: line). The NEXUS daemon: "
        "the Workflowy tools' system.ping and system.broker.status (a connected tab). Look for what answering cannot "
        "show: one that answers but is hung or failing, a task switched off or whose last run failed.",
        "4. Where each part is documented: the Engine Room lookup table [ap:K8FSEV]; 🐍 THE SCRIPTS [ap:4DNWVF]; the "
        "engine [ap:UTKAIP]; the safety net [ap:SDSOWU] (the backups, the delete guard, the sentinel tripwire); the "
        "Manager Library, History and archiving [ap:83WM6D] [ap:BZ38US] [ap:8AWIWO]; nexus-data [ap:50UXBU]; the "
        f"usage database [ap:22O6Z6]; the setup checklist [ap:MESGYS]; the repository's own {repo / 'docs'}.",
        f"5. The scripts and their units: {scripts} (the unit templates in {scripts / 'systemd'}); installed in "
        "/etc/systemd/system and ~/.config/systemd/user; systemctl list-timers --all, systemctl --user list-timers "
        "--all, journalctl -u ‹unit› (--user for a user unit).",
        f"6. What they write: {daily_dir().parent.parent} (the engine's store, the usage database, the memory's files), "
        f"the Manager Library ([ap:83WM6D] names its folders) and nexus-data ({oc} export status).",
        f"7. The sentinels: {oc} tripwire status, and the list it reads.",
        f"8. Git: {repo} and nexus-data: status, unpushed commits, old worktrees, packing (git count-objects -vH), the "
        "newest commits.",
        f"9. The archives: {oc} archive_schedule --status; the archive files in the Library's workflowy folder; read a "
        "sample of what the last run archived by its handle (it answers read-only from the archive), and see it gone "
        "from live Workflowy.",
        "10. Sizes: what grows, and how fast (the Library, the state folder, nexus-data, journalctl --disk-usage), "
        "against the previous pass's report.",
        f"11. Landed vs. live activation drift (what the minute check cannot see; docs/architecture/opc-runtime-code.md): "
        f"(a) installed unit templates under /etc/systemd/system and ~/.config/systemd/user against {scripts / 'systemd'} "
        f"(ignoring expected @USER@/@HOME@/@OC_SH@/@REPO@ substitutions; e.g. {oc} history install-capture --dry-run, "
        f"{oc} engine install --print); "
        f"(b) root-installed pinned copies: {oc} tripwire status (live /usr/local/lib/oc-tripwire/commits/‹C›/ commit "
        f"and Windows .ps1 SHA-256) and {oc} memory_cap --status (watcher cmdline commit and shell alias symlink commit) "
        "against commits touching scripts/oc_tripwire.py or scripts/oc_memory_cap.py on origin/main; "
        "(c) startup-pinned resident daemons: compare attested startup commits against origin/main — Manager App "
        "GET /api/pane-quiet (companion_source and nexus_source, including transcription-pane/static/ changes, which "
        "require an App restart before browser reload), OpenCode POST /api/rpc/opencode-companion.source/status "
        "(plus config/opencode.json and agents/), Claude host claude_host.sh call health, payload proxy "
        f"GET /_proxy/status, keeper {oc} engine status, oc-phone-links.service cmdline, and Windows NEXUS daemon "
        "system.ping package_commit — an older monorepo commit alone is never lag: verify "
        "git log --oneline ‹C›..origin/main -- ‹component paths› is non-empty, never treat a landed commit as live "
        "until git merge-base --is-ancestor ‹commit› ‹running_commit› holds, and cross-check "
        f"{oc} starred (Owed) so planned batched restarts are not reported as unowned surprises; "
        "(d) dated policy exceptions and pending post-activation steps: check SEAT LADDERS [ap:UM3CSW], CAST "
        "[ap:DDXU5A], Manager Field Notes [ap:X1EG8A]/[ap:YQFR9H] and starred Owed lines for any dated exception "
        "whose UTC expiry has passed or any post-activation cleanup whose precondition is now met.",
        "",
        "## What to check",
        "- The system is up, and documented.",
        "- The documentation says what the scripts do; the scripts agree with the files on disk; the files agree with "
        "the databases (a field one part writes and another never reads; a format changed under its reader).",
        "- Every sentinel listed exists on disk.",
        "- Landed vs. live: no drifted installed unit template, no stale pinned-copy installer (oc-tripwire, "
        "oc-memory-cap), no unowned resident daemon commit lag (verified by path diff against origin/main), and no "
        "expired dated policy exception.",
        "- The runs: each script actually ran; nothing hung, stuck or growing out of hand; nothing odd in Git or the "
        "archives.",
        "Easy facts stay in the minute check: this pass is for what a script gets wrong. Do not build a theory of every "
        "failure.",
        "",
        "You may fix documentation, never a script: a script that is wrong goes to the inbox. Your system prompt says "
        f"how, and how you finish: {folder / 'report.md'}, then end your turn.",
    ])


def _seat_busy(session: str) -> bool:
    import oc_claude
    return bool(oc_claude.status(session)["busy"])


# @beacon[
#   id=oc-engine@daily,
#   slice_labels=opc-engine,opc-addressing,opc-engine-check,
#   kind=ast,
#   comment=oc.sh engine daily, once a day by oc-engine-daily.timer (11:30 UTC): writes a run folder beside the engine's store (daily/DP-<UTC stamp>: run.json, brief.md) and starts one fresh frontier Claude seat (Opus xhigh) via memory.seats.start_seat (kind engine-daily; doctrine agents/memory/engine-daily.md) using daily_brief with canonical stable_entry paths to inspect documentation, scripts, files, databases, sentinels, non-systemd services, landed-vs-live drift, expired policy exceptions, archives, and sizes. Skips while the previous seat is busy, locked, or halted; --dry-run prints the brief without writing or starting.,
# ]
def daily(now: float | None = None, *, dry_run: bool = False, start_seat=None, busy=None) -> dict:
    """One daily pass → {state (started · dry run · skipped · halted · busy · failed), code, reason, run, folder,
    session, brief (a dry run's)}. ``start_seat`` and ``busy`` (tests) stand in for memory.seats.start_seat and the
    previous seat's busy reading (oc_claude.status)."""
    now = time.time() if now is None else now
    root, previous = daily_dir(), last_daily()
    if dry_run:
        folder = root / datetime.fromtimestamp(now, timezone.utc).strftime("DP-%Y%m%d-%H%M%S")
        halt = _halt()
        return {"state": "dry run", "code": 0, "run": None, "folder": str(folder), "session": None,
                "brief": daily_brief("DP-… (dry run)", folder, now, recall(), previous, _booted()),
                "reason": "nothing started, nothing written" + (f"; a real run starts nothing now: {halt}"
                                                               if halt else "")}
    if halt := _halt():
        return {"state": "halted", "code": 0, "reason": f"{halt}: no daily pass while it stands"}
    with _alone(root / ".lock") as alone:
        if not alone:
            return {"state": "busy", "code": 0, "reason": "another daily pass is being started now: nothing started"}
        if previous and previous.get("state") == "running" and previous.get("session"):
            try:
                working = (busy or _seat_busy)(previous["session"])
            except Exception:  # noqa: BLE001 — unreadable (the host down, the seat gone): the start below says which
                working = False
            if working:
                return {"state": "skipped", "code": 0, "run": previous["run"], "session": previous["session"],
                        "reason": f"the previous pass {previous['run']} ({previous['session']}) is still working: "
                                  "nothing started"}
        stamp = now
        while (root / datetime.fromtimestamp(stamp, timezone.utc).strftime("DP-%Y%m%d-%H%M%S")).exists():
            stamp += 1
        run = datetime.fromtimestamp(stamp, timezone.utc).strftime("DP-%Y%m%d-%H%M%S")
        folder = root / run
        folder.mkdir(parents=True, mode=0o700)
        record = {"format": "engine-daily/1", "run": run, "state": "starting", "session": None, "started_at": now,
                  "model": DAILY_SEAT["model"], "effort": DAILY_SEAT["effort"]}
        remember(record, folder / "run.json")
        memory, booted = recall(), _booted()

        def message(eid: str) -> str:
            record["session"] = eid
            remember(record, folder / "run.json")
            text = daily_brief(run, folder, now, memory, previous, booted)
            (folder / "brief.md").write_text(text + "\n", encoding="utf-8")   # what the pass was told, on record
            return text

        start = start_seat
        if start is None:
            from memory import seats
            start = seats.start_seat
        try:
            receipt = start(DAILY_KIND, folder, message, **DAILY_SEAT, extra_labels={"run": run})
        except Exception as error:  # noqa: BLE001 — said in its record and its exit code, never retried
            from oc_backend import SeatError
            record.update(state="failed", why=f"{type(error).__name__}: {' '.join(str(error).split())[:300]}")
            remember(record, folder / "run.json")
            return {"state": "failed", "code": 3 if isinstance(error, SeatError) else 1, "run": run,
                    "folder": str(folder), "session": record["session"], "reason": record["why"]}
        record.update(state="running", session=receipt["execution_id"])
        remember(record, folder / "run.json")
    return {"state": "started", "code": 0, "run": run, "folder": str(folder), "session": record["session"],
            "reason": f"a fresh {DAILY_SEAT['model']} · {DAILY_SEAT['effort']} seat"}


def _daily_word(last: dict) -> str:
    said = f"last pass {last.get('run')} at {_at(last.get('started_at'))} ({last.get('session') or 'no seat'}): "
    if last.get("report"):
        return said + f"report written {_at(last['reported_at'])} · {last['report']}"
    if last.get("state") == "failed":
        return said + f"⚠️ it could not start ({last.get('why')})"
    return said + f"{last.get('state')}, no report yet"


# ---------------------------------------------------------------------------------------------- status

# @beacon[
#   id=oc-engine@status,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=oc.sh engine status: report the keeper's heartbeat, MainPID /proc source cross-check, oc-engine-check timer and latest engine-check.json summary, and oc-engine-daily timer and newest daily run (JSON or concise text; exit 2 when the keeper heartbeat is stale or unreadable). The JSON envelope carries schema engine-status/1 and source_mode (the heartbeat identity's mode, or unknown) beside those keys.,
# ]
def status(as_json: bool) -> int:
    """`engine status`: the keeper's heartbeat and unit (and the source it says it runs, cross-checked against the live
    MainPID's cmdline), the check's timer and memory, and the daily pass's timer and newest run. The JSON also names
    its envelope (schema engine-status/1) and the source's mode as source_mode."""
    from engine.keeper import Keeper
    from engine.seats.health import STALE_AFTER
    from engine.store import Store, patience
    try:
        with patience(PATIENCE), Store.open() as store:
            beat, error = Keeper(store, boot_at=None).heartbeat(), None
    except Exception as e:  # noqa: BLE001 — a store that cannot be opened is said, and the rest still shown
        beat, error = None, f"{type(e).__name__}: {' '.join(str(e).split())[:200]}"
    if beat is not None:   # the keeper's own source rides its heartbeat's JSON; it is a line of its own, not a step
        steps = beat.get("steps")
        beat["source"] = steps.pop("source", None) if isinstance(steps, dict) else None
    unit, timer, memory = unit_state(), unit_state(f"{CHECK}.timer"), recall()
    source = keeper_source(beat, unit)
    daily_timer, last = unit_state(f"{DAILY}.timer"), last_daily()
    fresh = beat is not None and time.time() - max(beat["started_at"] or 0, beat["ended_at"] or 0) <= STALE_AFTER
    mode = (beat_source(beat) or {}).get("mode")
    source_mode = mode if mode in ("published", "checkout_local") else "unknown"
    if as_json:
        print(json.dumps({"schema": "engine-status/1", "source_mode": source_mode,
                          "heartbeat": beat, "source": source, "fresh": fresh, "store_error": error, "unit": unit,
                          "check": {"timer": timer, "memory": memory}, "daily": {"timer": daily_timer, "last": last}},
                         ensure_ascii=False, indent=1))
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
    print(source_text(source))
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
    jobs = memory.get("jobs") or {}
    if not jobs:
        print("Jobs: not looked at yet (the check watches the background jobs of ✅ A HEALTHY SYSTEM [ap:813C0E])")
    else:
        counts = Counter((jobs.get(job.unit) or {}).get("state") or "unseen" for job in JOBS)
        print("Jobs: " + " · ".join(f"{n} {state}" for state, n in counts.most_common())
              + " (the background jobs of ✅ A HEALTHY SYSTEM [ap:813C0E]; other ok ones not listed)")
        for job in JOBS:
            mine = jobs.get(job.unit) or {}
            if mine.get("state") in (OK, None) and not mine.get("outage") and job.answers not in WATCHDOG_ANSWERS:
                continue
            o, base = mine.get("outage"), mine.get("count_told")
            told = "" if not o else (f" · ⚠️ outage since {_at(o['since'])}, told "
                                     f"{(o.get('told') or {}).get('to') or 'the primary'} at {_at(o['told']['at'])}"
                                     if o.get("told") else f" · ⚠️ outage since {_at(o['since'])}, NOT yet told")
            if o and o.get("told") and base:
                told += f" · tells again at {base['count'] + CLAUDE_PROCESS_EXCESS} leaks"
            print(f"  {job.unit}: {mine.get('state')} · {mine.get('reason')}{told}")
    print(f"Daily: {DAILY}.timer · installed {'yes' if daily_timer['installed'] else 'no'} · enabled "
          f"{daily_timer['enabled']} · active {daily_timer['active']} · "
          + (_daily_word(last) if last else "no pass yet"))
    return 0 if fresh else 2


# @beacon[
#   id=oc-engine@main,
#   slice_labels=opc-engine,opc-runtime-code,opc-engine-check,
#   kind=ast,
#   comment=Engine CLI entry from the published snapshot, reporting stale breaking-epoch builds as structured JSON or concise text with exit 75. Keeper source and restart readback remain explicit; install verifies mail sudoers before canonical units, and each job retains its independent Mail outcome.,
# ]
def main(argv=None) -> int:
    """The CLI-only stale-build boundary; ordinary imports never alter process exception handling."""
    from engine.store import StaleBuildError
    try:
        return _main(argv)
    except StaleBuildError as error:
        if "--json" in (sys.argv[1:] if argv is None else argv):
            print(json.dumps({"ok": False, "error": {"code": "stale_build", "message": str(error)}}))
        else:
            print(str(error), file=sys.stderr)
        return 75


# @beacon[
#   id=oc-engine@_main,
#   slice_labels=opc-engine,opc-engine-check,opc-runtime-code,
#   kind=ast,
#   comment=The engine CLI's verbs. run is what oc-engine.service starts: Store.open, a SourceKeeper carrying the source identity it started from, capture.arm before the first pass, then Keeper.run; pass is one pass by hand; the other verbs are status, capture, restart, check, daily and install.,
# ]
def _main(argv=None) -> int:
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
    run = verbs.add_parser("run", help="the keeper's loop (the service); it arms its capture first")
    run.add_argument("--passes", type=int, help="stop after this many passes")
    capture_ = verbs.add_parser("capture", help="save what the running keeper is doing now (every thread's stack, its "
                                                "pending asyncio tasks) under the engine's captures folder; restart "
                                                "nothing")
    capture_.add_argument("--json", action="store_true")
    restart_ = verbs.add_parser("restart", help="a hung keeper's remedy: the capture first, then sudo -n systemctl "
                                                "restart oc-engine; a failed capture is said and never holds the "
                                                "restart")
    restart_.add_argument("--json", action="store_true")
    check_ = verbs.add_parser("check", help="one look from outside the keeper: tell the primary, once, when it stops "
                                            "passing, cannot read its table, has not reached Workflowy for 15 "
                                            "minutes or a step of it keeps raising, or a background job keeps "
                                            "failing, hangs or stays down, and once when that ends")
    how = check_.add_mutually_exclusive_group()
    how.add_argument("--dry-run", action="store_true", help="look, and print what it would send; change nothing")
    how.add_argument("--drill", choices=DRILLS, help="compose that outage's message as of now and route it as a dry "
                                                     "run; nothing is sent")
    check_.add_argument("--json", action="store_true")
    daily_ = verbs.add_parser("daily", help="the daily pass: one fresh frontier-model seat looks at the background jobs "
                                            "for what a script gets wrong; it may fix documentation, never a script, "
                                            "and tells the inbox when something is really wrong")
    daily_.add_argument("--dry-run", action="store_true", help="print what it would look at; start and write nothing")
    install = verbs.add_parser("install", help="install oc-engine.service (enabled, not started), the check's timer, "
                                               "the daily pass's timer and the Desk sweep's timer (enabled and started)")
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
            preflight = command[2] == "-l"
            try:
                done = subprocess.run(command, input=unit_text(Path(command[3]).name) if command[2] == "tee" else None,
                                      capture_output=True, text=True, timeout=120)
            except (OSError, subprocess.SubprocessError) as error:
                if not preflight:
                    raise
                done = subprocess.CompletedProcess(command, 1, "", str(error))
            if preflight and (done.returncode or not MAIL_SUDOERS.is_file()):
                print("oc.sh engine install: mail worker sudoers preflight failed; root bootstrap is required "
                      "(docs/install.md step 11). Run from Windows PowerShell:\n" + MAIL_SUDOERS_BOOTSTRAP,
                      file=sys.stderr)
                return 1
            if done.returncode:
                print(f"oc.sh engine install: {' '.join(command)}: {(done.stderr or done.stdout).strip()[:300]}",
                      file=sys.stderr)
                return 2
        print(f"{UNIT}.service installed and enabled at boot (not started): sudo systemctl start {UNIT}\n"
              f"{CHECK}.timer installed, enabled and started: the engine check looks every minute "
              f"(oc.sh engine status shows it)\n"
              f"{DAILY}.timer installed, enabled and started: the daily pass looks once a day at 11:30 UTC "
              f"(oc.sh engine daily --dry-run shows what it looks at)\n"
              f"{SWEEP}.timer installed, enabled and started: the Desk's recovery sweep acts every minute "
              f"on what the Desk store says is due (the engine check watches it with the other background jobs)")
        return 0

    if args.verb == "daily":
        result = daily(dry_run=args.dry_run)
        if args.dry_run:
            print(result["brief"])
            print(f"\nDry run: {result['reason']}. A real run starts one fresh seat ({DAILY_SEAT['model']} · "
                  f"{DAILY_SEAT['effort']}) in {daily_dir()}/DP-‹UTC stamp›, its system prompt "
                  f"{stable_entry(f'agents/memory/{DAILY_KIND}.md', origin=__file__)}.")
        elif result["state"] == "started":
            print(f"Daily pass {result['run']} started: {result['session']} ({result['reason']}) · {result['folder']}\n"
                  f"Wait: bash {stable_entry('scripts/oc_seat.sh', origin=__file__)} wait {result['session']} --max 540")
        else:
            print(f"Daily pass: {result['state']} · {result['reason']}")
        return result["code"]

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
            jobs, sent = result.get("jobs") or {}, result.get("jobs_sent")
            if jobs:
                faults = [unit for unit, state in jobs.items() if state not in (OK, "off", "watching", "halted")]
                said += (" · jobs: " + ", ".join(f"{n} {state}" for state, n in Counter(jobs.values()).most_common())
                         + (f" ({', '.join(faults)})" if faults else ""))
            for delivery in sent or []:
                said += (f" · {delivery['unit']} to the primary: {delivery['outcome']}"
                         + (f" ({delivery['to']})" if delivery.get("to") else "")
                         + (f" · {delivery['detail']}" if delivery.get("detail") else ""))
            print(said)
        if args.drill:
            return 0 if result["sent"]["outcome"] == "dry run" else 1
        return 1 if result.get("owed") else 0

    if args.verb in ("capture", "restart"):
        from engine.capture import CAPTURED, PARTIAL
        result = restart() if args.verb == "restart" else {"capture": capture_keeper("by hand")}
        print(json.dumps(result, ensure_ascii=False, indent=1, default=str) if args.json else restart_words(result))
        captured = result["capture"]["outcome"] in (CAPTURED, PARTIAL)
        if args.verb == "capture":
            return 0 if captured else 1
        return 2 if not result["restart"]["ok"] else 0 if captured else 3

    if args.verb == "status":
        return status(args.json)
    from engine import capture
    from engine.keeper import Keeper, line
    from engine.store import Store

    class SourceKeeper(Keeper):
        """The keeper with the source it started from on every heartbeat it writes: the row's steps JSON gains a
        `source` key no step claims (the heartbeat's existing JSON, no schema change), so `engine status` reports the
        commit the RUNNING keeper loaded, never the status caller's own, and can cross-check /proc/‹MainPID›/cmdline."""

        def __init__(self, store, source, **kwargs):
            self.source = source
            super().__init__(store, **kwargs)

        def _beat(self, started, ended, report):
            if self.source is not None:
                report = {**report, "steps": {**(report.get("steps") or {}), "source": self.source}}
            super()._beat(started, ended, report)

    store = Store.open()
    if args.verb == "run":
        keeper = SourceKeeper(store, identity_from_file(__file__))
        print(capture.arm_words(capture.arm(context=keeper.capture_context)), flush=True)   # before its first pass
        keeper.run(passes=args.passes, out=lambda text: print(text, flush=True))
        return 0
    report = Keeper(store).run_pass()
    print(line(report))
    return 2 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
