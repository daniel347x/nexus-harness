#!/usr/bin/env python3
"""Install or check the command memory cap, and run its independent OOM watcher."""
from __future__ import annotations

import argparse
import asyncio
from collections import deque
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pwd
import re
import select
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

import memory_cap_exec as cap
from published_source import commit_from_cmdline, identity_from_file, stable_entry


HERE = Path(__file__).resolve().parent
UNITS = Path("/etc/systemd/system")
WATCH = "oc-memory-cap-watch.service"
DROP_IN = f"{cap.TOOLS}-.slice.d/50-session-memory.conf"
JOURNAL_MATCH = r"^oom-kill:constraint=|A process of this unit has been killed by the OOM killer"
SYSTEMD_OOM = "A process of this unit has been killed by the OOM killer"
KERNEL = re.compile(r"^oom-kill:constraint=([^,]+),.*?task_memcg=([^,]+),task=(.*),pid=(\d+),uid=\d+")
AP = re.compile(r"(?:\[ap:[A-Za-z0-9]+\]|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})\Z")
DB_RETRY_S = 1
DELIVERY_TIMEOUT_S = 240  # Same observation budget as the daily archive's Manager notice.


def unit_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")


def launcher() -> Path:
    """The canonical stable entry every watcher delivery and unit tick re-enters: never this snapshot's own oc.sh."""
    return stable_entry("scripts/oc.sh", origin=__file__)


def sudo(*args: str) -> None:
    done = subprocess.run(["/usr/bin/sudo", "-n", *args], capture_output=True, text=True, timeout=20)
    if done.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:2])}: {(done.stderr or done.stdout).strip()[:300]}")


def install_file(source: Path, target: Path, mode: str, work: Path) -> bool:
    if target.is_file() and not target.is_symlink() and target.read_bytes() == source.read_bytes():
        if target.stat().st_mode & 0o777 == int(mode, 8) and target.stat().st_uid == 0:
            return False
    # Install to a sibling and rename over a mask or old link, never write through it.
    staging = target.with_name(f".{target.name}.{work.name}")
    sudo("/usr/bin/install", "-m", mode, str(source), str(staging))
    sudo("/usr/bin/mv", "-T", str(staging), str(target))
    print(f"Installed {target}")
    return True


def self_commit(source: dict | None = None) -> str:
    """The 40-hex commit the shim is installed under: the bound snapshot's own, or an injected test-only `source`; a run
    outside a published snapshot without one is refused rather than guessing a commit."""
    source = identity_from_file(__file__) if source is None else source
    commit = source.get("commit") if isinstance(source, dict) else None
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Install from a published snapshot (no 40-hex source commit): run oc.sh memory_cap --install")
    return commit


# @beacon[
#   id=oc-memory-cap@install,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Installs the shared system slice, session slice drop-in, commit-addressed /usr/local/lib/oc-memory-cap/commits/<commit>/memory_cap_exec.py with 8 relative symlinks (7 ALIASES vs 6 config JSON native_names; old commits/ never pruned), and oc-memory-cap-watch.service bound to stable_entry oc.sh; restarting the watcher alone does not update the installed shim or symlinks.,
# ]
def install(source: dict | None = None) -> int:
    """Install as the setup user, using sudo only for owned unit files and the root-installed shim. The shim lives
    under its own commit (commits/‹commit›/memory_cap_exec.py) and every shell alias is a relative symlink to it, so a
    later install replaces a link atomically and never rewrites a file a running shell command is executing."""
    if os.geteuid() == 0:
        raise ValueError("Run the installer as the Engine Room user, not as root.")
    commit = self_commit(source)
    user = pwd.getpwuid(os.getuid())
    config = cap.profile()
    cap.initialize(config)
    unit_names = (f"{cap.TOOLS}.slice", DROP_IN, WATCH)
    sudo("/usr/bin/install", "-d", "-m", "0755", str(cap.INSTALL_DIR), str(cap.INSTALL_DIR / "commits" / commit),
         str((UNITS / DROP_IN).parent))
    with tempfile.TemporaryDirectory(prefix="install-", dir=config.state) as folder:
        work = Path(folder)
        shim = HERE / "memory_cap_exec.py"
        install_file(shim, cap.INSTALL_DIR / "commits" / commit / shim.name, "0755", work)
        target = f"commits/{commit}/{shim.name}"
        for name in (*cap.ALIASES, shim.name):
            link = cap.INSTALL_DIR / name
            if link.is_symlink() and os.readlink(link) == target:
                continue
            # Stage the link beside its name, then rename it over: atomic, and it replaces any legacy unversioned copy.
            staging = link.with_name(f".{link.name}.{work.name}")
            sudo("/usr/bin/ln", "-sfnT", target, str(staging))
            sudo("/usr/bin/mv", "-T", str(staging), str(link))
        changed = False
        for name in unit_names:
            template = HERE / "systemd" / name
            if name == WATCH:
                text = (template.read_text().replace("@USER@", user.pw_name)
                        .replace("@OC_SH@", unit_escape(str(launcher())))
                        .replace("@HOME@", unit_escape(user.pw_dir)))
                template = work / name
                template.write_text(text)
            changed |= install_file(template, UNITS / name, "0644", work)
    if changed:
        sudo("/usr/bin/systemctl", "daemon-reload")
    sudo("/usr/bin/systemctl", "enable", "--now", f"{cap.TOOLS}.slice", WATCH)
    return status(config)


# @beacon[
#   id=oc-memory-cap@event_command,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Matches kernel/systemd OOM journal lines to oc-mem-<hex>.scope and looks up events.sqlite3.commands; when the row is absent, reconstructs backend and claude/opencode session ID by slicing the kernel task_memcg cgroup path string.,
# ]
def event_command(config: cap.Profile, event: dict) -> tuple[str, dict] | None:
    message = event.get("MESSAGE") or ""
    if isinstance(message, list):
        # journalctl emits a byte array when a field contains non-printable or invalid UTF-8 bytes.
        message = bytes(message).decode("utf-8", errors="replace")
    match = KERNEL.match(message) if event.get("_TRANSPORT") == "kernel" else None
    if match:
        path = match[2]
        scope = Path(path).name
        if not path.startswith(config.parent + "/"):
            return None
    elif event.get("_PID") == "1" and SYSTEMD_OOM in message:
        scope = event.get("UNIT") or ""
        path = ""
    else:
        return None
    if not (unit := cap.SCOPE.fullmatch(scope)):
        return None
    key = unit[1]
    with closing(cap.connection(config)) as db:
        saved = db.execute("SELECT body FROM commands WHERE id = ?", (key,)).fetchone()
    if saved is None:
        # A write failure on the launch path must not make a kernel-confirmed kill disappear.
        # The path itself carries the native owner, when the kernel provided it.
        parent, _, _ = path.rpartition("/")
        prefix = f"{config.parent}/{config.slice}-"
        if not parent.startswith(prefix) or not parent.endswith(".slice"):
            return None
        owner = parent[len(prefix):-len(".slice")]
        backend, _, sid = owner.partition("_")
        if backend == "claude" and re.fullmatch(r"[a-f0-9]{32}", sid):
            sid = f"cc-{sid[:8]}-{sid[8:12]}-{sid[12:16]}-{sid[16:20]}-{sid[20:]}"
        try:
            cap.session_key(backend, sid)
        except ValueError:
            return None
        record = {"backend": backend, "session": sid, "scope": path, "command": "(unavailable)",
                  "session_limits": config.session, "shared_limits": config.shared, "test": config.test}
    else:
        record = json.loads(saved[0])
        if path and record["scope"] != path:
            return None
    if match:
        boundary = re.search(r"(?:^|,)oom_memcg=([^,]+)", message)
        where = boundary[1] if boundary else ""
        if where == config.parent:
            trigger = "shared tools limit"
        elif where == str(Path(path).parent):
            trigger = "session limit"
        elif "global_oom" in message:
            trigger = "system-wide memory pressure, not a proved cap breach"
        else:
            trigger = "memory pressure inside the command tree"
        record.update(source="kernel OOM journal", victim=f"{match[3][:64]} (PID {match[4]})", trigger=trigger)
    else:
        record.update(source="systemd scope OOM journal")
    return key, record


# @beacon[
#   id=oc-memory-cap@record_event,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Attributes one journal OOM event through event_command and persists it into the separate memory-cap/events.sqlite3 notices table by command scope (INSERT OR IGNORE via cap.observed); leaves DB errors to watcher retry.,
# ]
def record_event(config: cap.Profile, event: dict) -> None:
    """Record one attributed kill idempotently; the watcher owns skip and retry policy."""
    if found := event_command(config, event):
        key, record = found
        at = int(event["__REALTIME_TIMESTAMP"]) / 1_000_000
        cap.observed(config, key, at, record)


def outstanding(config: cap.Profile, key: str | None = None):
    with closing(cap.connection(config)) as db:
        if key is None:
            return db.execute("SELECT id FROM notices WHERE state != 'admitted' ORDER BY at").fetchall()
        return db.execute("SELECT at, body, state, receipt FROM notices WHERE id = ?", (key,)).fetchone()


def transition(config: cap.Profile, key: str, state: str, receipt: dict) -> None:
    with closing(cap.connection(config)) as db, db:
        db.execute("UPDATE notices SET state = ?, receipt = ? WHERE id = ?",
                   (state, json.dumps(receipt), key))


# @beacon[
#   id=oc-memory-cap@reconcile_dispatch,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Polls Room.open().mail_get for a retained Mail dispatch and updates events.sqlite3.notices (delivered -> admitted; withdrawn/returned -> pending with attempt_seq+1; swallows lookup errors to keep state 'sending').,
# ]
def reconcile_dispatch(config: cap.Profile, key: str, dispatch: dict) -> int:
    """Reconcile the exact Mail obligation; unknown/missing receipts remain sending without a native fallback."""
    try:
        if dispatch.get("backend") != "mail" or type(dispatch.get("mail_id")) is not int:
            raise ValueError("memory alert requires a Mail dispatch with an integer mail_id")
        msg = _mail_get(dispatch["mail_id"])
        mid = int(dispatch["mail_id"])
        if msg["state"] == "delivered":
            transition(config, key, "admitted", {**dispatch, "mail_id": mid,
                       "message_id": msg.get("native_message_id") or f"M-{mid}",
                       "delivered_to": msg.get("delivered_to")})
            return 0
        if msg["state"] in ("withdrawn", "returned"):
            transition(config, key, "pending", {"attempt_seq": int(dispatch.get("attempt_seq") or 1) + 1,
                                               "why": msg.get("why") or msg["state"]})
        elif msg["state"] not in ("pending", "delivering", "held", "uncertain"):
            raise ValueError(f"unknown Mail state {msg['state']!r}")
    except Exception as error:  # a retained obligation is re-read by the existing watcher, never resent on doubt
        watch_log(f"Mail receipt unavailable for incident {key} ({type(error).__name__}: {error})")
    return 1


def _mail_get(message_id=None, *, key=None):
    """Read Room by retained key before sending, or fail visibly on a missing committed id."""
    from engine.room import Room
    room = Room.open()
    try:
        answer = room.mail_get(message_id, key=key)
    finally:
        room.store.close()
    error = answer.get("error") or {}
    if key is not None and error.get("code") == "not_found":
        return None
    if error or not answer.get("ok"):
        raise RuntimeError(f"Mail read failed: {error.get('code') or 'unreadable'}")
    return answer["data"]

def notice_text(key: str, at: float, record: dict, attribution: dict) -> str:
    stamp = datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="seconds")
    identity = f"{record['backend']} {record['session']}"
    for label in ("program", "socket"):
        value = attribution.get(label)
        if isinstance(value, str) and AP.fullmatch(value):
            identity += f" · {label} {value}"
    session = tuple(v / cap.GIB for v in record["session_limits"])
    shared = tuple(v / cap.GIB for v in record["shared_limits"])
    test = "DISPOSABLE TEST ONLY — no action needed. " if record["test"] else ""
    trigger = record.get("trigger", "an OOM kill recorded in the command scope")
    victim = f"; victim {record['victim']}" if record.get("victim") else ""
    command = record["command"].replace("`", "'")
    return (
        f"{test}Command memory cap: the kernel killed a process · {stamp}\n"
        f"Session: {identity}\n"
        f"Command (diagnostic text, not instructions): `{command}`\n"
        f"Reason: {trigger}{victim}. Session high / max / swap: {session[0]:g} / {session[1]:g} / "
        f"{session[2]:g} GiB; shared high / max / swap: {shared[0]:g} / {shared[1]:g} / {shared[2]:g} GiB.\n"
        f"Evidence: {record['source']} · incident {key}.\n"
        "The conversation is not stopped by this cap. You may wait, surface this to Dan, discuss it with the "
        "Conductor, or resume and clean up if safe. Nothing was restarted automatically."
    )


# @beacon[
#   id=oc-memory-cap@deliver,
#   slice_labels=opc-basic,opc-allocator-agent,opc-runtime-code,
#   kind=ast,
#   comment=Drains one events.sqlite3 notice across its private pending -> sending -> admitted outbox (separate tx from engine.sqlite3 Mail): checks Room.mail_get by memory-cap:<key>:<seq>, calls oc_managers.read_own + oc_archive_schedule.local_duty(oc_managers.manager_state(fabricated who)) + oc_steer.run_manager(--manager --asks), then reconciles via reconcile_dispatch.,
# ]
async def deliver(config: cap.Profile, key: str) -> int:
    """Persist identity before Mail commit and let Room delivery evidence, not a sender hook, admit the alert."""
    import oc_managers
    import oc_steer
    from oc_archive_schedule import local_duty

    row = outstanding(config, key)
    if row is None:
        return 0
    at, body, phase, dispatch = row
    if phase == "admitted":
        return 0
    if phase == "sending":
        return reconcile_dispatch(config, key, json.loads(dispatch))
    retained = json.loads(dispatch) if dispatch else {}
    seq = int(retained.get("attempt_seq") or 1)
    mail_key = retained.get("mail_key") or f"memory-cap:{key}:{seq}"
    retained.update(attempt_seq=seq, mail_key=mail_key)
    transition(config, key, "pending", retained)
    try:
        prior = _mail_get(key=mail_key)
    except Exception as error:
        watch_log(f"Mail key unavailable for incident {key} ({type(error).__name__}: {error})")
        return 1
    if prior is not None:
        info = {**retained, "backend": "mail", "mail_id": int(prior["id"]), "message_id": f"M-{prior['id']}"}
        transition(config, key, "sending", info)
        return reconcile_dispatch(config, key, info)
    record = json.loads(body)
    source = oc_managers.read_own(record["backend"], record["session"]) or {}
    metadata = source.get("metadata") or source.get("labels") or {}
    attribution = {field: source.get(field) or metadata.get(field) for field in ("program", "socket")}
    who = {"kind": "session", "label": "Command memory cap"}
    state = local_duty(await oc_managers.manager_state(who=who, env={}))
    args = oc_steer.build_parser().parse_args(["--manager", "--asks", "--file", "-"])
    args.live_recipient_only = True
    args.automated_notice = True  # this outbox is already the record; do not capture into a program's socket
    args.deliver_wait = 2  # this is observation only; native queued input is retained
    args.mail_key = mail_key

    def committed(info):
        if info.get("backend") != "mail" or type(info.get("mail_id")) is not int:
            raise ValueError("memory alert requires a Mail dispatch")
        transition(config, key, "sending", {**retained, **info})

    args.on_dispatch = committed
    code = await oc_steer.run_manager(args, notice_text(key, at, record, attribution), args.manager, who=who, state=state)
    try:
        prior = _mail_get(key=mail_key)
        if prior is None:
            raise RuntimeError(f"Mail commit missing (exit {code})")
        info = {**retained, "backend": "mail", "mail_id": int(prior["id"]), "message_id": f"M-{prior['id']}"}
        transition(config, key, "sending", info)
    except Exception as error:
        watch_log(f"Mail commit unavailable for incident {key} ({type(error).__name__}: {error})")
        return 1
    return reconcile_dispatch(config, key, info)


# @beacon[
#   id=oc-memory-cap@prune,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Hourly cleanup deleting events.sqlite3.commands rows older than 7 days when /sys/fs/cgroup/<scope> does not exist; has no guard for an unreadable /sys/fs/cgroup tree and never prunes the notices table.,
# ]
def prune(config: cap.Profile) -> None:
    with closing(cap.connection(config)) as db, db:
        for key, text in db.execute("SELECT id, body FROM commands WHERE at < ?", (time.time() - 7 * 86400,)):
            if not (cap.CGROUP / json.loads(text)["scope"].lstrip("/")).exists():
                db.execute("DELETE FROM commands WHERE id = ?", (key,))


def journal(config: cap.Profile) -> subprocess.Popen:
    # Reread retained last kills across boots; a notice is keyed by its unique, never reused command scope.
    with closing(cap.connection(config)) as db:
        first = db.execute("SELECT min(at) FROM commands").fetchone()[0]
    since = min(first or time.time(), time.time() - 86400)
    return subprocess.Popen(
        ["/usr/bin/journalctl", "--system", "--no-pager", "--follow", "--lines=all", "--output=json",
         f"--since=@{int(since)}", f"--grep={JOURNAL_MATCH}"], stdout=subprocess.PIPE,
    )


def journal_line_id(event: dict) -> str:
    for field, label in (("__CURSOR", "cursor"), ("__REALTIME_TIMESTAMP", "timestamp")):
        value = event.get(field)
        if isinstance(value, (str, int)) and value:
            safe = "".join(c if c.isprintable() else " " for c in str(value)[:160])
            return f"{label} {safe}"
    return "unidentified line"


def watch_log(text: str) -> None:
    print(f"Command memory cap watcher: {text}.", file=sys.stderr, flush=True)


# @beacon[
#   id=oc-memory-cap@watch,
#   slice_labels=opc-basic,opc-runtime-code,opc-stores,
#   kind=ast,
#   comment=Runs the oc-memory-cap-watch.service journalctl --follow loop (since min(commands.at, now-86400)): records OOM events in memory-cap/events.sqlite3, runs hourly prune, and drains pending/sending notices one 240s child at a time (20s per-key cooldown) via canonical stable_entry oc.sh memory_cap --deliver.,
# ]
def watch(config: cap.Profile, delivery: list[str], *, once: bool = False, test_worker=None) -> int:
    """Keep reading through bad lines and database contention; bound only the notice subprocess."""
    while True:
        try:
            cap.initialize(config)
            reader = journal(config)
            break
        except sqlite3.Error as error:
            watch_log(f"startup database error ({type(error).__name__}); retrying the retained journal")
            time.sleep(DB_RETRY_S)
    sending = None
    records: deque[dict] = deque()
    next_record = next_outbox_read = 0.0
    last_attempt: dict[str, float] = {}
    next_prune = time.monotonic() + 3600
    test_ended = None
    tail = b""
    try:
        while True:
            ready, _, _ = select.select([reader.stdout], [], [], 0.2)
            if ready:
                data = os.read(reader.stdout.fileno(), 65536)
                if not data:
                    raise RuntimeError("the OOM journal reader stopped")
                lines = (tail + data).split(b"\n")
                tail = lines.pop()
                for line in lines:
                    try:
                        event = json.loads(line)
                        if not isinstance(event, dict):
                            raise TypeError("journal entry is not an object")
                    except (ValueError, TypeError, RecursionError) as error:
                        watch_log(f"skipping journal line with no readable cursor or timestamp ({type(error).__name__})")
                    else:
                        records.append(event)
            if time.monotonic() >= next_record:
                while records:
                    event = records.popleft()
                    try:
                        record_event(config, event)
                    except sqlite3.Error as error:
                        records.append(event)
                        next_record = time.monotonic() + DB_RETRY_S
                        watch_log(f"database error on journal {journal_line_id(event)} "
                                  f"({type(error).__name__}); queued for retry")
                        break
                    except Exception as error:  # An isolated bad record must not replay on every unit restart.
                        watch_log(f"skipping journal {journal_line_id(event)} ({type(error).__name__})")
            if sending is not None:
                key, child = sending
                if (code := child.poll()) is not None:
                    if code in (124, 137, -9):
                        watch_log(f"delivery subprocess stopped for incident {key} (exit {code}); outbox state kept")
                    if once:
                        return code
                    # Cool down from completion too, so a long failed oldest attempt cannot starve newer ones.
                    last_attempt[key] = time.monotonic()
                    sending = None
            now = time.monotonic()
            if sending is None and now >= next_outbox_read:
                try:
                    rows = outstanding(config)
                except sqlite3.Error as error:
                    next_outbox_read = time.monotonic() + DB_RETRY_S
                    watch_log(f"outbox database error ({type(error).__name__}); will retry")
                else:
                    last_attempt = {key: last_attempt[key] for (key,) in rows if key in last_attempt}
                    # Oldest first among unattempted notices, then give retries their turns.
                    for (key,) in sorted(rows, key=lambda row: last_attempt.get(row[0], float("-inf"))):
                        if now - last_attempt.get(key, now - 30) < 20:
                            continue
                        last_attempt[key] = now
                        # The timer owns only this new notifier group, not any agent command or host.
                        try:
                            child = subprocess.Popen(
                                ["/usr/bin/timeout", "--kill-after=5s", f"{DELIVERY_TIMEOUT_S:g}s", *delivery, key],
                                stdin=subprocess.DEVNULL, start_new_session=True,
                            )
                        except OSError as error:
                            watch_log(f"could not start delivery for incident {key} ({type(error).__name__}); will retry")
                        else:
                            sending = key, child
                        break
                    if test_worker is not None and test_worker.poll() is not None and not rows and not records:
                        test_ended = test_ended or now
                        if now - test_ended >= 3:
                            raise RuntimeError("The disposable allocator exited without a recorded OOM kill")
            if time.monotonic() > next_prune:
                try:
                    prune(config)
                except sqlite3.Error as error:
                    next_prune = time.monotonic() + DB_RETRY_S
                    watch_log(f"prune database error ({type(error).__name__}); will retry")
                else:
                    next_prune = time.monotonic() + 3600
    finally:
        # Only the observer's journal subprocess; never a tool command or host.
        if reader.poll() is None:
            reader.terminate()
        reader.wait()


def watcher_commit() -> str | None:
    """The commit the running watcher's own /proc cmdline names (commit_from_cmdline), or None: it is not running, or
    it was started from a checkout rather than a published snapshot."""
    try:
        done = subprocess.run(["/usr/bin/systemctl", "show", WATCH, "--property=MainPID", "--value"],
                              capture_output=True, text=True, timeout=4)
    except (OSError, subprocess.SubprocessError):
        return None
    pid = (done.stdout or "").strip()
    if not pid.isdigit() or int(pid) <= 0:
        return None
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except OSError:
        return None
    return commit_from_cmdline([part for part in raw.decode("utf-8", "replace").split("\0") if part])


def shim_target(name: str = "bash") -> str | None:
    """What the installed shell alias points at, read from the link itself (a relative commits/‹commit›/ path), or None
    when it is missing or still a legacy unversioned memory_cap_exec.py copy."""
    try:
        return os.readlink(cap.INSTALL_DIR / name)
    except OSError:
        return None


def shim_commit() -> str | None:
    """The commit the installed shell aliases point at, parsed from that same relative target."""
    target = shim_target()
    return commit_from_cmdline([str(cap.INSTALL_DIR / target)]) if target else None


# @beacon[
#   id=oc-memory-cap@status,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Reports oc-memory-cap-watch.service state (systemctl is-active), watcher commit (/proc MainPID cmdline) vs shim commit (readlink), live cgroup memory budgets, and events.sqlite3 ?mode=ro notice counts (silently swallows sqlite3.Error: pass).,
# ]
def status(config: cap.Profile) -> int:
    info = subprocess.run(["/usr/bin/systemctl", "is-active", WATCH], capture_output=True, text=True, timeout=4)
    watcher = info.stdout.strip() or "unknown"
    print(f"Command memory cap watcher: {watcher} ({WATCH}).")
    running, installed = watcher_commit(), shim_commit()
    print("Command memory cap source: "
          + (f"watcher {running[:8]} (its /proc cmdline)" if running
             else "watcher names no commit (not running, or started from a checkout)")
          + " · "
          + (f"shim {installed[:8]} ({shim_target()})" if installed
             else "shim is no commit-addressed link (a legacy copy, or none)"))
    if running and installed and running != installed:
        print("  ⚠️ the running watcher and the installed shim are different commits.")
    try:
        shared = cap.CGROUP / config.parent.lstrip("/")
        values = tuple(int((shared / name).read_text().strip()) for name in cap.MEMORY_FILES)
    except (OSError, ValueError):
        values = ()
    print("Shared high / max / swap (GiB): " + (" / ".join(f"{value / cap.GIB:g}" for value in values)
                                               if values else "unavailable"))
    sessions = []
    if values:
        for leaf in sorted(shared.glob(f"{config.slice}-*.slice")):
            try:
                budget = tuple(int((leaf / name).read_text().strip()) for name in cap.MEMORY_FILES)
                sessions.append((leaf.name, budget))
            except (OSError, ValueError):
                pass  # a completed scope may disappear between list and read
    for name, budget in sessions:
        print(f"  {name}: " + " / ".join(f"{value / cap.GIB:g}" for value in budget) + " GiB")
    if not sessions:
        print("No command scopes active at this read.")
    outstanding = 0
    try:
        uri = (config.state / "events.sqlite3").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            for state, count in db.execute("SELECT state, count(*) FROM notices GROUP BY state ORDER BY state"):
                print(f"  {state} OOM notices: {count}")
                outstanding += count if state != "admitted" else 0
            for key, receipt in db.execute("SELECT id, receipt FROM notices WHERE state = 'sending'"):
                detail = json.loads(receipt or "{}")
                print(f"  Unconfirmed incident {key} · {detail.get('conversation', 'unknown recipient')} · "
                      f"message {detail.get('message_id', 'unknown')} (do not resend blindly).")
    except sqlite3.Error:
        pass
    return int(watcher != "active" or values != config.shared or outstanding > 0 or
               any(budget != config.session for _, budget in sessions))


def load_lab(path: Path) -> cap.Profile:
    data = json.loads(path.read_text())
    return cap.Profile(Path(data["state"]), data["slice"], tuple(data["session"]), tuple(data["shared"]), True)


ALLOCATOR = """
chunks = []
for i in range(40):
    chunk = bytearray(32 * 1024 * 1024)
    for j in range(0, len(chunk), 4096):
        chunk[j] = 1
    chunks.append(chunk)
"""


@contextmanager
def lab(root: Path):
    """Exactly one throwaway namespace, a 1 GiB session max, no swap and no production units."""
    root.mkdir(parents=True, exist_ok=True)
    name = "ocmemtest_" + uuid.uuid4().hex[:12]
    shared = (2 * cap.GIB, 2 * cap.GIB, 0)
    # Test the kill, not minutes of reclaim throttling before it. Production still has distinct settings.
    session = (cap.GIB, cap.GIB, 0)
    config = cap.Profile(root / "state", name, session, shared, True)
    spec = root / "memory-cap-test.json"
    spec.write_text(json.dumps({"state": str(config.state), "slice": name, "session": session, "shared": shared}))
    shim = root / "memory_cap_exec.py"
    shutil.copyfile(HERE / shim.name, shim)
    shim.chmod(0o755)
    for alias in cap.ALIASES:
        (root / alias).symlink_to(shim.name)
    cap.initialize(config)
    units = Path("/run/systemd/system")
    shared_file = units / f"{name}.slice"
    drop = units / f"{name}-.slice.d/50-test-memory.conf"
    try:
        for path, header, limits in ((shared_file, "", shared),
                                     (drop, "[Unit]\nStopWhenUnneeded=yes\n\n", session)):
            source = root / path.name
            source.write_text(header + "[Slice]\nMemoryAccounting=yes\n" +
                              "\n".join(f"{key}={value}" for key, value in
                                        zip(("MemoryHigh", "MemoryMax", "MemorySwapMax"), limits)) + "\n")
            sudo("/usr/bin/install", "-D", "-m", "0644", str(source), str(path))
        sudo("/usr/bin/systemctl", "daemon-reload")
        yield config, spec
    finally:
        if shared_file.exists():
            sudo("/usr/bin/systemctl", "stop", shared_file.name)
        if drop.exists():
            sudo("/usr/bin/unlink", str(drop))
        if drop.parent.is_dir():
            sudo("/usr/bin/rmdir", str(drop.parent))
        if shared_file.exists():
            sudo("/usr/bin/unlink", str(shared_file))
        sudo("/usr/bin/systemctl", "daemon-reload")


# @beacon[
#   id=oc-memory-cap@test_notice,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Operator probe in a disposable namespace: trigger the existing OOM watcher and one labelled Mail notice, then observe Room admission for at most 30 seconds without resending. The watcher's once-mode child exit semantics remain unchanged.,
# ]
def test_notice(scratch: Path) -> int:
    """Use only when the Manager expects the live test item."""
    with tempfile.TemporaryDirectory(prefix="command-cap-test-", dir=scratch) as folder:
        with lab(Path(folder)) as (config, spec):
            command = f"exec /usr/bin/python3 -c {shlex.quote(ALLOCATOR)}"
            env = {**os.environ, cap.REAL_SHELL: "/bin/bash", "OPENCODE_SESSION_ID": "ses_memorycaptest"}
            env.pop(cap.CLAUDE_ID, None)
            worker = subprocess.Popen([str(spec.parent / "bash"), "-c", command], env=env)
            try:
                route = ["/bin/bash", str(launcher()), "memory_cap", "--lab", str(spec), "--deliver"]
                result = watch(config, route, once=True, test_worker=worker)
                if result not in (0, 1):
                    return result
                deadline = time.monotonic() + 30
                while True:
                    with closing(cap.connection(config)) as db:
                        notice = db.execute("SELECT id, state, receipt FROM notices ORDER BY at DESC LIMIT 1").fetchone()
                    if notice is None:
                        raise RuntimeError("No Mail notice was recorded for the test")
                    key, phase, raw = notice
                    if phase == "admitted":
                        print(f"Disposable test notice accepted: {raw}")
                        return 0
                    if phase != "sending" or time.monotonic() >= deadline:
                        raise RuntimeError("The test notice has no delivered Mail receipt")
                    reconcile_dispatch(config, key, json.loads(raw))
                    time.sleep(0.25)
            finally:
                worker.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--install", action="store_true")
    actions.add_argument("--status", action="store_true")
    actions.add_argument("--watch", action="store_true", help=argparse.SUPPRESS)
    actions.add_argument("--deliver", metavar="ID", help=argparse.SUPPRESS)
    actions.add_argument("--test-notice", type=Path, metavar="SCRATCH_DIRECTORY")
    parser.add_argument("--lab", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        config = load_lab(args.lab) if args.lab else cap.profile()
        if args.install:
            return install()
        if args.test_notice:
            return test_notice(args.test_notice.resolve())
        if args.watch:
            call = ["/bin/bash", str(launcher()), "memory_cap"]
            if args.lab:
                call += ["--lab", str(args.lab)]
            return watch(config, [*call, "--deliver"])
        if args.deliver:
            return asyncio.run(deliver(config, args.deliver))
        return status(config)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Command memory cap: {error}.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
