#!/usr/bin/env python3
"""oc_strands.py: wake the OpenCode sessions that a restart or a config reload left waiting on background work
that will never report.

Why: OpenCode delivers a background shell's completion from inside its own process, so the processes that wake
waiting sessions (a Conductor's `oc_seat wait`, an `oc.sh timer`, a worker's background test run) die with it:
  · a config reload (`--activate` when opencode.json changed: POST /api/location/reload) or any other location
    teardown kills the location's shells together with the fiber that would have delivered their notice (2.2.x).
    The job settles `cancelled` in OpenCode's live job list and no notice ever reaches the session;
  · a process restart (a crash, a reboot, or any restart when no PTY handoff ran: the guarded restart, `--warm`,
    `oc_upgrade.sh`) kills them too, and at boot OpenCode admits "Command cancelled because the server restarted"
    with resume:false: it sits in the session's inbox and never wakes an idle owner (session/execution/restart.ts:
    "Restart notices must not revive idle owners").
Either way an idle Conductor sits with nothing to wake it (11-07 03:37, 11-08 18:45 and 19:55). OpenCode 2.3 runs
local shells in its process daemon and watches them from the server, so a reload keeps them running and delivers
their notices, and both restarts (`--warm` and the guarded one) hand the daemon to the new server
(opencode_server.replace_service), which keeps the shells and their notices; a crash, a reboot, and a restart whose
handoff was unavailable still end them and hold the notice.

One sweep finds both from OpenCode's own records and wakes each owner once, as the lost completion would have: the
live job list (`GET /api/experimental/job`: a shell job settled but never notified, `cancelled` while its durable row
still says `running`) and the inbox (`session_inbox`: a held background-shell notice on an idle session). It is
cause-agnostic: whatever ended the shells, the evidence is the same. The engine store is the one record: each loss is
a `strand_losses` row and each owner's notice is a pending `msg_messages` row committed with it in ONE
`("strand", "msg")` outbox transaction, so a repeat sweep finds the jobs already recorded and wakes nobody twice;
any failure rolls both tables back. The sweep refuses to act until the mailbox authority is live
(`Mail.require_live`; the CLI exits 75 before that). Unreadable evidence means no action. Delivery is the mailbox's;
nothing is killed, restarted or replayed.

    oc.sh strands                 # report: background work OpenCode ended without telling its owner (read-only)
    oc.sh strands --wake          # the sweep: notify each owner once (what the timer and the restart scripts run)
    oc.sh strands --install       # a systemd user timer: --wake --quiet every 2 minutes; records today's losses first
    oc.sh strands --uninstall | --status

restart_oc_server.sh runs the sweep itself after a config reload and after every restart (after_lifecycle), so a
planned restart wakes its strands at once; the timer covers everything else (a crash, a delayed location teardown).
A normal sweep prints nothing; each notice sent prints one line. State: ~/.local/state/opencode-companion/strands/ (the detector's last.json only).
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime
import errno
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from typing import Callable
from zoneinfo import ZoneInfo

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from published_source import stable_entry  # noqa: E402 — after the path line above

REPO = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("OC_STRANDS_STATE") or Path.home() / ".local/state/opencode-companion/strands")
UNIT_DIR = Path.home() / ".config/systemd/user"
UNIT = "oc-strands"
GRACE_S = 10.0              # a normal notice lands within a second of the shell's end; older evidence is a loss
FIRST_RUN_FRESH_S = 3600.0  # with no ledger, only losses this recent are acted on; older ones are recorded as found
KEEP_S = 30 * 86400         # ledger entries outlive their evidence by this long
MAX_WAKES = 50              # notices per sweep, a bound on any surprise
EASTERN = ZoneInfo("America/New_York")


def _is_connection_refused(error: BaseException | None) -> bool:
    """True when an exception or its wrapped cause chain is ECONNREFUSED."""
    seen: set[int] = set()
    cur: object = error
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, ConnectionRefusedError) or getattr(cur, "errno", None) == errno.ECONNREFUSED:
            return True
        cur = getattr(cur, "reason", None) if getattr(cur, "reason", None) is not None else getattr(cur, "__cause__", None)
    return False


class Unreadable(RuntimeError):
    """OpenCode's records could not be read; the sweep does nothing rather than guess."""


@dataclass(frozen=True)
class Loss:
    key: str        # the background job's id (= its shell id): the same in the job list and in the held notice
    session: str    # the owner OpenCode would have notified
    cause: str      # "reload": settled in a live process, notice never delivered · "restart": held in the inbox
    command: str
    at_ms: int      # when the job ended (reload) or when OpenCode admitted its held notice (restart)
    state: str      # cancelled · error · completed


def opencode_db() -> Path:
    """OpenCode's own database, where it resolves it (XDG_DATA_HOME, as a scratch server's override)."""
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "opencode/opencode.db"


def lost_jobs(get: Callable, now_ms: float, grace_s: float = GRACE_S) -> list[Loss]:
    """Shell jobs OpenCode settled but never notified: its live job list keeps a job until its notice is admitted,
    so one that ended more than grace_s ago and is still listed has a notice that died with its location."""
    try:
        items = get("/api/experimental/job?kind=shell", timeout=30)
    except Exception as error:  # noqa: BLE001  — refused, timed out, a changed route: never act on a guess
        raise Unreadable(f"GET /api/experimental/job: {error}") from error
    if not isinstance(items, list):
        raise Unreadable("GET /api/experimental/job: not a list")
    losses = []
    for job in items:
        if not isinstance(job, dict) or job.get("kind") != "shell" or job.get("status") in (None, "running"):
            continue
        ended = (job.get("time") or {}).get("completed")
        if not isinstance(ended, (int, float)) or now_ms - ended < grace_s * 1000 or not job.get("sessionID"):
            continue
        losses.append(Loss(str(job.get("id")), str(job["sessionID"]), "reload",
                           str(job.get("command") or job.get("title") or ""), int(ended), str(job["status"])))
    return losses


# @beacon[
#   id=oc-strands@held_notices,
#   slice_labels=opc-basic,opc-data-questions,
#   kind=ast,
#   comment=Read OpenCode background-shell notices queued in opencode.db session_inbox with resume:false so oc_strands.sweep can detect sessions waiting on lost shell completions.,
# ]
def held_notices(db: Path, now_ms: float, grace_s: float = GRACE_S) -> list[Loss]:
    """Background-shell notices OpenCode admitted to a session's inbox with resume:false (its boot recovery after a
    restart) and no run has taken yet. Read-only on OpenCode's database; a missing table or column is Unreadable."""
    if not db.is_file():
        raise Unreadable(f"no OpenCode database at {db}")
    try:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5) as con:
            rows = con.execute("select session_id, payload, time_created from session_inbox "
                               "where type = 'synthetic'").fetchall()
    except sqlite3.Error as error:
        raise Unreadable(f"OpenCode session_inbox: {error}") from error
    losses = []
    for sid, payload, created in rows:
        try:
            data = json.loads(payload)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(created, (int, float)) or now_ms - created < grace_s * 1000:
            continue
        meta = data.get("metadata")
        if not isinstance(meta, dict) or meta.get("source") != "shell":
            continue
        key = meta.get("jobID") or meta.get("shellID")
        state = meta.get("state")
        if not isinstance(key, str) or not key or not isinstance(state, str) or not state:
            continue
        command = data.get("description") if isinstance(data.get("description"), str) else meta.get("command")
        losses.append(Loss(key, str(sid), "restart", command if isinstance(command, str) else "", int(created), state))
    return losses


# @beacon[
#   id=oc-strands@busy_sessions,
#   slice_labels=opc-basic,opc-room-api,
#   kind=ast,
#   comment=Query currently running OpenCode sessions through paged canonical Room evidence (room.sessions(backend="opencode", running=True)); silent or unreadable OpenCode/store coverage raises Unreadable instead of returning an empty idle proof.,
# ]
def busy_sessions(get: Callable) -> set[str]:
    """Currently running OpenCode sessions from Room; silent or unreadable coverage raises ``Unreadable``."""
    import oc_meta
    from engine.meta.views import coverage_state, format_coverage

    try:
        with oc_meta.open_room() as room:
            rows, pages = oc_meta._room_pages(
                lambda cursor: room.sessions(backend="opencode", running=True, cursor=cursor)
            )
            cov = oc_meta._room_typed_coverage(room, pages, listing=False)
    except Exception as error:  # noqa: BLE001
        raise Unreadable(f"Room OpenCode busy sessions: {error}") from error
    store_err = next((p.get("error") for p in pages if p.get("error")), None)
    if store_err or any((p.get("coverage") or {}).get("store", "ok") != "ok" for p in pages):
        msg = (store_err or {}).get("message") or "Room store unavailable"
        raise Unreadable(f"Room OpenCode busy sessions: {msg}")
    oc_cov = cov.get("opencode")
    if coverage_state(oc_cov) in ("silent", "stale", "not_indexed", "not_offered", "unknown", "unnoted", "unavailable"):
        raise Unreadable(f"Room OpenCode coverage unreadable ({format_coverage(oc_cov)})")
    return {row["id"] for row in rows if row.get("id")}


def clock(ms: float) -> str:
    return datetime.fromtimestamp(ms / 1000, EASTERN).strftime("%H:%M %Z")


def head(command: str, width: int = 140) -> str:
    one = " ".join(command.split()).replace("`", "'")
    return one if len(one) <= width else one[: width - 1] + "…"


def compose(losses: list[Loss]) -> str:
    """The one notice an owner gets: what ended, how it ended, and what to do; labelled as the harness's, not Dan's."""
    reload = [loss for loss in losses if loss.cause == "reload"]
    restart = [loss for loss in losses if loss.cause == "restart"]
    lines = ["🔁 RESTART NOTICE from the harness's strand sweep (oc.sh strands), not Dan."]
    if reload:
        lines.append(f"OpenCode reloaded its configuration (or rebuilt this folder's services) and ended "
                     f"{len(reload)} background shell{'s' if len(reload) > 1 else ''} of yours without telling you:")
        lines += [f"- `{head(loss.command)}` (shell {loss.key}, {loss.state} at {clock(loss.at_ms)})" for loss in reload]
    if restart:
        lines.append(f"OpenCode restarted and cancelled {len(restart)} background shell{'s' if len(restart) > 1 else ''} "
                     "of yours. Its own notices (state=\"cancelled\") are just above this message, but OpenCode does not "
                     "wake an idle session for them:")
        lines += [f"- `{head(loss.command)}` (shell {loss.key}, restart at {clock(loss.at_ms)})" for loss in restart]
    lines.append("Nothing else will wake you for these. Check the work they were waiting on (a worker's Result or "
                 "PARTIAL in its socket, `oc_seat.sh info ‹id›`), collect what has finished, and start again only the "
                 "waits or runs you still need. If nothing is waiting on them any more (you handed off, or you already "
                 "re-armed), say so in one line and stop.")
    if reload:
        lines.append("After OpenCode's next restart you may also get its own late \"Command cancelled because the "
                     "server restarted\" notice for these same shells; it needs no action.")
    return "\n".join(lines)


class OpenCode:
    """The sweep's whole contact with OpenCode, injectable for tests."""

    def __init__(self, db: Path | None = None):
        from oc_client import oc_get
        self.get = oc_get
        self.db = db or opencode_db()

    def losses(self, now_ms: float, grace_s: float) -> list[Loss]:
        return lost_jobs(self.get, now_ms, grace_s) + held_notices(self.db, now_ms, grace_s)

    def busy(self) -> set[str]:
        return busy_sessions(self.get)

@dataclass
class Report:
    losses: list[Loss]
    sent: list[tuple[str, str, int]]     # (session, msg id, losses covered)
    baseline: int = 0
    first_run: bool = False


# @beacon[
#   id=oc-strands@sweep,
#   slice_labels=opc-basic,opc-data-map,opc-mail,opc-engine,
#   kind=ast,
#   comment=Run one oc-strands pass over OpenCode sessions: detects lost-shell sessions from the job list, held_notices and Room's busy sessions, then records each owner's losses and one notice in ONE atomic ("strand", "msg") outbox transaction through Strand.record_losses_and_notify behind Mail.require_live (idempotent by job key, zero orphans on failure), and writes strands/last.json (report-only when wake=False).,
# ]
def sweep(*, wake: bool = True, quiet: bool = False, out: Callable[[str], None] = print,
          opencode: OpenCode | None = None, now: Callable[[], float] = time.time, state: Path = STATE,
          grace_s: float = GRACE_S, baseline_all: bool = False) -> Report:
    """One pass. Report-only (wake=False) writes no engine row. With wake: refuse until Mail is live, then commit
    each owner's new losses and their one notice in ONE ("strand", "msg") outbox transaction. A reload loss is
    delivered whatever the owner is doing (a busy session reads it at its next step, as the lost notice would have
    been); a held restart notice needs a wake only when its owner is idle (a busy one drains its own inbox). With no
    recorded loss yet, losses older than FIRST_RUN_FRESH_S (all of them with baseline_all) are recorded as found,
    not sent."""
    opencode = opencode or OpenCode()
    now_s = float(now())
    now_ms = now_s * 1000
    losses = opencode.losses(now_ms, grace_s)
    if not wake:
        return Report(losses, [])
    from engine.msg import Mail
    from engine.seats import Seats
    from engine.store import Store
    from engine.strand import Strand
    with Store.open() as store:
        Mail.ensure(store)
        Strand.ensure(store)
        mail = Mail(store, Seats(store), clock=now)
        mail.require_live()
        strand = Strand(store, mail=mail, clock=now)
        known = {row["job"] for row in store.read("SELECT job FROM strand_losses")}
        first = not known
        report = Report(losses, [], first_run=first)
        fresh = [loss for loss in losses if loss.key not in known]
        if first:
            old = [loss for loss in fresh if baseline_all or now_ms - loss.at_ms > FIRST_RUN_FRESH_S * 1000]
            for sid, mine in _owner_groups(old).items():
                strand.record_losses_and_notify(_loss_rows(mine, now_s), session=sid,
                                                notice_body=None, notice_key=None, now=now_s)
            report.baseline = len(old)
            old_keys = {loss.key for loss in old}
            fresh = [loss for loss in fresh if loss.key not in old_keys]
        busy = opencode.busy() if fresh else set()
        for sid, mine in list(_owner_groups(fresh).items())[:MAX_WAKES]:
            if sid in busy and all(loss.cause == "restart" for loss in mine):
                continue
            digest = hashlib.sha256("|".join(sorted(loss.key for loss in mine)).encode("utf-8")).hexdigest()[:12]
            notice_key = f"strand:{sid}:{digest}"
            text = compose(mine)
            result = strand.record_losses_and_notify(
                _loss_rows(mine, now_s), session=sid, notice_body=text, notice_key=notice_key, now=now_s)
            notice = result["notice"]
            report.sent.append((sid, f"M-{notice['id']}", len(mine)))
            causes = " and ".join(sorted({loss.cause for loss in mine}))
            out(f"🔁 strand sweep: notified {sid} of {len(mine)} background shell(s) ended by an OpenCode "
                f"{causes} (M-{notice['id']})")
        if first and report.baseline and not quiet:
            out(f"First strand sweep: {report.baseline} earlier loss(es) recorded as found, not notified "
                f"(older than {FIRST_RUN_FRESH_S / 3600:.0f} h or baseline): `oc.sh strands` lists them.")
    write_last(state, report, None)
    return report


def _owner_groups(losses: list[Loss]) -> dict[str, list[Loss]]:
    """The losses one owner's one notice covers, in first-seen order."""
    owners: dict[str, list[Loss]] = {}
    for loss in losses:
        owners.setdefault(loss.session, []).append(loss)
    return owners


def _loss_rows(losses: list[Loss], now_s: float) -> list[dict]:
    """The rows Strand.record_losses_and_notify stores for one owner group."""
    return [{"job": loss.key, "cause": loss.cause, "lost_at": float(loss.at_ms) / 1000.0, "noted_at": now_s}
            for loss in losses]


def write_last(state: Path, report: Report | None, error: str | None) -> None:
    """The last sweep's outcome for --status (overwritten, never appended)."""
    try:
        state.mkdir(parents=True, exist_ok=True)
        body = {"at": datetime.now(EASTERN).isoformat(timespec="seconds"), "error": error}
        if report is not None:
            body.update(losses=len(report.losses), notices_sent=len(report.sent), baseline=report.baseline)
        (state / "last.json").write_text(json.dumps(body) + "\n", encoding="utf-8")
    except OSError:
        pass


# @beacon[
#   id=oc-strands@after_lifecycle,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Called by restart_oc_server.sh after a config reload and after every restart: wait out the grace then sweep once so a planned restart wakes its stranded idle owners at once; failures print one line and leave the timer to retry.,
# ]
def after_lifecycle(what: str, *, out: Callable[[str], None] = print, sleep: Callable[[float], None] = time.sleep) -> None:
    """restart_oc_server.sh's own sweep, once the operation that may have ended background shells is done."""
    sleep(GRACE_S + 2)
    try:
        report = sweep(wake=True, quiet=True, out=out)
    except Exception as error:  # noqa: BLE001  — the restart itself succeeded; the timer retries the sweep
        write_last(STATE, None, str(error)[:300])
        out(f"⚠️  Strand sweep after the {what} did not run ({error}); `oc.sh strands --wake` retries it.")
        return
    if report.sent:
        out(f"Strand sweep after the {what}: notified {len(report.sent)} session(s) whose background shells it ended.")


def recorded_statuses() -> dict[str, str]:
    """The Strand's recorded status per job id, read-only; {} when the store is absent or pre-Strand."""
    from engine.store import Store, default_path
    if not Path(default_path()).is_file():
        return {}
    try:
        with Store.reader() as store:
            return {row["job"]: row["status"] for row in store.read("SELECT job, status FROM strand_losses")}
    except Exception:  # noqa: BLE001 — the read-only report never fails on an absent or pre-Strand store
        return {}


def render(report: Report, statuses: dict[str, str], busy: set[str] | None) -> str:
    if not report.losses:
        return "No background shell is waiting on a notice OpenCode will not deliver."
    handled = sum(1 for loss in report.losses if loss.key in statuses)
    lines = [f"{len(report.losses)} background shell(s) OpenCode ended without telling their owner"
             + (f" ({handled} already notified or recorded by the sweep: see the status column):" if handled else ":")]
    for loss in sorted(report.losses, key=lambda item: item.at_ms):
        owner = "busy" if busy and loss.session in busy else "idle" if busy is not None else "?"
        lines.append(f"  {clock(loss.at_ms)} · {loss.cause} · {loss.state} · {loss.session} ({owner}) · "
                     f"{statuses.get(loss.key, 'new')} · {loss.key} · {head(loss.command, 90)}")
    return "\n".join(lines)


def install() -> int:
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    (UNIT_DIR / f"{UNIT}.service").write_text(
        "[Unit]\nDescription=Wake OpenCode sessions whose background shells a restart or reload ended "
        "(opencode-companion)\n\n"
        f"[Service]\nType=oneshot\nExecStart=/bin/bash {stable_entry('scripts/oc.sh', origin=__file__)} strands "
        "--wake --quiet\n"
        "TimeoutStartSec=300\n", encoding="utf-8")
    (UNIT_DIR / f"{UNIT}.timer").write_text(
        "[Unit]\nDescription=OpenCode strand sweep every 2 minutes\n\n"
        "[Timer]\nOnBootSec=2min\nOnUnitActiveSec=2min\nAccuracySec=15s\n\n"
        "[Install]\nWantedBy=timers.target\n", encoding="utf-8")
    report = sweep(wake=True, baseline_all=True)        # today's losses are recorded as found, never notified
    print(f"Baseline recorded: {report.baseline} earlier loss(es) recorded as found.")
    for cmd in (["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", f"{UNIT}.timer"]):
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            print((done.stdout + done.stderr).strip(), file=sys.stderr)
            return 1
    return status()


def uninstall() -> int:
    subprocess.run(["systemctl", "--user", "disable", "--now", f"{UNIT}.timer"], capture_output=True, timeout=60)
    for suffix in ("service", "timer"):
        (UNIT_DIR / f"{UNIT}.{suffix}").unlink(missing_ok=True)
    subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=60)
    print("removed the strand sweep timer (the restart script still sweeps after each restart)")
    return 0


def status() -> int:
    done = subprocess.run(["systemctl", "--user", "list-timers", f"{UNIT}.timer", "--all"],
                          capture_output=True, text=True, timeout=30)
    print((done.stdout or done.stderr).strip())
    last = STATE / "last.json"
    print("last sweep: " + (last.read_text(encoding="utf-8").strip() if last.exists() else "none yet"))
    return 0


# @beacon[
#   id=oc-strands@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Strand sweep CLI: report (read-only) the background shells OpenCode ended without notifying their owner, --wake commits each owner's losses and one notice in ONE ("strand", "msg") outbox transaction behind Mail.require_live (exit 75 before the mailbox is live), --install/--status the every-2-minute systemd user timer.,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--wake", action="store_true", help="notify each owner of a new loss once (the sweep)")
    group.add_argument("--install", action="store_true", help="install and start the every-2-minute timer")
    group.add_argument("--uninstall", action="store_true", help="remove the timer")
    group.add_argument("--status", action="store_true", help="the timer and the last sweep")
    parser.add_argument("--quiet", action="store_true", help="print only the notices sent (the timer's mode)")
    parser.add_argument("--json", action="store_true", help="report as JSON")
    args = parser.parse_args(argv)
    from engine.msg import MailNotLive
    try:
        if args.install:
            return install()
        if args.uninstall:
            return uninstall()
        if args.status:
            return status()
        if args.wake:
            sweep(wake=True, quiet=args.quiet)
            return 0
        opencode = OpenCode()
        report = sweep(wake=False, opencode=opencode)
        busy = opencode.busy()
        statuses = recorded_statuses()
    except MailNotLive as error:
        write_last(STATE, None, str(error)[:300])
        print(f"strand sweep: the mailbox is not live, nothing sent: {error}", file=sys.stderr)
        return 75
    except Unreadable as error:
        if args.wake:
            write_last(STATE, None, str(error)[:300])
        if args.quiet and _is_connection_refused(error):
            return 0                                     # OpenCode is down: its restart sweeps when it is back
        print(f"strand sweep: OpenCode's records are unreadable, nothing done: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps([dict(asdict(loss), status=statuses.get(loss.key, "new"),
                               owner_busy=loss.session in busy) for loss in report.losses]))
    else:
        print(render(report, statuses, busy))
    return 0


if __name__ == "__main__":
    sys.exit(main())
