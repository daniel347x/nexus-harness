#!/usr/bin/env python3
"""Measure one operator-started Neon seat without changing production behavior.

Launch and resume through the ordinary launcher, in separate background calls:

    bash /absolute/companion/scripts/oc.sh seat quick --agent quick-neon-xhigh \
        --socket '[ap:FIRST]' --program '[ap:PROGRAM]' --no-map --no-wait \
        > /absolute/scratch/launch.log 2>&1
    bash /absolute/companion/scripts/oc.sh seat resume agy-UUID \
        --socket '[ap:SECOND]' --no-wait

Start this observer before launch, with --launch-log pointing at that new log.
It discovers only IDs printed in that log or explicitly passed with --session.
The observer reads /proc, the exact execution's SQLite rows in mode=ro, retained
ACP frame metadata, directory sizes, and our existing state/info/health commands.
It never reads native credentials, sends model inputs, or signals a process.
The separate close command makes exactly one call to the host's existing bounded
Antigravity close operation. Use it only for a seat this probe started.

Example (all output belongs outside Git):

    python3 scripts/lifecycle_probes/neon_probe.py watch --output /absolute/scratch \
        --launcher /absolute/companion/scripts/oc.sh \
        --launch-log /absolute/scratch/launch.log --duration 1500
    python3 scripts/lifecycle_probes/neon_probe.py mark --output /absolute/scratch \
        --label 'First turn idle'
    python3 scripts/lifecycle_probes/neon_probe.py close --output /absolute/scratch \
        --session agy-UUID

Local samples default to five seconds; host reads default to thirty seconds.
Each host sample refreshes the resident source and process identity, so a host
replacement cannot leave descriptor measurements attached to an earlier PID.
Write the output directory's stop file to end watch naturally. Raw observations
are measurements, not test-suite receipts. Global health deltas include every
client on the shared host and cannot by themselves attribute calls to this seat.

Prepared first-frontier measurements, run only after the Conductor releases the
hold, reopens Neon and clears L3's roughly fifteen-minute scenario:

    python3 scripts/lifecycle_probes/neon_probe.py measure --assert L3 \
        --output /absolute/scratch/L3 --program '[ap:PROGRAM]' --duration 1800
    python3 scripts/lifecycle_probes/neon_probe.py measure --assert L4 \
        --output /absolute/scratch/L4 --program '[ap:PROGRAM]' --duration 300

Each command preallocates and records its own execution ID, uses the existing
host launch/send/resume/close ABI, and writes verdict.json even on failure. No
existing session is accepted as an assertion target. L3 reads changes rather
than state during its two inputs and background completion, then makes one final
state comparison before close/resume/close. L4 uses the Conductor's corrected
fixture: two sleep-90 turns on one owned seat, one sixty-second window with zero
waiters and one with three. The idle finding is source-derived: ordinary waiters
exit immediately on done, so idle waiters have no sustained polling cost.
Shared host counters cannot isolate a state read's core CPU time. Rev 1.1 makes
L3 a measurement with two valid outcomes: boundary evidence suffices, or named
differences require an observer or narrower rule. Only inability to decide is a
measurement failure; process release still has its own pass/fail checks. Each
Stop's fullyIdle is retained beside native task text, and process censuses use
both private environment bindings and ancestry.
The Conductor's live clarification gives each L3 turn up to ten minutes and
samples descriptors immediately, thirty seconds and two minutes after each
close. This is observation time, not a deadline imposed on native work.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import time
import uuid


SCRIPTS = Path(__file__).resolve().parents[1]
STATE = Path.home() / ".local/state/opencode-companion/claude-headless"
SESSION_RE = re.compile(r"\bagy-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b")
PRIVATE_KEYS = {"binding", "system_prompt", "authorization", "bearer", "password"}
RECORD_KEYS = (
    "execution_id", "host_uuid", "native_session_id", "generation", "pid",
    "process_witness", "owner", "owner_evidence", "state", "transport",
    "setup_complete", "durability", "choices", "own_turn", "tasks", "fully_idle",
    "wake_pending", "active_response", "pending_inputs", "native_retry_active",
    "protocol_unknown_reason", "terminal_error", "last_input_uuid", "last_input_at",
    "created_at", "exited_at", "exit_code", "exit_code_unknown", "close_requested_at",
    "close_timed_out", "run_dir", "last_hook_reference", "acp_offsets",
    "binary_version", "mcp_preload", "start_failure",
    "context_binding_hash",
)


def utc(epoch: float | None = None) -> str:
    return dt.datetime.fromtimestamp(
        time.time() if epoch is None else epoch, dt.timezone.utc
    ).isoformat()


def redacted(value):
    if isinstance(value, dict):
        return {
            key: (
                "<private value omitted>"
                if key.lower() in PRIVATE_KEYS or key.lower().endswith("_binding")
                else redacted(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redacted(item) for item in value]
    return value


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(redacted(value), ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def native_call(method: str, **params):
    # Reuse the existing framed host client, not a second IPC implementation.
    sys.path.insert(0, str(SCRIPTS))
    from claude_headless.client import Client

    host_socket = os.environ.get("OC_CLAUDE_HOST_SOCKET")
    client = Client(host_socket) if host_socket else Client()
    return client.call(method, deadline=time.monotonic() + 120, **params)


def command(argv: list[str], timeout: float = 120) -> dict:
    started = time.time()
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                                stdin=subprocess.DEVNULL)
        answer = {"argv": argv, "started_at": utc(started), "ended_at": utc(),
                  "seconds": time.time() - started, "exit_code": result.returncode,
                  "stderr": result.stderr}
        try:
            answer["json"] = redacted(json.loads(result.stdout))
        except ValueError:
            answer["stdout"] = result.stdout
        return answer
    except subprocess.TimeoutExpired:
        # Only this read-only observer subprocess is ended by subprocess.run.
        return {"argv": argv, "started_at": utc(started), "ended_at": utc(),
                "seconds": time.time() - started, "error": "Observer command timed out"}


def process_table() -> dict[int, dict]:
    ticks = os.sysconf("SC_CLK_TCK")
    boot = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                if line.startswith("btime "))
    result = {}
    for leaf in Path("/proc").iterdir():
        if not leaf.name.isdigit():
            continue
        try:
            raw = (leaf / "stat").read_text()
            fields = raw[raw.rfind(")") + 2:].split()
            argv = (leaf / "cmdline").read_bytes().replace(b"\0", b" ").decode(
                "utf-8", errors="replace").strip()
            start_ticks = int(fields[19])
            result[int(leaf.name)] = {
                "pid": int(leaf.name), "ppid": int(fields[1]), "state": fields[0],
                "threads": int(fields[17]), "start_ticks": start_ticks,
                "started_at": utc(boot + start_ticks / ticks), "cmdline": argv,
                "rss_kib": int(fields[21]) * os.sysconf("SC_PAGE_SIZE") // 1024,
            }
        except (OSError, ValueError, IndexError):
            continue
    return result


def process_detail(row: dict, run_dirs: list[str], *, host: bool = False) -> dict:
    answer = dict(row)
    root = Path("/proc") / str(row["pid"])
    try:
        rollup = (root / "smaps_rollup").read_text()
        answer["pss_kib"] = int(re.search(r"^Pss:\s+(\d+)", rollup, re.M)[1])
    except (OSError, TypeError):
        answer["pss_kib"] = None
    try:
        descriptors = list((root / "fd").iterdir())
        answer["fd_count"] = len(descriptors)
        retained = []
        sockets = []
        for descriptor in descriptors:
            try:
                target = os.readlink(descriptor)
                if target.startswith("socket:["):
                    sockets.append(target[8:-1])
                if not host or any(folder in target for folder in run_dirs):
                    retained.append({"fd": int(descriptor.name), "target": target})
            except OSError:
                continue
        answer["fds"] = retained
        answer["socket_inodes"] = sockets
    except OSError as error:
        answer["fd_error"] = type(error).__name__
    return answer


def socket_rows(inodes: set[str]) -> dict:
    answer = {}
    for name in ("unix", "tcp", "tcp6", "udp", "udp6"):
        try:
            lines = (Path("/proc/net") / name).read_text().splitlines()
            index = 6 if name == "unix" else 9
            answer[name] = [line for line in lines[1:]
                            if len(line.split()) > index and line.split()[index] in inodes]
        except OSError as error:
            answer[name] = {"error": type(error).__name__}
    return answer


def tree_sizes(path: Path) -> dict:
    answer = {"path": str(path), "exists": path.exists(), "bytes": 0, "blocks_bytes": 0,
              "files": 0, "fifos": 0, "sockets": 0, "symlinks": 0, "entries": []}
    if not path.is_dir():
        return answer
    for folder, _, names in os.walk(path, followlinks=False):
        for name in names:
            item = Path(folder) / name
            try:
                status = item.lstat()
            except OSError:
                continue
            kind = ("file" if stat.S_ISREG(status.st_mode) else
                    "fifo" if stat.S_ISFIFO(status.st_mode) else
                    "socket" if stat.S_ISSOCK(status.st_mode) else
                    "symlink" if stat.S_ISLNK(status.st_mode) else "other")
            if kind == "file":
                answer["bytes"] += status.st_size
                answer["blocks_bytes"] += status.st_blocks * 512
                answer["files"] += 1
            elif kind == "fifo":
                answer["fifos"] += 1
            elif kind == "socket":
                answer["sockets"] += 1
            elif kind == "symlink":
                answer["symlinks"] += 1
            answer["entries"].append({"path": str(item.relative_to(path)),
                                      "kind": kind, "bytes": status.st_size})
    return answer


def _agy_control():
    """The typed control-table codec, imported once from the companion scripts."""
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    from claude_headless import agy_control
    return agy_control


def typed_row(kind: str, row) -> dict:
    """One typed Neon control row rehydrated through its codec; no legacy body-table fallback."""
    return _agy_control().decode(kind, row) if row is not None else {}


class TypedStore:
    """The one Store read the verified native conversation projection needs, on a read-only connection."""

    def __init__(self, path):
        self.path = Path(path)

    def agy_get(self, kind, host_uuid, key=''):
        table, where, args = _agy_control().location(kind, host_uuid, key)
        with sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=2) as db:
            return typed_row(kind, db.execute(f"SELECT * FROM {table} WHERE {where}", args).fetchone())


def native_entries(execution_id: str, record: dict | None) -> list[dict]:
    """Committed native conversation entries from the verified on-disk transcript reader.

    The dead stored ``native`` rows no longer exist; the shared adapter projects the same
    per-generation entries (task text, settlements and completions) from the source row's
    verified prefix, and answers nothing when that evidence is unreadable.
    """
    if not record:
        return []
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    from claude_headless.agy_context import native_entries_range
    try:
        return native_entries_range(TypedStore(STATE / "host.sqlite3"), record)
    except (OSError, ValueError, sqlite3.Error, KeyError):
        return []


def execution_rows(session: str) -> tuple[dict, dict]:
    host_uuid = session[4:]
    with sqlite3.connect(f"file:{STATE / 'host.sqlite3'}?mode=ro", uri=True,
                         timeout=2) as db:
        row = db.execute(
            "SELECT * FROM agy_sessions WHERE host_uuid=?", (host_uuid,)
        ).fetchone()
        record = typed_row("execution", row)
        counts = {}
        # These predicates use the typed control tables' own identities.
        codec = _agy_control()
        for kind in ("execution", "receipt", "source", "call", "result"):
            where, args = (" WHERE host_uuid=? AND kind=?", (host_uuid, kind)) if kind == "call" else (
                " WHERE host_uuid=?", (host_uuid,))
            count, size = db.execute(
                f"SELECT count(*), coalesce(sum(length(body_json)), 0) FROM {codec.TABLES[kind]}{where}", args,
            ).fetchone()
            counts[kind] = {"rows": count, "body_characters": size}
        receipts = [typed_row("receipt", row) for row in db.execute(
            "SELECT * FROM agy_sends WHERE host_uuid=? ORDER BY accepted_at, message_uuid", (host_uuid,),
        )]
    receipt_fields = ("message_uuid", "generation", "status", "accepted_at", "written",
                      "consumed", "completed", "result_boundary", "result")
    selected = {key: record.get(key) for key in RECORD_KEYS if key in record}
    selected["final_response_present"] = bool(record.get("final_response"))
    selected["receipts"] = [{key: row.get(key) for key in receipt_fields if key in row}
                            for row in receipts]
    return selected, counts


def frame_metadata(run_dir: str) -> dict:
    answer = {}
    for name in ("stdin.bin", "stdout.bin"):
        path = Path(run_dir) / name
        try:
            raw = path.read_bytes()
        except OSError as error:
            answer[name] = {"error": type(error).__name__}
            continue
        rows = []
        invalid = 0
        for line in raw.splitlines():
            try:
                frame = json.loads(line)
            except ValueError:
                invalid += 1
                continue
            params = frame.get("params") or {}
            result = frame.get("result") or {}
            update = params.get("update") or {}
            rows.append({
                "id": frame.get("id"), "method": frame.get("method"),
                "session_id": params.get("sessionId") or
                              (result.get("sessionId") if isinstance(result, dict) else None),
                "result_keys": sorted(result) if isinstance(result, dict) else [],
                "stop_reason": result.get("stopReason") if isinstance(result, dict) else None,
                "session_update": update.get("sessionUpdate"),
                "error_code": (frame.get("error") or {}).get("code"),
            })
        answer[name] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                        "frames": rows, "invalid_or_partial_lines": invalid}
    return answer


def host_deltas(previous: dict | None, current: dict, elapsed: float | None) -> dict:
    old = {row["verb"]: row for row in (previous or {}).get("rows", [])}
    if not previous or previous.get("since") != current.get("since") or not elapsed:
        return {"basis": "No comparable earlier host counter sample"}
    rows = []
    for row in current.get("rows", []):
        before = old.get(row["verb"], {})
        delta = {key: row.get(key, 0) - before.get(key, 0)
                 for key in ("count", "errors", "lost_replies", "total_ms", "reply_total_bytes")}
        delta.update(verb=row["verb"], calls_per_second=delta["count"] / elapsed,
                     host_seconds=delta["total_ms"] / 1000)
        rows.append(delta)
    return {"elapsed_seconds": elapsed, "scope": "All clients on the shared host", "rows": rows}


class AssertionRun:
    """One owned measurement, reusing the probe's IPC, Store and process readers."""

    def __init__(self, args):
        self.args, self.output = args, args.output
        self.eid = "agy-" + str(uuid.uuid4())
        self.owned = [self.eid]
        self.calls, self.checks, self.samples, self.closes = [], [], [], []
        self.known, self.folders, self.card = {}, set(), None
        self.ancestry_known, self.bindings = {}, {}
        self.l3_checkpoint_error = None
        self.deadline = time.monotonic() + args.duration
        self.started = utc()
        self.cursor = self.store_version()
        # Retain the ID before the first possibly written launch, including a
        # failed or discarded attempt. This run never launches a replacement.
        write_json(self.output / "owned_sessions.json", {
            "started_at": self.started, "sessions": self.owned, "inputs": [],
            "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "commit": command(["git", "-C", str(SCRIPTS.parent), "rev-parse", "HEAD"]),
            "tree": command(["git", "-C", str(SCRIPTS.parent), "rev-parse", "HEAD^{tree}"]),
        })
        self.checkpoint()

    def checkpoint(self):
        """Keep one explicitly unfinished verdict alongside the raw evidence."""
        pending = {
            "schema": "neon-lifecycle-verdict/1",
            "measurement": getattr(getattr(self, "args", None), "assertion", None),
            "contract": "[ap:E7O4O0] rev 1.1, section 8.2",
            "started_at": getattr(self, "started", None), "updated_at": utc(),
            "status": "Running; the measurement has not returned a verdict.",
            "passed": None, "error": None,
            "sessions_started_or_registration_uncertain": getattr(self, "owned", [self.eid]),
            "calls": self.calls, "checks": getattr(self, "checks", []),
            "closes": getattr(self, "closes", []),
        }
        part = self.output / "verdict.part.json"
        write_json(part, pending)
        part.replace(self.output / "verdict.json")

    def store_version(self):
        with sqlite3.connect(f"file:{STATE / 'host.sqlite3'}?mode=ro", uri=True) as db:
            return int(db.execute("SELECT value FROM agy_meta WHERE key='version'").fetchone()[0])

    def call(self, method, **params):
        entry = {"method": method, "operation": params.get("operation"), "at": utc()}
        started = time.monotonic()
        try:
            return native_call(method, **params)
        except Exception as error:
            entry["error"] = type(error).__name__ + ": " + str(error)
            raise
        finally:
            entry["seconds"] = time.monotonic() - started
            self.calls.append(entry)
            write_json(self.output / "calls.json", self.calls)
            self.checkpoint()

    def check(self, name, passed, evidence):
        self.checks.append({"name": name, "passed": bool(passed), "evidence": evidence})
        self.checkpoint()

    def census(self, label):
        record, counts = execution_rows(self.eid)
        run_dir = record.get("run_dir")
        if run_dir:
            self.folders.add(str(Path(run_dir).parent))
        table = process_table()
        if record.get("context_binding_hash"):
            self.bindings[str(record["generation"])] = record["context_binding_hash"]
        bound, unreadable = set(), []
        for pid in table:
            try:
                fields = (Path("/proc") / str(pid) / "environ").read_bytes().split(b"\0")
                env = dict(field.split(b"=", 1) for field in fields if b"=" in field)
            except OSError:
                unreadable.append(pid)
                continue
            # Inspect only these three keys and retain no raw environment or
            # private binding. The execution and generation alone are not proof.
            generation = env.get(b"AGY_CONTEXT_GENERATION", b"").decode(errors="replace")
            binding = env.get(b"AGY_CONTEXT_BINDING")
            if (env.get(b"AGY_CONTEXT_EXECUTION_ID") == self.eid.encode() and binding
                    and hashlib.sha256(binding).hexdigest() == self.bindings.get(generation)):
                bound.add(pid)
        selected = {pid for pid, row in table.items()
                    if any(folder in row["cmdline"] for folder in self.folders)}
        ancestry = set()
        witness = record.get("process_witness") or {}
        pid = witness.get("pid")
        if pid in table and str(table[pid]["start_ticks"]) == str(witness.get("start_ticks")):
            selected.add(pid)
            ancestry.add(pid)
        ancestry.update(pid for pid, ticks in self.ancestry_known.items()
                        if pid in table and table[pid]["start_ticks"] == ticks)
        while True:
            children = {pid for pid, row in table.items() if row["ppid"] in ancestry}
            if children.issubset(ancestry):
                break
            ancestry.update(children)
        self.ancestry_known.update({pid: table[pid]["start_ticks"] for pid in ancestry})
        selected.update(bound | ancestry)
        selected.update(pid for pid, ticks in self.known.items()
                        if pid in table and table[pid]["start_ticks"] == ticks)
        while True:
            children = {pid for pid, row in table.items() if row["ppid"] in selected}
            if children.issubset(selected):
                break
            selected.update(children)
        self.known.update({pid: table[pid]["start_ticks"] for pid in selected})
        health = self.call("health")
        host_pid = health.get("host_pid") or health.get("pid")
        detail = process_detail(table[host_pid], list(self.folders), host=True) if host_pid in table else {}
        sample = {
            "label": label, "at": utc(), "boot_id": Path(
                "/proc/sys/kernel/random/boot_id").read_text().strip(),
            "record": record, "store_counts": counts,
            "processes": [process_detail(table[pid], list(self.folders)) for pid in sorted(selected)],
            "known_witnesses": {str(pid): ticks for pid, ticks in self.known.items()}, "host_process": detail,
            "binding_processes": [table[pid] for pid in sorted(bound)],
            "ancestry_processes": [table[pid] for pid in sorted(ancestry)],
            "binding_census_unreadable_pids": unreadable,
            "binding_hashes_by_generation": dict(self.bindings),
            "stop_and_task_evidence": self.stop_task_evidence(),
            "turn_witness_timing": self.turn_witness_timing(),
            "host_zombies": [row for row in table.values()
                             if row["ppid"] == host_pid and row["state"] == "Z"],
            "host_identity": {key: health.get(key) for key in (
                "host_pid", "pid", "process_witness", "source", "runtime_code", "published_source")},
        }
        self.samples.append(sample)
        write_json(self.output / "census.json", self.samples)
        return sample

    def stop_task_evidence(self):
        """Pair each Stop with the retained native task text in its hook interval."""
        with sqlite3.connect(f"file:{STATE / 'host.sqlite3'}?mode=ro", uri=True) as db:
            hooks = [typed_row("hook", row) for row in db.execute(
                "SELECT * FROM agy_live WHERE host_uuid=? AND kind='hook'", (self.eid[4:],))]
            times = dict(db.execute(
                "SELECT seq,time FROM agy_events WHERE host_uuid=? AND kind='native hook'", (self.eid[4:],)))
        record, _ = execution_rows(self.eid)
        native = native_entries(self.eid, record)
        hooks.sort(key=lambda hook: hook["cursor"])
        answer = []
        for index, hook in enumerate(hooks):
            if hook.get("event") != "Stop":
                continue
            upper = times.get(hooks[index + 1]["cursor"]) if index + 1 < len(hooks) else None
            entries = [entry for entry in native if entry.get("generation") == hook["generation"]
                       and (upper is None or entry.get("arrival_at", 0) < upper)]
            texts, started, finished = [], set(), set()
            for entry in sorted(entries, key=lambda row: row.get("normalized", {}).get("step_index", -1)):
                settlement, completion = entry.get("background_settlement") or {}, entry.get("task_completion") or {}
                if settlement or completion:
                    normalized = entry.get("normalized") or {}
                    texts.append({"cursor": normalized.get("cursor"), "step": normalized.get("step_index"),
                                  "text": normalized.get("content_texts"), "settlement": settlement,
                                  "completion": completion})
                if settlement.get("task_id"):
                    started.add(settlement["task_id"])
                    if settlement.get("kind") == "matching task completion":
                        finished.add(settlement["task_id"])
                if completion.get("task_id"):
                    finished.add(completion["task_id"])
            fully_idle = (hook.get("payload") or {}).get("fullyIdle")
            active = sorted(started - finished)
            answer.append({
                "callback_id": hook["callback_id"], "generation": hook["generation"],
                "hook_cursor": hook["cursor"], "hook_at": times.get(hook["cursor"]),
                "fullyIdle": fully_idle, "task_text": texts, "active_task_ids_from_text": active,
                "task_text_decidable": bool(entries) and type(fully_idle) is bool,
                "agrees_with_task_text": fully_idle == (not active) if type(fully_idle) is bool else None,
                "frontier_basis": "Retained native arrivals before the next hook; the latest interval is open. "
                                  "This is a measured comparison, not proof that an unrelated client never observed it.",
            })
        return answer

    def turn_witness_timing(self):
        """Retain correlated response and Stop clocks without a state observation."""
        with sqlite3.connect(f"file:{STATE / 'host.sqlite3'}?mode=ro", uri=True) as db:
            receipts = [typed_row("receipt", row) for row in db.execute(
                "SELECT * FROM agy_sends WHERE host_uuid=?", (self.eid[4:],))]
            hooks = [typed_row("hook", row) for row in db.execute(
                "SELECT * FROM agy_live WHERE host_uuid=? AND kind='hook'", (self.eid[4:],))]
            times = dict(db.execute(
                "SELECT seq,time FROM agy_events WHERE host_uuid=? AND kind='native hook'", (self.eid[4:],)))
        receipts.sort(key=lambda receipt: (receipt.get("accepted_at", 0), receipt["message_uuid"]))
        answer = []
        for index, receipt in enumerate(receipts):
            lower = receipt.get("accepted_at", 0)
            upper = receipts[index + 1].get("accepted_at") if index + 1 < len(receipts) else None
            response_at = receipt.get("response_at")
            stops = []
            for hook in hooks:
                at = times.get(hook["cursor"])
                if (hook.get("event") != "Stop" or hook.get("generation") != receipt.get("generation")
                        or at is None or at < lower or upper is not None and at >= upper):
                    continue
                stops.append({
                    "callback_id": hook["callback_id"], "at": at, "at_utc": utc(at),
                    "fullyIdle": (hook.get("payload") or {}).get("fullyIdle"),
                    "seconds_after_response": at - response_at if response_at is not None else None})
            stops.sort(key=lambda stop: stop["at"])
            answer.append({
                "message_uuid": receipt["message_uuid"], "generation": receipt.get("generation"),
                "rpc_id": receipt.get("rpc_id"), "accepted_at": lower,
                "response_at": response_at, "response_at_utc": utc(response_at) if response_at else None,
                "response": receipt.get("response"), "completed": receipt.get("completed"),
                "stop_arrived": bool(stops), "stops": stops,
                "seconds_observed_after_response": time.time() - response_at if response_at else None,
                "basis": "Host receipt response_at and native hook event clocks, bounded by the next accepted input. "
                         "A negative delay means the Stop was already present before the ACP response."})
        return answer

    def changes(self, label):
        while True:
            page = self.call("antigravity", operation="changes", since=self.cursor, limit=200)
            for card in page["rows"]:
                if card["id"] == self.eid:
                    self.card = card
                    with (self.output / "changes.jsonl").open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps({"label": label, "at": utc(), "card": redacted(card)}) + "\n")
            self.cursor = page["version"]
            if not page["has_more"]:
                return self.card

    def observe(self, label, predicate, *, seconds=None, observed=None):
        # --duration bounds this measurement's observation, not native work.
        # No state, context, list, wait or transcript reconciliation is called.
        until = self.deadline if seconds is None else time.monotonic() + seconds
        while time.monotonic() < until:
            card = self.changes(label)
            sample = self.census(label)
            if observed is not None:
                observed(card, sample)
            if card and predicate(card):
                return card
            time.sleep(self.args.interval)
        raise AssertionError("The requested observation span ended before " + label)

    def send(self, text):
        mid = str(uuid.uuid4())
        manifest = json.loads((self.output / "owned_sessions.json").read_text())
        manifest["inputs"].append({"session": self.eid, "message_uuid": mid, "text": text, "at": utc()})
        write_json(self.output / "owned_sessions.json", manifest)
        record, _ = execution_rows(self.eid)
        answer = self.call("antigravity", operation="send", execution_id=self.eid,
                           generation=record["generation"], message_uuid=mid,
                           original=text, submitted=text, only_if_idle=True)
        write_json(self.output / f"receipt_{mid}.json", answer)
        return mid

    def launch(self, *, turn_observation=None):
        sys.path.insert(0, str(SCRIPTS))
        from claude_headless.antigravity import compose_quick_worker_prompt
        from engine.meta import vocab

        composed = compose_quick_worker_prompt("quick-neon-xhigh")
        labels, _ = vocab.antigravity(vocab.Start("probe", program=self.args.program), quick=True,
                                       result_required="false", lifecycle_probe=self.args.assertion)
        # Same host owner and official pinned Neon alias as seat quick. A
        # socketless measurement owes no Workflowy Result and creates no page.
        answer = self.call(
            "antigravity", operation="launch", host_uuid=self.eid[4:],
            model="gemini-4-neon", effort="xhigh", agent="quick-neon-xhigh",
            system_prompt=composed["text"], doctrine_source=composed["doctrine_source"],
            role="worker", program=self.args.program, socket=None, parent=None,
            labels=labels)
        write_json(self.output / "launch.json", answer)
        self.observe("setup ready", lambda card: card.get("ready"))
        self.send("This is an owned lifecycle measurement, not a repository job. "
                  "Reply with one short sentence, use no tools and then finish your turn. "
                  "No Workflowy Result is required.")
        return self.observe("first turn settled", lambda card: card.get("phase") == "done",
                            seconds=turn_observation)

    def close(self, label, *, cleanup=False, aftercare=False):
        before = self.census(label + " before close")
        record = before["record"]
        answer = self.call(
            "antigravity", operation="close", execution_id=self.eid,
            only_if_idle=not cleanup, force=cleanup, timeout=30.0,
            **({"decider": {"kind": "dan", "ref": "lifecycle_probe:neon_probe", "attested": False}}
               if cleanup else {}))
        closed_at = time.monotonic()
        after = self.census(label + " after close")
        result = {"label": label, "reply": answer, "before": before, "after": after,
                  "aftercare": [{"requested_offset_s": 0, "observed_offset_s": time.monotonic() - closed_at,
                                 "sample": after}]}
        self.closes.append(result)
        write_json(self.output / "closes.json", self.closes)
        absent = not after["processes"] and not after["binding_processes"] and not after["ancestry_processes"]
        released = bool(after["host_process"]) and "fd_error" not in after["host_process"] and (
            after["host_process"].get("fds") == [])
        cmdlines = [row["cmdline"] for row in before["processes"]]
        self.check(label + " owned process roles observed",
                   all(any(token in command for command in cmdlines)
                       for token in ("--process-per-session", "--worker", "/context_mcp.py")),
                   before["processes"])
        self.check(label + " process tree absent", answer.get("closed") and absent, result)
        self.check(label + " binding census readable for known live descendants",
                   not (set(before["binding_census_unreadable_pids"]) &
                        {row["pid"] for row in before["ancestry_processes"]}), before)
        self.check(label + " owned host descriptors released", released, after["host_process"])
        old_zombies = {(row["pid"], row["start_ticks"]) for row in before["host_zombies"]}
        new_zombies = [row for row in after["host_zombies"]
                       if (row["pid"], row["start_ticks"]) not in old_zombies]
        self.check(label + " no new defunct host child", not new_zombies, new_zombies)
        self.check(label + " retained conversation identity",
                   record.get("native_session_id") == after["record"].get("native_session_id"),
                   {"before": record, "after": after["record"]})
        if aftercare:
            # Conductor addition [ap:3RM3SS]: preserve the immediate result,
            # then measure delayed descriptor release rather than erasing it.
            for offset in (30, 120):
                time.sleep(max(0, closed_at + offset - time.monotonic()))
                sample = self.census(label + f" aftercare at {offset} seconds")
                result["aftercare"].append({
                    "requested_offset_s": offset, "observed_offset_s": time.monotonic() - closed_at,
                    "sample": sample})
                write_json(self.output / "closes.json", self.closes)
                self.check(label + f" process tree absent at {offset} seconds",
                           not sample["processes"] and not sample["binding_processes"]
                           and not sample["ancestry_processes"], sample)
            last = result["aftercare"][-1]["sample"]["host_process"]
            self.check(label + " descriptors released by two-minute aftercare",
                       bool(last) and "fd_error" not in last and last.get("fds") == [], last)
        return after

    def l3(self):
        task_ids, mid, checkpoint_error = [], None, None
        try:
            first = self.launch(turn_observation=600)
            self.check("first turn settled through changes", first["phase"] == "done", first)
            mid = self.send(
                "Second lifecycle input: use the native run_command tool once to start sleep 30 "
                "as a background task with WaitMsBeforeAsync set to 1000. Finish your own turn "
                "while that task is still running. Do not poll or call manage_task. When the "
                "native task completion wakes you, acknowledge it and finish. Do no other work.")
            waiting = []

            def background_checkpoint(card, sample):
                if card and card.get("own_turn") == "idle" and (
                        (card.get("tasks") or {}).get("count") or 0) > 0:
                    if not waiting:
                        waiting.append(card)
                    task_ids.extend(item["id"] for item in (sample["record"].get("tasks") or {}).get("items", [])
                                    if item.get("id") not in task_ids)

            final = self.observe(
                "background completion and wake settled",
                lambda card: card.get("phase") == "done" and card.get("last_input_uuid") == mid,
                seconds=600, observed=background_checkpoint)
            self.l3_checkpoint_error = (
                None if waiting and waiting[0]["phase"] == "waiting" and final["phase"] == "done"
                else "The stored phase did not match the named background-work checkpoints.")
        except AssertionError as failure:
            checkpoint_error = str(failure)
            self.l3_checkpoint_error = checkpoint_error
        finally:
            # Even a stale feed must reach the decisive comparison: the purpose
            # is to list what only this final state read supplies, not to abandon
            # that evidence when a changes-only checkpoint fails to arrive.
            self.l3_final_state(mid, task_ids)
        record, _ = execution_rows(self.eid)
        native_id, generation = record["native_session_id"], record["generation"]
        self.close("first generation", cleanup=checkpoint_error is not None, aftercare=True)
        reply = self.call("antigravity", operation="resume", execution_id=self.eid)
        write_json(self.output / "resume.json", reply)
        resumed = self.observe("new generation ready", lambda card: card.get("ready")
                               and card.get("generation", 0) > generation)
        current, _ = execution_rows(self.eid)
        self.check("resume keeps conversation and creates a new generation",
                   current.get("native_session_id") == native_id and resumed["generation"] == generation + 1,
                   {"before_generation": generation, "after": current})
        # Resume alone is not positive settled-turn proof in the new generation.
        # Release this owned attachment through the operator close, without a
        # third prompt or an invented idle claim.
        self.close("resumed generation", cleanup=True, aftercare=True)

    def l3_final_state(self, mid, task_ids):
        final = self.changes("last stored card before final state")
        before_state = self.census("before the single final state")
        state = self.call("antigravity", operation="state", execution_id=self.eid)
        after_state = self.census("after the single final state")
        state = state or {}
        fields = ("own_turn", "tasks", "wake_pending", "fully_idle", "active_response",
                  "pending_inputs", "protocol_unknown_reason", "terminal_error")
        read_supplied = {key: {"before": before_state["record"].get(key), "after": after_state["record"].get(key)}
                         for key in fields
                         if before_state["record"].get(key) != after_state["record"].get(key)}
        comparison = {"stored": final, "state_phase": state.get("phase"),
                      "facts_supplied_only_by_final_read": read_supplied,
                      "task_ids": task_ids, "second_input": mid,
                      "delivery_before": (final or {}).get("delivery"),
                      "delivery_after": {key: (state.get("delivery") or {}).get(key) for key in (
                          "complete", "required_incomplete", "observation_pending", "hook_coverage_known")},
                      "observer_needed_if_changed": "Design section 2.4, commitment 1"}
        stops = after_state["stop_and_task_evidence"]
        task_rows = [row for stop in stops for row in stop["task_text"]]
        task_started = any((row["settlement"] or {}).get("task_id") for row in task_rows)
        task_finished = any((row["completion"] or {}).get("task_id") or
                            (row["settlement"] or {}).get("kind") == "matching task completion" for row in task_rows)
        decisive = bool(mid and final and state and stops and task_started and task_finished
                        and all(stop["task_text_decidable"] for stop in stops))
        matches = (bool(final) and final["phase"] == state.get("phase") and not read_supplied
                   and not self.l3_checkpoint_error and all(stop["agrees_with_task_text"] for stop in stops))
        comparison.update(
            outcome=("boundary evidence suffices in this case" if matches and decisive else
                     "an owner-side observer or a narrower rule is needed" if decisive else "cannot decide"),
            checkpoint_difference=self.l3_checkpoint_error, stop_and_task_evidence=stops)
        comparison["turn_witness_timing"] = after_state["turn_witness_timing"]
        write_json(self.output / "L3_comparison.json", comparison)
        self.check("L3 measurement decides between its two valid outcomes", decisive, comparison)
        self.check("exactly one explicit state observation",
                   sum(call["operation"] == "state" for call in self.calls) == 1, self.calls)

    def l4_window(self, label, waiters):
        mid = self.send(
            "This is a waiter-cost measurement. Use the native shell tool to run sleep 90 "
            "in the foreground and wait for it to finish before ending your turn. "
            "If the runtime makes it a background task, await that task's completion. "
            "Do no other work and use no Workflowy tools.")
        self.observe(label + " turn active",
                     lambda card: card.get("last_input_uuid") == mid and card.get("phase") in ("running", "waiting"))
        before = self.call("health")
        started = time.monotonic()
        processes, streams, status, lifecycle = [], [], [], []
        try:
            for index in range(waiters):
                stream = (self.output / f"{label}_waiter_{index}.log").open("w")
                streams.append(stream)
                processes.append(subprocess.Popen(
                    ["bash", str(self.args.launcher), "seat", "wait", self.eid, "--max", "60"],
                    stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT))
                status.append({"pid": processes[-1].pid, "started_at": utc(),
                               "start_offset_s": time.monotonic() - started,
                               "exit_code": None, "lifetime_s": None})
            while time.monotonic() - started < 60:
                elapsed = time.monotonic() - started
                record, _ = execution_rows(self.eid)
                lifecycle.append({"seconds": elapsed, "own_turn": record.get("own_turn"),
                                  "tasks": record.get("tasks"), "fully_idle": record.get("fully_idle"),
                                  "wake_pending": record.get("wake_pending"), "owner": record.get("owner")})
                for process, row in zip(processes, status):
                    if row["lifetime_s"] is None and process.poll() is not None:
                        row.update(exit_code=process.returncode, ended_at=utc(),
                                   lifetime_s=elapsed - row["start_offset_s"])
                time.sleep(min(self.args.interval, max(0, 60 - elapsed)))
            after = self.call("health")
            elapsed = time.monotonic() - started
            for process, row in zip(processes, status):
                row["active_at_window_end"] = process.poll() is None
        finally:
            # These are observer CLI children only, never native session PIDs.
            for process, row in zip(processes, status):
                if process.poll() is None:
                    process.terminate()
                process.wait()
                row["exit_code"] = process.returncode
                row["observer_cleanup_exit_code"] = process.returncode
                if row["lifetime_s"] is None:
                    row.update(ended_at=utc(), lifetime_s=time.monotonic() - started - row["start_offset_s"])
            for stream in streams:
                stream.close()
        delta = host_deltas(before.get("verbs"), after.get("verbs") or {}, elapsed)
        antigravity = next((row for row in delta.get("rows", []) if row["verb"] == "antigravity"), {})
        old_steps, steps = before.get("slow_steps") or {}, after.get("slow_steps") or {}
        slow = {key: steps.get(key, 0) - old_steps.get(key, 0)
                for key in ("steps", "busy_s", "stalls", "stall_s")}
        old_by = {row["step"]: row for row in old_steps.get("by_step", [])}
        slow["by_step"] = [
            {"step": row["step"], "count": row["count"] - old_by.get(row["step"], {}).get("count", 0),
             "total_ms": row["total_ms"] - old_by.get(row["step"], {}).get("total_ms", 0)}
            for row in steps.get("by_step", [])]
        result = {"label": label, "seconds": elapsed, "waiter_count": waiters, "waiters": status,
                  "before": before, "after": after, "verb_delta": delta,
                  "antigravity": antigravity, "slow_step_delta": slow, "lifecycle": lifecycle,
                  "waiter_lifetime_basis": "Observed process exit at the configured sampling interval; "
                                           "a still-running observer is terminated after the measured window.",
                  "aggregate_rpc_ms_per_antigravity_call": (
                      antigravity["total_ms"] / antigravity["count"] if antigravity.get("count") else None)}
        write_json(self.output / f"{label}.json", result)
        self.check(label + " remained native work throughout the window",
                   bool(lifecycle) and all(row["owner"] == "owned" and (
                       row["own_turn"] == "running" or (row.get("tasks") or {}).get("items")
                       or row["fully_idle"] is False or row["wake_pending"] is True) for row in lifecycle),
                   lifecycle)
        self.observe(label + " turn settled", lambda card: card.get("phase") == "done"
                     and card.get("last_input_uuid") == mid)
        return result

    def l4(self):
        self.launch()
        baseline = self.l4_window("zero_waiters", 0)
        loaded = self.l4_window("three_waiters", 3)
        comparable = (baseline["before"].get("verbs", {}).get("since") is not None
                      and baseline["before"].get("verbs", {}).get("since")
                      == baseline["after"].get("verbs", {}).get("since")
                      == loaded["before"].get("verbs", {}).get("since")
                      == loaded["after"].get("verbs", {}).get("since"))
        self.check("one host counter epoch", comparable, {
            "zero": baseline["verb_delta"], "three": loaded["verb_delta"]})
        rate0 = baseline["antigravity"].get("calls_per_second")
        rate3 = loaded["antigravity"].get("calls_per_second")
        rise = (rate3 - rate0) / 3 if rate0 is not None and rate3 is not None else None
        self.check("approximately 0.2 extra calls per second per waiter",
                   comparable and rise is not None and round(rise, 1) == 0.2,
                   {"observed_per_waiter": rise, "expected_per_waiter": 0.2,
                    "rounding": "One decimal place interprets about 0.2; all clients remain confounded.",
                    "waiters": loaded["waiters"]})
        self.check("three ordinary waiters remained active for the window",
                   len(loaded["waiters"]) == 3 and all(row["lifetime_s"] >= 59 for row in loaded["waiters"]),
                   loaded["waiters"])
        write_json(self.output / "L4_cost.json", {
            "zero_waiters": baseline, "three_waiters": loaded, "per_waiter_rate_rise": rise,
            "idle_state_core_time_ms": None,
            "qualification": "The host combines every Neon operation and every client. "
                             "RPC duration is not core CPU time; slow steps are host-wide, "
                             "and per-idle-state core time is not identifiable from these counters. "
                             "Ordinary wait exits immediately on an idle done seat today. "
                             "Per Conductor clarification [ap:J9CA7G], the live rate uses two "
                             "matched sleep-90 turns, with zero then three waiters for 60 seconds each.",
        })
        self.close("waiter experiment")


# @beacon[
#   id=opc@neon_lifecycle_assertions,
#   slice_labels=opc-seat-lifecycle,
#   kind=ast,
#   comment=Run L3 two-outcome boundary evidence with per-turn Stop timing and 0 30 and 120 second close aftercare or L4 active-turn waiter cost; checkpoint identity and checks and close only owned generations with independent binding and ancestry censuses.,
# ]
def run_assertions(args):
    run, error, baseline = None, None, None
    try:
        run = AssertionRun(args)
        baseline = run.census("baseline before launch")
        getattr(run, args.assertion.lower())()
    except (Exception, KeyboardInterrupt) as failure:
        error = type(failure).__name__ + ": " + str(failure)
    finally:
        try:
            record, _ = execution_rows(run.eid) if run else ({}, {})
            # Also clean a registered failed launch or an exception in a live
            # measurement. Retained IDs and close failures remain in the verdict.
            last_generation = ((run.closes[-1].get("reply") or {}).get("generation") if run and run.closes else None)
            if record and (record.get("generation") != last_generation or record.get("owner") != "gone"
                           or run.census("final cleanup check")["processes"]):
                run.close("failed or interrupted measurement cleanup", cleanup=True,
                          aftercare=args.assertion == "L3")
        except Exception as failure:
            error = (error + "; " if error else "") + "Cleanup: " + type(failure).__name__ + ": " + str(failure)
        passed = error is None and run is not None and bool(run.checks) and all(check["passed"] for check in run.checks)
        verdict = {
            "schema": "neon-lifecycle-verdict/1", "measurement": args.assertion,
            "contract": "[ap:E7O4O0] rev 1.1, section 8.2", "started_at": run.started if run else None,
            "ended_at": utc(), "passed": passed, "error": error,
            "sessions_started_or_registration_uncertain": run.owned if run else [], "calls": run.calls if run else [],
            "checks": run.checks if run else [], "closes": run.closes if run else [], "baseline": baseline,
            "qualifications": [
                "This probe makes no state, context or list polls in L3's measured turns. "
                "Launch, resume and close can call state internally outside that interval.",
                "Other clients are not operation-labelled; their reads of this execution cannot be excluded.",
                "L3 may need an owner-side observer if facts appear only after the final state read.",
                "Independent environment-binding and ancestry censuses, plus named descriptors, "
                "distinguish process release from retained history.",
            ],
        }
        write_json(args.output / "verdict.json", verdict)
    return 0 if passed else 1


class Observer:
    def __init__(self, args):
        self.args = args
        self.output = args.output
        self.output.mkdir(parents=True, exist_ok=True)
        witness_path = self.output / "process_witnesses.json"
        self.known = json.loads(witness_path.read_text()) if witness_path.exists() else {}
        self.previous_verbs = None
        self.previous_health_at = None
        self.host_pid = None
        self.next_host_at = 0.0
        self.number = 0

    def sessions(self) -> list[str]:
        found = list(self.args.session)
        if self.args.launch_log and self.args.launch_log.exists():
            found.extend(SESSION_RE.findall(self.args.launch_log.read_text(errors="replace")))
        return list(dict.fromkeys(found))

    def health(self, sample: dict) -> None:
        try:
            raw = native_call("health")
            self.host_pid = raw.get("pid") or raw.get("host_pid")
            sample["host_identity_keys"] = sorted(raw)
            sample["host_identity"] = {
                key: value for key, value in raw.items()
                if key in ("pid", "host_pid", "process_witness", "version", "started_at",
                           "antigravity_operations", "antigravity_interface", "source",
                           "runtime_code", "published_source")
            }
            sample["host_identity"]["metrics_since"] = (raw.get("verbs") or {}).get("since")
        except Exception as error:
            self.host_pid = None
            sample["host_identity_error"] = type(error).__name__ + ": " + str(error)
        observation = command(["bash", str(self.args.launcher), "claude", "health", "--json"])
        sample["health"] = observation
        verbs = (observation.get("json") or {}).get("verbs") or {}
        sample["health_epoch_matches_identity"] = bool(
            verbs.get("since") is not None and
            verbs.get("since") == (sample.get("host_identity") or {}).get("metrics_since")
        )
        now = time.monotonic()
        sample["host_verb_delta"] = host_deltas(
            self.previous_verbs, verbs,
            now - self.previous_health_at if self.previous_health_at else None,
        )
        if verbs:
            self.previous_verbs, self.previous_health_at = verbs, now
        sample["tools"] = {
            session: {
                "state": command(["bash", str(self.args.launcher), "seat", "state", session, "--json"]),
                "info": command(["bash", str(self.args.launcher), "seat", "info", session]),
            }
            for session in sample["sessions"]
        }
        self.next_host_at = time.monotonic() + self.args.host_interval

    def capture(self) -> None:
        self.number += 1
        sample = {"schema": "neon-lifecycle-probe/1", "sample": self.number,
                  "started_at": utc(), "epoch": time.time(), "sessions": self.sessions()}
        phase_path = self.output / "phase.json"
        if phase_path.exists():
            sample["phase"] = json.loads(phase_path.read_text())
        records, folders = {}, []
        for session in sample["sessions"]:
            try:
                record, counts = execution_rows(session)
                records[session] = {"record": record, "store_counts": counts}
                run_dir = record.get("run_dir")
                if run_dir:
                    folders.append(str(Path(run_dir).parent))
                    records[session]["directory"] = tree_sizes(Path(run_dir).parent)
                    records[session]["acp"] = frame_metadata(run_dir)
                    artifact = (record.get("last_hook_reference") or {}).get("artifactDirectoryPath")
                    if artifact:
                        records[session]["native_artifacts"] = tree_sizes(Path(artifact))
            except (OSError, ValueError, sqlite3.Error) as error:
                records[session] = {"error": type(error).__name__ + ": " + str(error)}
        sample["native"] = records
        table = process_table()
        selected = set()
        for session, entry in records.items():
            record = entry.get("record") or {}
            own_selected = set()
            root_pid = record.get("pid")
            expected = (record.get("process_witness") or {}).get("start_ticks")
            if root_pid in table and (expected is None or table[root_pid]["start_ticks"] == int(expected)):
                own_selected.add(root_pid)
            run_dir = record.get("run_dir")
            for pid, row in table.items():
                if run_dir and run_dir in row["cmdline"]:
                    own_selected.add(pid)
            prior = self.known.get(session, {})
            own_selected.update(int(pid) for pid, ticks in prior.items()
                                if int(pid) in table and table[int(pid)]["start_ticks"] == ticks)
            changed = True
            while changed:
                children = {pid for pid, row in table.items() if row["ppid"] in own_selected}
                changed = not children.issubset(own_selected)
                own_selected.update(children)
            own = self.known.setdefault(session, {})
            own.update({str(pid): table[pid]["start_ticks"] for pid in own_selected})
            selected.update(own_selected)
        details = [process_detail(table[pid], folders) for pid in sorted(selected)]
        sample["processes"] = details
        sample["totals"] = {
            "processes": len(details), "rss_kib": sum(row["rss_kib"] for row in details),
            "pss_kib": sum(row["pss_kib"] or 0 for row in details),
            "fd_count": sum(row.get("fd_count", 0) for row in details),
            "zombies": [row["pid"] for row in details if row["state"] == "Z"],
            "reparented_to_init": [row["pid"] for row in details if row["ppid"] == 1],
        }
        sample["sockets"] = socket_rows({inode for row in details for inode in row.get("socket_inodes", [])})
        native_rows = [row for row in table.values()
                       if ((" acp " in row["cmdline"] and (" --worker " in row["cmdline"] or
                                                           "--process-per-session" in row["cmdline"]))
                           or "/context_mcp.py" in row["cmdline"])]
        sample["global_neon_process_totals"] = {
            "processes": len(native_rows), "rss_kib": sum(row["rss_kib"] for row in native_rows),
        }
        sample["store_files"] = {}
        for name in ("host.sqlite3", "host.sqlite3-wal", "rows.sqlite3", "rows.sqlite3-wal"):
            path = STATE / name
            try:
                status = path.stat()
                sample["store_files"][name] = {"bytes": status.st_size,
                                               "blocks_bytes": status.st_blocks * 512}
            except OSError as error:
                sample["store_files"][name] = {"error": type(error).__name__}
        native_root = STATE / "antigravity"
        sample["global_neon_directories"] = sum(path.is_dir() for path in native_root.iterdir())
        if time.monotonic() >= self.next_host_at:
            self.health(sample)
        if self.host_pid in table:
            sample["host_process"] = process_detail(table[self.host_pid], folders, host=True)
        sample["ended_at"] = utc()
        write_json(self.output / "process_witnesses.json", self.known)
        with (self.output / "observations.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(redacted(sample), ensure_ascii=False) + "\n")
        print(f"Sample {self.number} at {sample['started_at']}: "
              f"{len(details)} probe processes; {len(sample['sessions'])} probe sessions", flush=True)


# @beacon[
#   id=opc@neon_lifecycle_probe,
#   slice_labels=opc-seat-lifecycle,
#   kind=ast,
#   comment=Measure operator-started Neon seats or explicitly requested L3 and L4 assertions; retain host incarnation and descendant witnesses while existing bounded owner close releases only probe-owned sessions and JSON verdicts keep failures and measurement limits visible.,
# ]
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("operation", choices=("watch", "mark", "close", "measure"))
    parser.add_argument("--assert", dest="assertion", choices=("L3", "L4"))
    parser.add_argument("--program")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--session", action="append", default=[])
    parser.add_argument("--launch-log", type=Path)
    parser.add_argument("--launcher", type=Path, default=SCRIPTS / "oc.sh")
    parser.add_argument("--duration", type=float, default=0)
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--host-interval", type=float, default=30)
    parser.add_argument("--label", default="Probe observation")
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=True)
    if args.operation == "measure":
        if not args.assertion or args.duration <= 0:
            parser.error("measure requires --assert L3 or L4 and a positive --duration observation span")
        if args.session or args.launch_log:
            parser.error("measure starts its own execution; --session and --launch-log belong to watch or close")
        return run_assertions(args)
    if args.operation == "mark":
        write_json(args.output / "phase.json", {"label": args.label, "at": utc(), "epoch": time.time()})
        return 0
    if args.operation == "close":
        session = args.session[0]
        before = {"session": session, "started_at": utc(), "epoch": time.time()}
        write_json(args.output / "close_requested.json", before)
        try:
            answer = native_call("antigravity", operation="close", execution_id=session,
                                 only_if_idle=True, timeout=30.0)
            result = {**before, "ended_at": utc(), "reply": answer}
        except Exception as error:
            result = {**before, "ended_at": utc(),
                      "error": type(error).__name__ + ": " + str(error),
                      "qualification": "Close was not retried; inspect the retained process evidence"}
        write_json(args.output / "close_result.json", result)
        print(json.dumps(redacted(result), ensure_ascii=False))
        return 0 if result.get("reply", {}).get("closed") else 1
    observer = Observer(args)
    write_json(args.output / "observer_manifest.json", {
        "started_at": utc(), "argv": sys.argv, "script_path": str(Path(__file__).resolve()),
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "git_commit": command(["git", "-C", str(SCRIPTS.parent), "rev-parse", "HEAD"]),
        "git_tree": command(["git", "-C", str(SCRIPTS.parent), "rev-parse", "HEAD^{tree}"]),
    })
    deadline = time.monotonic() + args.duration
    while True:
        observer.capture()
        if time.monotonic() >= deadline or (args.output / "stop").exists():
            break
        time.sleep(args.interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
