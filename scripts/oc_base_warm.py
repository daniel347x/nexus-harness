"""Owned native Claude fork bases: a 50-minute cache read, never blanket session warming.

The one-time OpenCode park remains oc_pack.warm; OpenCode's recurring warmer stays off.
This sender uses the existing native owner, idle-only Send, quota admission and exact receipts.
It never starts/resumes a native process, changes a program record or decides a program's work.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import subprocess
import time
import uuid

import oc_backend
import oc_claude

INTERVAL = 50 * 60
MAX_AGE = 8 * 60 * 60
PROMPT = (
    "This is a cache maintenance request for this fork base, not a worker return or a new job. "
    "Do not continue any previous task, read or write any record, use tools, start work or change a wait. "
    "Reply with exactly: OK"
)
UNIT = "oc-base-warm"


def state_root():
    return Path(os.environ.get("OC_BASE_WARM_DIR", str(
        Path.home() / ".local/state/opencode-companion/base-warm")))


def _key(eid):
    raw = eid.removeprefix("cc-")
    if str(uuid.UUID(raw)) != raw:
        raise ValueError("A full native Claude session id is required.")
    return raw


def _read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"Expected an object in {path}.")
    return data


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + str(uuid.uuid4()) + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as target:
            os.chmod(temporary, 0o600)
            json.dump(data, target, ensure_ascii=False, indent=2)
            target.write("\n")
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _locked(root, key, *, blocking=True):
    root.mkdir(parents=True, exist_ok=True)
    with (root / (key + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _call_time(record):
    value = (record.get("last_completed_model_call") or {}).get("measured_at")
    return float(value) if type(value) in (int, float) and math.isfinite(value) else 0.0


def _input(record):
    from claude_headless.context import input_tokens
    return input_tokens((record.get("last_completed_model_call") or {}).get("usage")) or 0


# @beacon[
#   id=oc-base-warm@arm,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Retain one explicitly intended native fork base with its owner, host, program and maximum age. Real fork use renews the eight-hour horizon; timer pings never do. An explicit release stays off until an explicit arm, with no program-record write or process start.,
# ]
def arm(eid, *, host, program=None, owner=None, fork=None, root=None, now=None,
        max_age=MAX_AGE, automatic=False):
    """Register a future fork source, not every finished worker. No model call or timer installation."""
    root = state_root() if root is None else Path(root)
    now = time.time() if now is None else now
    if type(max_age) not in (int, float) or not math.isfinite(max_age) or max_age <= 0:
        raise ValueError("Maximum age must be a positive number of seconds.")
    key = _key(eid)
    with _locked(root, key):
        path = root / (key + ".json")
        old = _read(path)
        if automatic and old.get("reason") == "released by owner":
            return old
        if automatic and old.get("max_age"):
            max_age = old["max_age"]
        forks = list(old.get("forks") or [])
        if fork and fork not in forks:
            forks.append(fork)
        row = {**old, "base": "cc-" + key, "socket": str(host.socket_path),
               "program": program or old.get("program"), "owner": owner or old.get("owner"),
               "active": True, "reason": "retained for future forks", "used_at": now,
               "expires_at": now + max_age, "max_age": max_age, "interval": INTERVAL, "forks": forks}
        # Registration is not proof of a cache hit. First actual call evidence replaces this initial clock.
        row.setdefault("registered_at", now)
        _write(path, row)
        return row


# @beacon[
#   id=oc-base-warm@register_start,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The existing native start owner's optional enrollment hook after an acknowledged start: a new pre-pass or the source of a seat or Conductor fork, never every worker or a Manager. Only the explicitly installed host is enrolled; failures warn without failing the real job.,
# ]
def register_start(host, eid, *, fork_from=None, labels=None, program=None, owner=None, out=print):
    """Connect oc_claude.start to the one owned-base timer, only after explicit installation."""
    labels = labels or {}
    if not labels.get("pre_pass") and (not fork_from or labels.get("fork_source") == "manager"):
        return
    try:
        config = _read(state_root() / "config.json")
        if not config.get("enabled") or config.get("socket") != str(host.socket_path):
            return
        row = arm(fork_from or eid, host=host, program=program, owner=owner,
                  fork=eid if fork_from else None, automatic=True)
        if row.get("active"):
            out(f"♨️ fork base retained: {row['base']} · every 50 min · "
                "release with oc.sh base_warm release " + row["base"])
    except Exception as error:
        out(f"⚠️ fork base warmth was not armed: {error}")


# @beacon[
#   id=oc-base-warm@release,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The owner's durable off for one retained base: preserve receipts, send nothing and keep automatic enrollment from undoing the release. An explicit arm is the only re-entry.,
# ]
def release(eid, *, root=None, now=None):
    """Owner release is local and durable, not deletion or a message to the base."""
    root = state_root() if root is None else Path(root)
    key = _key(eid)
    with _locked(root, key):
        path = root / (key + ".json")
        row = {**_read(path), "base": "cc-" + key, "active": False, "reason": "released by owner",
               "stopped_at": time.time() if now is None else now}
        _write(path, row)
        return row


def program_stop(program):
    """Read the existing card and seal owners; never rewrite or migrate their records."""
    if not program:
        return None
    from program_cards import ProgramCards, core_of
    from oc_seal_ledger import read
    if core_of(program) in read():
        return "program is sealed"
    card = ProgramCards().load(program) or {}
    resumed = card.get("resumed_at") or 0
    result = card.get("result") or {}
    if result.get("state") in ("done", "halted") and (result.get("at") or 0) >= resumed:
        return "program is " + result["state"]
    seen = card.get("state_seen") or {}
    if seen.get("value") in ("done", "halted") and (seen.get("at") or 0) >= resumed:
        return "program is " + seen["value"]
    return None


def _same_prefix_route(base, fork):
    from claude_headless.controls import compare_model
    a, b = base.get("account") or {}, fork.get("account") or {}
    route_a, route_b = base.get("credential_binding") or {}, fork.get("credential_binding") or {}
    return (a.get("identity") and a.get("identity") == b.get("identity")
            and route_a.get("mode") in ("stored_oauth", "annual_oauth")
            and route_a.get("mode") == route_b.get("mode")
            and compare_model(base.get("actual_model") or base.get("requested_model"),
                              fork.get("actual_model") or fork.get("requested_model")) == "match")


def _recent_read(row, record, host, now):
    """A real base call or a same-route fork covering its prefix makes another ping unnecessary."""
    latest = max(_call_time(record), row.get("cache_at") or 0)
    keep = []
    for eid in row.get("forks") or []:
        child = host.call("state", execution_id=eid, wait=False)
        at = _call_time(child)
        if _same_prefix_route(record, child) and _input(record) > 0:
            read = ((child.get("last_completed_model_call") or {}).get("usage") or {}).get("cache_read_input_tokens")
            if type(read) in (int, float) and read >= .95 * _input(record) and at <= now:
                latest = max(latest, at)
        if at >= now - 3600 or child.get("primary_turn_open") or child.get("pending_message_uuids"):
            keep.append(eid)
    row["forks"] = keep
    if latest:
        row["cache_at"] = latest
    return latest or row["registered_at"]


# @beacon[
#   id=oc-base-warm@tick_one,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=One deterministic due check under the base lock: stop on release, program stop or age; reuse actual cache reads and the shared capture_fork_account decision, including relabels and routes; send the tiny prompt only on the same live idle owner through existing quota and idle-only Send. Persisted UUIDs are query-only after uncertainty; a cold maintenance write stops pings.,
# ]
def tick_one(eid, *, root=None, now=None, host=None, stopped=program_stop, out=print):
    """At most one tiny input. Never resume a process or turn an observation gap into a replay."""
    root = state_root() if root is None else Path(root)
    now = time.time() if now is None else now
    key = _key(eid)
    with _locked(root, key, blocking=False) as acquired:
        if not acquired:
            return {"base": eid, "reason": "another check owns this base"}
        path = root / (key + ".json")
        row = _read(path)
        if not row.get("active"):
            return row

        def save(reason, *, stop=False):
            row["reason"] = reason
            row["checked_at"] = now
            if stop:
                row.update(active=False, stopped_at=now)
            _write(path, row)
            return row

        if now >= row["expires_at"]:
            return save("maximum age reached", stop=True)
        try:
            if reason := stopped(row.get("program")):
                return save(reason, stop=True)
            host = host or oc_backend.connect(row["socket"], wait=False)
            if not oc_claude.host_sends_only_if_idle(host):
                return save("host needs idle-only Send support")
            record = host.call("state", execution_id=row["base"], wait=False)
            if record.get("archived") or record.get("owner") == "gone":
                return save("base has ended or was archived", stop=True)
            if record.get("pending_recovery") or record.get("quota_halt"):
                return save("base has recovery or quota attention", stop=True)
            pending = row.get("pending")
            if pending:
                receipt = host.call("receipt", execution_id=row["base"], message_uuid=pending["message_uuid"], wait=False)
                if not receipt:
                    return save("ping outcome is unknown; nothing repeated")
                if receipt.get("status") in ("uncertain", "withheld"):
                    return save("ping delivery needs attention; nothing repeated", stop=True)
                if not receipt.get("completed"):
                    return save("ping is still being answered")
                call = record.get("last_completed_model_call") or {}
                if _call_time(record) >= pending["at"]:
                    usage = call.get("usage") or {}
                    row["last_ping"] = {**pending, "completed_at": _call_time(record), "usage": usage}
                    if (usage.get("cache_creation_input_tokens") or 0) > (usage.get("cache_read_input_tokens") or 0):
                        return save("maintenance call started cold; further pings stopped", stop=True)
                row.pop("pending")
            last_read = _recent_read(row, record, host, now)
            if now - last_read < row["interval"]:
                return save("cache read is recent")
            if (record.get("owner") != "host" or record.get("state") != "ready"
                    or record.get("primary_turn_open") is not False
                    or record.get("pending_message_uuids") or record.get("native_wake_pending")
                    or record.get("native_retry_active") or record.get("setting_control_pending")
                    or record.get("settings_mismatch")):
                return save("base is not idle and ready; nothing sent")
            # The fork's one rule also owns relabels, usable credential routes and the Conductor exception.
            from claude_headless.accounts import capture_fork_account
            _, decision = capture_fork_account(
                record, record.get("actual_model") or (record.get("controls_effective") or {}).get("model")
                or record.get("requested_model"), for_launch=True)
            if decision.get("source") != "parent":
                return save("parent affinity is unavailable; nothing sent: " + decision.get("reason", "unknown"))
            oc_claude.quota_guard(host, role=record.get("role"), exclude=row["base"], out=out,
                                  account=record.get("account"), credential_binding=record.get("credential_binding"))
            pending = {"message_uuid": str(uuid.uuid4()), "at": now, "generation": record["generation"]}
            row["pending"] = pending
            save("ping intent saved")
            try:
                receipt = oc_claude.deliver(
                    host, row["base"], record["generation"], PROMPT, budget=0, only_if_idle=True,
                    message_uuid=pending["message_uuid"], out=out,
                    stamp={"v": 1, "kind": "notice", "sender": UNIT, "sender_kind": "script"})
            except oc_backend.SeatBusy:
                row.pop("pending")
                return save("base became busy; nothing sent")
            except oc_backend.SeatError as error:
                # The UUID stays pending even if this caller cannot confirm the result.
                return save(f"ping needs receipt reconciliation: {error}")
            row["pending"]["accepted"] = bool(receipt.get("durable") or receipt.get("acknowledged"))
            return save("cache maintenance input accepted")
        except Exception as error:
            return save(f"warmth observation unavailable: {error}")


def tick(*, root=None, now=None, out=print):
    root = state_root() if root is None else Path(root)
    if not _read(root / "config.json").get("enabled"):
        return []
    rows = []
    for path in sorted(root.glob("*.json")):
        if path.name == "config.json":
            continue
        row = tick_one("cc-" + path.stem, root=root, now=now, out=out)
        rows.append(row)
        if row:
            out(f"{row['base']} · {row.get('reason', 'not armed')}")
    return rows


# @beacon[
#   id=oc-base-warm@install,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Explicitly commission one user timer for owned native fork bases, or turn it off without deleting its records. The timer checks each minute, does no model scheduling by inference and enrolls no old sessions; OpenCode warming and all native process owners remain unchanged.,
# ]
def install(*, root=None, socket_path=None, enabled=True, run=subprocess.run, unit_dir=None):
    """New user timer only; no host, OpenCode or proxy restart, and no inventory or old-program migration."""
    root = state_root() if root is None else Path(root)
    socket_path = str(socket_path or oc_backend.host_socket())
    unit_dir = Path.home() / ".config/systemd/user" if unit_dir is None else Path(unit_dir)
    unit_dir.mkdir(parents=True, exist_ok=True)
    if enabled:
        launcher = Path(__file__).resolve().with_name("oc.sh")
        service = (
            "[Unit]\nDescription=Keep explicitly retained Claude fork bases warm\n\n[Service]\nType=oneshot\n"
            f"ExecStart=/bin/bash {json.dumps(str(launcher))} base_warm --root {json.dumps(str(root))} tick\n"
            "TimeoutStartSec=240\n"
        )
        timer = (
            "[Unit]\nDescription=Check retained Claude fork bases once a minute\n\n"
            "[Timer]\nOnBootSec=60\nOnUnitActiveSec=60\nAccuracySec=5\n\n[Install]\nWantedBy=timers.target\n"
        )
        (unit_dir / (UNIT + ".service")).write_text(service, encoding="utf-8")
        (unit_dir / (UNIT + ".timer")).write_text(timer, encoding="utf-8")
        _write(root / "config.json", {"enabled": True, "socket": socket_path})
        run(["systemctl", "--user", "daemon-reload"], check=True, timeout=20)
        run(["systemctl", "--user", "enable", "--now", UNIT + ".timer"], check=True, timeout=20)
    else:
        _write(root / "config.json", {"enabled": False, "socket": socket_path})
        run(["systemctl", "--user", "disable", "--now", UNIT + ".timer"], check=True, timeout=20)


# @beacon[
#   id=oc-base-warm@main,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The owned native fork-base controls: explicitly install or disable the minute timer, arm or release one source, inspect local receipts or run a due check. Installation enrolls no old sessions and never enables OpenCode warming.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=state_root(), help="Local owned-base state directory.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("install", help="Enable the native owned-base timer; no existing base is enrolled.")
    sub.add_parser("off", help="Disable the timer without deleting its state.")
    add = sub.add_parser("arm", help="Explicitly retain one native base for future forks.")
    add.add_argument("base")
    add.add_argument("--program")
    add.add_argument("--owner")
    add.add_argument("--max-age", type=float, default=MAX_AGE, help="Seconds before explicit re-arming is needed; default 28800.")
    remove = sub.add_parser("release", help="Stop one base; automatic starts do not undo an owner release.")
    remove.add_argument("base")
    sub.add_parser("status", help="Read local retention and ping receipts; make no model calls.")
    sub.add_parser("tick", help="Run one deterministic due check, normally from the timer.")
    args = parser.parse_args(argv)
    if args.command in ("install", "off"):
        install(root=args.root, enabled=args.command == "install")
        print("Native fork base timer " + ("enabled." if args.command == "install" else "disabled."))
    elif args.command == "arm":
        host = oc_backend.connect(wait=False)
        eid = oc_backend.resolve_claude_id(args.base, host)
        record = host.call("state", execution_id=eid, wait=False)
        print(json.dumps(arm(eid, host=host, program=args.program or record.get("program"),
                             owner=args.owner or record.get("owning_conductor"), root=args.root,
                             max_age=args.max_age), indent=2))
    elif args.command == "release":
        print(json.dumps(release(args.base, root=args.root), indent=2))
    elif args.command == "status":
        print(json.dumps([_read(path) for path in sorted(args.root.glob("*.json"))], indent=2))
    else:
        tick(root=args.root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
