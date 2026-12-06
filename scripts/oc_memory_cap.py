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


HERE = Path(__file__).resolve().parent
LAUNCHER = HERE / "oc.sh"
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


# @beacon[
#   id=oc-memory-cap@install,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Install the shared system slice, automatic session slice defaults, unprivileged shell entry points and journal watcher. Reuses existing passwordless sudo for the systemd migration; it does not restart an engine process.,
# ]
def install() -> int:
    """Install as the setup user, using sudo only for owned unit files and the root-installed shim."""
    if os.geteuid() == 0:
        raise ValueError("Run the installer as the Engine Room user, not as root.")
    user = pwd.getpwuid(os.getuid())
    config = cap.profile()
    cap.initialize(config)
    unit_names = (f"{cap.TOOLS}.slice", DROP_IN, WATCH)
    sudo("/usr/bin/install", "-d", "-m", "0755", str(cap.INSTALL_DIR), str((UNITS / DROP_IN).parent))
    with tempfile.TemporaryDirectory(prefix="install-", dir=config.state) as folder:
        work = Path(folder)
        shim = HERE / "memory_cap_exec.py"
        install_file(shim, cap.INSTALL_DIR / shim.name, "0755", work)
        for name in cap.ALIASES:
            link = cap.INSTALL_DIR / name
            if not link.is_symlink() or os.readlink(link) != shim.name:
                sudo("/usr/bin/ln", "-sfnT", shim.name, str(link))
        changed = False
        for name in unit_names:
            source = HERE / "systemd" / name
            if name == WATCH:
                text = (source.read_text().replace("@USER@", user.pw_name)
                        .replace("@OC_SH@", unit_escape(str(LAUNCHER)))
                        .replace("@HOME@", unit_escape(user.pw_dir)))
                source = work / name
                source.write_text(text)
            changed |= install_file(source, UNITS / name, "0644", work)
    if changed:
        sudo("/usr/bin/systemctl", "daemon-reload")
    sudo("/usr/bin/systemctl", "enable", "--now", f"{cap.TOOLS}.slice", WATCH)
    return status(config)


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
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Decode and attribute one journal OOM event through event_command, then persist it by exact command scope. Leave database failures to the watcher's retry queue and bad events to its per-line isolation.,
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


def reconcile_dispatch(config: cap.Profile, key: str, dispatch: dict) -> int:
    """Look for the pinned native receipt after a lost reply, without sending a second input."""
    session, mid = dispatch["conversation"], dispatch["message_id"]
    if dispatch["backend"] == "claude":
        import oc_backend
        host = oc_backend.connect(require_seats=False, wait=False)
        receipt = host.call("receipt", execution_id=session, message_uuid=mid, wait=False)
        if not receipt or receipt.get("status") in ("uncertain", "cancelled"):
            return 1
        detail = "Claude host retained the exact message receipt"
    else:
        from oc_common import confirm_prompt
        state, detail = confirm_prompt(session, mid)
        if state == "missing":
            return 1
    if number := dispatch.get("inbox_item"):
        import oc_inbox_agent
        item = (oc_inbox_agent.load().get("items") or {}).get(str(number))
        if item and item.get("state") == "sending":
            oc_inbox_agent.arrived(number, message_id=mid, conversation=session)
    transition(config, key, "admitted", {**dispatch, "detail": detail})
    print(f"Reconciled memory alert {key} by exact receipt {mid}.")
    return 0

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
#   slice_labels=opc-basic,opc-allocator-agent,
#   kind=ast,
#   comment=Deliver one retained OOM alert through the normal Manager on duty steer, inbox when covering. Durable dispatch and admission witnesses distinguish waiting, uncertain and accepted messages without blindly resending.,
# ]
async def deliver(config: cap.Profile, key: str) -> int:
    """Use the same --manager --asks routing and admission hook as the daily archive."""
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
    args.on_dispatch = lambda info: transition(config, key, "sending", info)
    args.on_delivered = lambda info: transition(config, key, "admitted", info)
    return await oc_steer.run_manager(args, notice_text(key, at, record, attribution), args.manager, who=who, state=state)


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
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Runs the long-lived OOM journal watcher outside tool scopes with code imported from the checkout at service start. Skips malformed records, retains database failures for retry and drains the durable outbox through a bounded notifier; merging new checkout files does not reload the watcher.,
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


def status(config: cap.Profile) -> int:
    info = subprocess.run(["/usr/bin/systemctl", "is-active", WATCH], capture_output=True, text=True, timeout=4)
    watcher = info.stdout.strip() or "unknown"
    print(f"Command memory cap watcher: {watcher} ({WATCH}).")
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
#   comment=Operator end-to-end probe in a separate disposable 1 GiB namespace. One bounded allocator triggers the same watcher and sends one clearly labelled test notice through the real Manager on duty route.,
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
                route = ["/bin/bash", str(LAUNCHER), "memory_cap", "--lab", str(spec), "--deliver"]
                result = watch(config, route, once=True, test_worker=worker)
                if result:
                    return result
                with closing(cap.connection(config)) as db:
                    receipt = db.execute("SELECT receipt FROM notices WHERE state = 'admitted'").fetchone()
                if receipt is None:
                    raise RuntimeError("No exact native admission was recorded for the test notice")
                print(f"Disposable test notice accepted: {receipt[0]}")
                return 0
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
            call = ["/bin/bash", str(LAUNCHER), "memory_cap"]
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
