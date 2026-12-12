#!/usr/bin/env python3
"""Measure one owned Claude seat without changing the host or signalling a session.

Example (output belongs outside the repository):
    python3 scripts/lifecycle_probes/claude_probe.py run \
        --companion /absolute/path/to/opencode-companion \
        --output /absolute/path/to/scratch/evidence \
        --program '[ap:PROGRAM]' --socket '[ap:FIRST]' \
        --resume-socket '[ap:SECOND]'

The sockets supply the trivial first and second jobs. This script launches exactly
one quick-haiku55-low seat, resumes it through seat resume, and requests its normal
seat cancel / close_input path once both turns have ended. It never forgets data,
restarts a service, adjusts collection settings, or sends a process signal.
The resume operation instead reattaches an already closed, caller-owned seat named
by --session, then measures two turns and another normal close without a new seat ID.
--not-before schedules the measurement after an operator-supplied validity boundary.

Local samples run every five seconds. Host commands are separated by at least five
seconds; health deltas include every other live client, not just this probe.
Native stdout and transcript files are read only. Their compact observations carry
byte offsets and SHA-256 witnesses, not copies of prompts or tool-result bodies.
The census subcommand is read only, including for sessions this probe did not start.

Prepared measurements for [ap:E7O4O0] rev 1.1, section 8.2 (run on operator follow-up):
    python3 scripts/lifecycle_probes/claude_probe.py run --assert L1 \
        --output /absolute/scratch/L1 --program '[ap:PROGRAM]' \
        --socket '[ap:FIRST]' --resume-socket '[ap:SECOND]'
    python3 scripts/lifecycle_probes/claude_probe.py run --assert L5 \
        --output /absolute/scratch/L5 --program '[ap:PROGRAM]' \
        --socket '[ap:FIRST]' --resume-socket '[ap:SECOND]' --neon-socket '[ap:NEON]'

L1 adds a post-close native resume and final close, and writes verdict.json.
L5 alone starts and warm-replaces a throwaway host, with a unique state directory
and OC_CLAUDE_HOST_SOCKET used by every child command, and without the caller's own
Claude or Neon session environment (CLAUDE*, CC_CONTEXT_*, AGY_CONTEXT_*). Before the
warm departure it waits up to --settle-budget seconds for the Claude settled span.
To keep one host commit across all three starts, pass --companion as the materialized
published snapshot (/var/lib/opencode-companion/runtime/opencode-companion/COMMIT),
which runs itself rather than the checkout's moving origin/main. It never invokes a service
restart command. Its signals are SIGTERM for warm departure and SIGKILL for the
second trial's abrupt end during an admitted close, to its own host subprocess only;
native sessions are closed through their runtime's ordinary close. Both modes
record owned IDs before follow-up work and attempt cleanup on a discarded run.
If an L1 observer stops after its second input and before close, --continue-from
can read that run's saved first-turn record, original baseline and owned ID into
a separate output directory. It sends neither of the two completed inputs again,
records the sampling gap, and finishes the unchanged close and resume assertions.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import threading
import time
from datetime import datetime, timezone


UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
LAUNCH_ID = re.compile(rf"(?m)^⚡ QUICK (?:WORKER|HELPER) (cc-{UUID})\b")
HZ = os.sysconf("SC_CLK_TCK")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
BOOT_TIME = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                 if line.startswith("btime "))


def utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def typed_execution(row) -> dict:
    """One typed Neon execution row rehydrated through its codec; no legacy body-table fallback."""
    import sys
    scripts = Path(__file__).resolve().parents[1]
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    from claude_headless.agy_control import decode
    return decode("execution", row) if row is not None else {}


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def append_json(path: Path, value) -> None:
    with path.open("a") as stream:
        stream.write(json.dumps(value, ensure_ascii=False) + "\n")


def proc_table() -> dict[int, dict]:
    """Read incarnation and parent facts; a disappearing process is not an error."""
    rows = {}
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            raw = (path / "stat").read_text()
            fields = raw[raw.rfind(")") + 2:].split()
            argv = (path / "cmdline").read_bytes().decode(errors="replace").split("\0")
            rows[int(path.name)] = {
                "pid": int(path.name), "ppid": int(fields[1]), "state": fields[0],
                "comm": raw[raw.find("(") + 1:raw.rfind(")")],
                "start_ticks": fields[19], "threads": int(fields[17]),
                "start_epoch": BOOT_TIME + int(fields[19]) / HZ,
                "argv": [item for item in argv if item],
            }
        except (OSError, ValueError, IndexError):
            continue
    return rows


def is_claude_print(row: dict) -> bool:
    argv = row["argv"]
    return bool(argv and Path(argv[0]).name == "claude" and "-p" in argv)


def native_id(row: dict) -> str | None:
    argv = row["argv"]
    for flag in ("--session-id", "--resume"):
        if flag in argv:
            position = argv.index(flag) + 1
            if position < len(argv) and re.fullmatch(UUID, argv[position]):
                return argv[position]
    return None


def process_details(row: dict, *, links: bool = True) -> dict:
    result = dict(row)
    path = Path("/proc") / str(row["pid"])
    result["boot_id"] = BOOT_ID
    result["age_seconds"] = round(time.time() - row["start_epoch"], 3)
    for filename in ("status", "smaps_rollup"):
        try:
            for line in (path / filename).read_text().splitlines():
                key, _, value = line.partition(":")
                if key in ("VmRSS", "VmHWM", "Rss", "Pss", "Private_Clean", "Private_Dirty"):
                    result[key + "_kib"] = int(value.split()[0])
        except (OSError, ValueError):
            pass
    try:
        fds = list((path / "fd").iterdir())
        result["fd_count"] = len(fds)
        if links:
            targets = {}
            for fd in fds:
                try:
                    targets[fd.name] = os.readlink(fd)
                except OSError:
                    pass
            result["fds"] = targets
    except OSError:
        result["fd_count"] = None
    return result


def file_inventory(root: Path) -> list[dict]:
    rows = []
    if not root.exists():
        return rows
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in sorted(dirs + files):
            path = Path(parent) / name
            try:
                info = path.lstat()
                kind = ("fifo" if stat.S_ISFIFO(info.st_mode) else "socket" if stat.S_ISSOCK(info.st_mode)
                        else "directory" if path.is_dir() else "symlink" if path.is_symlink() else "file")
                rows.append({"path": str(path), "kind": kind, "bytes": info.st_size,
                             "mtime_ns": info.st_mtime_ns})
            except OSError:
                pass
    return rows


class NativeTape:
    """Read complete native lines once, preserving the location of each witness."""

    def __init__(self, output: Path):
        self.output, self.offsets = output, {}
        self.counts = {}

    def observe(self, path: Path, source: str, epoch: dict | None = None) -> None:
        key = str(path)
        offset = self.offsets.get(key, 0)
        try:
            with path.open("rb") as stream:
                stream.seek(offset)
                while True:
                    line = stream.readline()
                    if not line.endswith(b"\n"):
                        break
                    start, offset = offset, offset + len(line)
                    try:
                        event = json.loads(line)
                        typ, subtype = event.get("type"), event.get("subtype")
                        nested = event.get("event") or {}
                        message = event.get("message") or {}
                        response = event.get("response") or {}
                        body = response.get("response") or {}
                        kind = f"{source}:{typ}:{subtype or nested.get('type') or ''}"
                        self.counts[kind] = self.counts.get(kind, 0) + 1
                        detail = {name: event[name] for name in (
                            "type", "subtype", "uuid", "parentUuid", "sessionId", "session_id",
                            "timestamp", "parent_tool_use_id", "state", "is_error", "num_turns",
                            "duration_ms", "request_id", "task_id", "run_id") if name in event}
                        detail.update(stream_type=nested.get("type"), stop_reason=message.get("stop_reason"),
                                      response_subtype=response.get("subtype"),
                                      response_request_id=response.get("request_id"),
                                      response_session_state=body.get("session_state"),
                                      response_pid=body.get("pid"))
                        if typ == "system" and subtype == "background_tasks_changed":
                            detail["tasks"] = event.get("tasks")
                    except (ValueError, AttributeError, TypeError):
                        detail = {"parse_error": True}
                    generation = next((int(part[1:]) for part in path.parts
                                       if re.fullmatch(r"g\d{6}", part)), None)
                    append_json(self.output, {"observed_at": utc(), "source": source, "path": key,
                                "source_generation": generation, "epoch": dict(epoch or {}),
                                "epoch_basis": "The file read, not an inferred emission time for retained history",
                                "offset": start, "length": len(line),
                                "sha256": hashlib.sha256(line).hexdigest(), "event": detail})
            self.offsets[key] = offset
        except OSError:
            pass


class Sampler:
    def __init__(self, output: Path, health: dict, poll: float):
        self.output, self.health, self.poll = output, health, poll
        self.root = Path(health["state_root"])
        self.sid = None
        self.launch_output = None
        self.transcript = None
        self.phase = "Before launch"
        self.epoch = {"host_pid": health["host_pid"], "process_witness": health.get("process_witness"),
                      "metrics_since": (health.get("verbs") or {}).get("since"),
                      "source_commit": (health.get("source") or {}).get("commit")}
        self.tracked: dict[int, str] = {}
        self.extra_roots: dict[int, str] = {}
        self.bound_sessions: set[str] = set()
        self.socket_inodes: set[str] = set()
        self.tape = NativeTape(output / "native_events.jsonl")
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)

    def discover(self) -> None:
        if not self.sid and self.launch_output and self.launch_output.exists():
            found = LAUNCH_ID.search(self.launch_output.read_text(errors="replace"))
            if found:
                self.sid = found.group(1)
                write_json(self.output / "session.json", {"session": self.sid, "observed_at": utc()})
        if self.sid and self.transcript is None:
            # The status CLI deliberately omits its full record. Read this one
            # persisted launch path before the first input creates the native file.
            database = self.root / "host.sqlite3"
            try:
                with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2) as db:
                    row = db.execute("SELECT record FROM sessions WHERE sid = ?",
                                     (self.sid.removeprefix("cc-"),)).fetchone()
                record = json.loads(row[0]) if row else {}
                if record.get("native_transcript_path_expected"):
                    self.transcript = Path(record["native_transcript_path_expected"])
            except (sqlite3.Error, ValueError, TypeError):
                pass

    def sample(self) -> dict:
        with self.lock:
            self.discover()
            table = proc_table()
            uuid = self.sid.removeprefix("cc-") if self.sid else None
            roots = {pid for pid, row in table.items()
                     if uuid and is_claude_print(row) and native_id(row) == uuid}
            roots |= {pid for pid, start in self.extra_roots.items()
                      if pid in table and table[pid]["start_ticks"] == start}
            selected = roots | {pid for pid, start in self.tracked.items()
                                if pid in table and table[pid]["start_ticks"] == start}
            while True:
                expanded = selected | {pid for pid, row in table.items() if row["ppid"] in selected}
                if expanded == selected:
                    break
                selected = expanded
            ancestry = set(selected)
            bindings = {}
            bound_ids = self.bound_sessions | ({self.sid} if self.sid else set())
            for pid in table:
                try:
                    entries = (Path("/proc") / str(pid) / "environ").read_bytes().split(b"\0")
                except OSError:
                    continue
                names = []
                for entry in entries:
                    key, _, value = entry.partition(b"=")
                    if key in (b"CC_CONTEXT_EXECUTION_ID", b"OC_MEMORY_CLAUDE_ID",
                               b"AGY_CONTEXT_EXECUTION_ID") and value.decode(errors="replace") in bound_ids:
                        names.append(key.decode())
                if names:
                    bindings[pid] = names
            selected |= set(bindings)
            processes = [process_details(table[pid]) for pid in sorted(selected)]
            for row in processes:
                self.tracked[row["pid"]] = row["start_ticks"]
                for target in row.get("fds", {}).values():
                    found = re.fullmatch(r"socket:\[(\d+)\]", target)
                    if found:
                        self.socket_inodes.add(found.group(1))
            host_row = table.get(self.health["host_pid"])
            witness = self.health.get("process_witness") or {}
            if host_row and host_row["start_ticks"] != witness.get("start_ticks"):
                host_row = None
            host = process_details(host_row, links=False) if host_row else None
            host_target_fds = {}
            if uuid and host:
                try:
                    for fd in (Path("/proc") / str(host["pid"]) / "fd").iterdir():
                        try:
                            target = os.readlink(fd)
                            if uuid in target:
                                host_target_fds[fd.name] = target
                        except OSError:
                            pass
                except OSError:
                    pass
            files = file_inventory(self.root / uuid) if uuid else []
            owner_lock = None
            if uuid:
                path = self.root / uuid / "owner.lock"
                try:
                    info = path.stat()
                    key = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
                    held = [line for line in Path("/proc/locks").read_text().splitlines()
                            if key in line.split()]
                    descriptors = []
                    candidates = [(row["pid"], row.get("fds", {})) for row in processes]
                    if host:
                        candidates.append((host["pid"], host_target_fds))
                    for pid, fds in candidates:
                        for fd, target in fds.items():
                            if target != str(path):
                                continue
                            try:
                                lines = (Path("/proc") / str(pid) / "fdinfo" / fd).read_text().splitlines()
                                descriptors.extend({"pid": pid, "fd": fd, "lock": line}
                                                   for line in lines if line.startswith("lock:"))
                            except OSError:
                                pass
                    owner_lock = {"path": str(path), "device_inode": key,
                                  "held": True if held or descriptors else None,
                                  "kernel_locks": held, "descriptor_locks": descriptors,
                                  "qualification": "An empty global listing does not prove an unlocked file; "
                                                   "inherited locks may appear only in fdinfo"}
                except OSError as error:
                    owner_lock = {"path": str(path), "unavailable": str(error)}
            for entry in files:
                if Path(entry["path"]).name == "stdout.bin":
                    self.tape.observe(Path(entry["path"]), "native stdout", self.epoch)
            if self.transcript:
                self.tape.observe(self.transcript, "native transcript", self.epoch)
            stores = {}
            for name in ("host.sqlite3", "host.sqlite3-wal", "host.sqlite3-shm",
                         "rows.sqlite3", "rows.sqlite3-wal", "rows.sqlite3-shm"):
                path = self.root / name
                try:
                    info = path.stat()
                    stores[name] = {"bytes": info.st_size, "mtime_ns": info.st_mtime_ns}
                except OSError:
                    stores[name] = None
            sockets = {}
            for name in ("unix", "tcp", "tcp6"):
                try:
                    sockets[name] = [line for line in (Path("/proc/net") / name).read_text().splitlines()[1:]
                                     if any(inode in line.split() for inode in self.socket_inodes)]
                except OSError:
                    sockets[name] = None
            missing = [{"pid": pid, "start_ticks": start,
                        "observation": "Absent" if pid not in table else "PID has a different incarnation"}
                       for pid, start in self.tracked.items()
                       if pid not in table or table[pid]["start_ticks"] != start]
            result = {"at": utc(), "sample_epoch_seconds": time.time(), "phase": self.phase, "session": self.sid,
                      "roots": sorted(roots), "processes": processes, "missing": missing, "host": host,
                      "host_target_fds": host_target_fds, "files": files, "stores": stores,
                      "native_counts": dict(self.tape.counts), "sockets": sockets, "owner_lock": owner_lock,
                      "epoch": dict(self.epoch),
                      "ancestry_processes": sorted(ancestry),
                      "environment_bound_processes": [
                          {"pid": pid, "start_ticks": table[pid]["start_ticks"], "binding_names": names}
                          for pid, names in bindings.items()],
                      "census_comparison": {"environment_only": sorted(set(bindings) - ancestry),
                                            "ancestry_only": sorted(ancestry - set(bindings))},
                      "host_defunct_children": [row for row in table.values()
                                               if row["ppid"] == self.health["host_pid"]
                                               and row["state"] == "Z"],
                      "host_observation": "The last explicit phase health witness, not an inferred replacement"}
            if self.transcript:
                try:
                    info = self.transcript.stat()
                    result["transcript"] = {"path": str(self.transcript), "bytes": info.st_size,
                                            "mtime_ns": info.st_mtime_ns}
                except OSError:
                    result["transcript"] = {"path": str(self.transcript), "exists": False}
            append_json(self.output / "samples.jsonl", result)
            return result

    def loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self.sample()
            except Exception as error:
                append_json(self.output / "sampler_errors.jsonl",
                            {"at": utc(), "error": repr(error)})
            self.stop_event.wait(self.poll)


class Probe:
    def __init__(self, args):
        self.args = args
        self.output = args.output
        self.output.mkdir(parents=True, exist_ok=True)
        (self.output / "commands").mkdir(exist_ok=True)
        self.commands, self.checkpoints = [], []
        self.phase_epochs = []
        self.last_command = 0.0
        self.sampler = None
        self.env = dict(os.environ)
        self.owned = []
        self.launch_candidates = []
        self.isolated_host = None
        self.assertion_checks = []
        source = Path(__file__).resolve()
        identity = {"path": str(source), "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                    "recorded_at": utc()}
        for key, ref in (("commit", "HEAD"), ("tree", "HEAD^{tree}")):
            reply = subprocess.run(["git", "-C", str(source.parents[2]), "rev-parse", ref],
                                   capture_output=True, text=True, timeout=10)
            identity[key] = reply.stdout.strip() if reply.returncode == 0 else None
        write_json(self.output / "probe_source.json", identity)

    def command(self, label: str, words: list[str], payload=None, *, launch=False) -> dict:
        time.sleep(max(0, self.args.poll - (time.monotonic() - self.last_command)))
        number = len(self.commands) + 1
        prefix = self.output / "commands" / f"{number:03d}"
        stdout, stderr = prefix.with_suffix(".stdout"), prefix.with_suffix(".stderr")
        row = {"label": label, "argv": words, "started_at": utc(),
               "stdout": str(stdout), "stderr": str(stderr)}
        if self.sampler:
            row["epoch"] = dict(self.sampler.epoch)
        self.commands.append(row)
        with stdout.open("w") as out, stderr.open("w") as err:
            child = subprocess.Popen(words, cwd=self.args.companion, env=self.env, stdin=subprocess.PIPE,
                                     stdout=out, stderr=err, text=True)
            row["caller_pid"] = child.pid
            if launch and self.sampler:
                self.sampler.launch_output = stdout
            started = time.monotonic()
            try:
                child.communicate(None if payload is None else json.dumps(payload),
                                  timeout=self.args.command_budget)
                row["returncode"] = child.returncode
            except subprocess.TimeoutExpired:
                # No signal, cancellation, semantic retry, or second launch follows a lost reply.
                row["observation"] = "Observer deadline expired; the caller was left running"
                write_json(self.output / "commands.json", self.commands)
                raise TimeoutError(f"Command observation expired; inspect {stdout}") from None
            finally:
                self.last_command = time.monotonic()
                row.update(finished_at=utc(), duration_seconds=round(time.monotonic() - started, 3))
                write_json(self.output / "commands.json", self.commands)
        text = stdout.read_text(errors="replace")
        try:
            value = json.loads(text)
        except ValueError:
            value = None
        return {"command": row, "value": value, "text": text}

    def oc(self, label: str, *words: str, launch=False) -> dict:
        return self.command(label, ["bash", str(self.args.companion / "scripts/oc.sh"), *words],
                            launch=launch)

    def host(self, label: str, method: str, **params) -> dict:
        socket_args = (["--socket-path", self.env["OC_CLAUDE_HOST_SOCKET"]]
                       if self.env.get("OC_CLAUDE_HOST_SOCKET") else [])
        return self.command(label, ["bash", str(self.args.companion / "scripts/claude_host.sh"), *socket_args,
                                   "call", method], params)

    def begin_phase(self, label: str) -> None:
        """Read PID and counter epoch before the phase, rather than carrying them across a restart."""
        reply = self.host(label + " phase health", "health")
        health = reply["value"]
        epoch = {"unavailable": True}
        if isinstance(health, dict):
            epoch = {"host_pid": health.get("host_pid"), "process_witness": health.get("process_witness"),
                     "metrics_since": (health.get("verbs") or {}).get("since"),
                     "source_commit": (health.get("source") or {}).get("commit")}
        with self.sampler.lock:
            if isinstance(health, dict):
                self.sampler.health = health
                self.sampler.root = Path(health["state_root"])
            self.sampler.phase, self.sampler.epoch = label, epoch
        self.phase_epochs.append({"phase": label, "at": utc(), "epoch": epoch,
                                  "health_stdout": reply["command"]["stdout"]})
        write_json(self.output / "phase_epochs.json", self.phase_epochs)

    def census(self, label: str) -> dict:
        table = proc_table()
        rows = [process_details(row) for row in table.values() if is_claude_print(row)]
        ids = sorted({"cc-" + found for row in rows if (found := native_id(row))})
        records, cursor = [], None
        while ids:
            page = self.host(label + " host selection", "list", execution_ids=ids,
                             summary=True, paged=True, cursor=cursor, limit=100)["value"]
            if isinstance(page, list):
                records.extend(page)
                break
            if not isinstance(page, dict):
                break
            records.extend(page.get("records", []))
            if not page.get("has_more"):
                break
            cursor = page["cursor"]
        result = {"at": utc(), "processes": rows, "host_records": records,
                  "parents": [process_details(table[pid], links=False)
                              for pid in sorted({row["ppid"] for row in rows}) if pid in table]}
        write_json(self.output / (label.replace(" ", "_") + ".json"), result)
        return result

    def checkpoint(self, label: str) -> dict:
        self.begin_phase(label)
        local = self.sampler.sample()
        sid = self.sampler.sid
        state = self.oc(label + " seat state", "seat", "state", sid, "--json")
        status = self.oc(label + " Claude status", "claude", "status", sid)
        owner = self.host(label + " native owner record", "state", execution_id=sid)
        record = owner["value"] or {}
        path = record.get("native_transcript_path_expected")
        if path:
            self.sampler.transcript = Path(path)
        self.oc(label + " seat info", "seat", "info", sid)
        self.oc(label + " Claude info", "claude", "info", sid)
        health = self.oc(label + " health counters", "claude", "health", "--json")
        result = {"label": label, "local_at": local["at"], "state": state["value"],
                  "status": status["value"], "record": record, "health": health["value"],
                  "epoch": dict(self.sampler.epoch),
                  "epoch_stable": ((health["value"] or {}).get("verbs", {}).get("since")
                                   == self.sampler.epoch.get("metrics_since")
                                   and "unavailable" not in self.sampler.epoch)}
        self.checkpoints.append(result)
        write_json(self.output / "checkpoints.json", self.checkpoints)
        return result

    def wait_turn(self, label: str) -> None:
        deadline = time.monotonic() + self.args.turn_budget
        self.begin_phase(label)
        while time.monotonic() < deadline:
            reply = self.oc(label + " state observation", "seat", "state",
                            self.sampler.sid, "--json")
            state = reply["value"] or {}
            if state.get("phase") == "done":
                return
            if state.get("phase") in ("attention", "gone"):
                raise RuntimeError(f"Turn did not complete cleanly: {state}")
        raise TimeoutError("Turn observation expired; the session was left untouched")

    def row_counts(self) -> dict:
        result = {}
        for name in ("host.sqlite3", "rows.sqlite3"):
            path = self.sampler.root / name
            counts = {}
            try:
                with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2) as db:
                    tables = db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
                    for (table,) in tables:
                        quoted = '"' + table.replace('"', '""') + '"'
                        columns = db.execute(f"PRAGMA table_info({quoted})").fetchall()
                        if not any(column[1] == "sid" for column in columns):
                            continue
                        deadline = time.monotonic() + 2
                        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
                        try:
                            counts[table] = db.execute(
                                f"SELECT count(*) FROM {quoted} WHERE sid = ?",
                                (self.sampler.sid.removeprefix("cc-"),)).fetchone()[0]
                        except sqlite3.Error as error:
                            counts[table] = {"unavailable": str(error)}
                        finally:
                            db.set_progress_handler(None, 0)
            except sqlite3.Error as error:
                counts["unavailable"] = str(error)
            result[name] = counts
        write_json(self.output / "session_row_counts.json", result)
        return result

    def check(self, name: str, passed: bool, **evidence) -> None:
        self.assertion_checks.append({"name": name, "passed": bool(passed), "evidence": evidence})

    def owned_record(self, session: str) -> dict:
        if session.startswith("cc-"):
            return self.host("Owned Claude record", "state", execution_id=session)["value"] or {}
        # L5 needs stored ownership, not Neon's observing state read.
        with sqlite3.connect((self.sampler.root / "host.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
            row = db.execute("SELECT * FROM agy_sessions WHERE host_uuid=?", (session[4:],)).fetchone()
        return typed_execution(row)

    def remember_owned(self, session: str, backend: str) -> None:
        with self.sampler.lock:
            self.sampler.bound_sessions.add(session)
        if not any(row["session"] == session for row in self.owned):
            self.owned.append({"session": session, "backend": backend, "started_at": utc()})
            write_json(self.output / "owned_sessions.json", self.owned)

    def executions_on_socket(self, backend: str, socket: str) -> list[dict]:
        """Exact launch attribution also finds a discarded native preload attempt."""
        with sqlite3.connect((self.sampler.root / "host.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
            if backend == "claude":
                rows = db.execute("SELECT record FROM sessions WHERE json_extract(record,'$.socket')=?",
                                  (socket,))
                return [json.loads(row[0]) for row in rows]
            rows = db.execute("SELECT * FROM agy_sessions WHERE socket=?", (socket,))
            return [typed_execution(row) for row in rows]

    def discover_owned_launches(self) -> None:
        for launch in self.launch_candidates:
            for record in self.executions_on_socket(launch["backend"], launch["socket"]):
                session = record["execution_id"]
                if session not in launch["before"]:
                    self.remember_owned(session, launch["backend"])
                    witness = record.get("process_witness") or {}
                    if record.get("pid") is not None and witness.get("start_ticks") is not None:
                        with self.sampler.lock:
                            self.sampler.extra_roots[int(record["pid"])] = str(witness["start_ticks"])

    def launch_owned(self, backend: str, socket: str) -> str:
        agent = "quick-haiku55-low" if backend == "claude" else "quick-neon-xhigh"
        self.launch_candidates.append({"backend": backend, "socket": socket,
                                       "before": [row["execution_id"] for row in
                                                  self.executions_on_socket(backend, socket)]})
        try:
            reply = self.oc("Owned " + backend + " launch", "seat", "quick", "--agent", agent,
                            "--socket", socket, "--program", self.args.program, "--no-map", "--no-wait",
                            launch=backend == "claude")
        finally:
            self.discover_owned_launches()
        found = re.search(rf"\b({'cc' if backend == 'claude' else 'agy'}-{UUID})\b", reply["text"])
        if found:
            session = found.group(1)
            self.remember_owned(session, backend)
            if backend == "claude":
                self.sampler.sid = session
            else:
                record = self.owned_record(session)
                witness = record.get("process_witness") or {}
                with self.sampler.lock:
                    self.sampler.extra_roots[int(record["pid"])] = str(witness["start_ticks"])
            self.sampler.sample()
        if not found or reply["command"]["returncode"] != 0:
            raise RuntimeError("The owned launch did not return a successful exact session receipt")
        return session

    def wait_owned_turn(self, session: str) -> dict:
        deadline = time.monotonic() + self.args.turn_budget
        while time.monotonic() < deadline:
            reply = self.oc("Owned turn observation", "seat", "state", session, "--json")
            state = reply["value"] or {}
            if state.get("phase") == "done":
                return self.owned_record(session)
            if state.get("phase") in ("attention", "gone"):
                raise RuntimeError(f"The owned turn did not end cleanly: {state}")
        raise TimeoutError("The owned turn observation budget expired")

    def semantic_inputs(self, record: dict) -> dict:
        """Hash native semantic writes, excluding initialize/readback traffic on warm adoption."""
        path = Path(record["run_dir"]) / "stdin.bin"
        frames = []
        offset = 0
        for line in path.read_bytes().splitlines(keepends=True):
            value = json.loads(line)
            if value.get("type") == "user" or value.get("method") == "session/prompt":
                frames.append({"offset": offset, "sha256": hashlib.sha256(line).hexdigest()})
            offset += len(line)
        return {"path": str(path), "frames": frames}

    def close_owned(self, session: str) -> dict:
        """Normal runtime close, then exact incarnation/tree absence; never a close acknowledgement alone."""
        before = self.owned_record(session)
        self.sampler.sample()  # remember descendants before either runtime closes
        if before.get("owner") != "gone":
            if session.startswith("cc-"):
                note = self.output / "assert_close_note.txt"
                note.write_text("Close the session started by this lifecycle measurement.\n")
                reply = self.oc("Owned Claude close", "seat", "cancel", session, "--note-file", str(note))
            else:
                reply = self.host("Owned Neon close", "antigravity", operation="close",
                                  execution_id=session, generation=before["generation"], only_if_idle=True)
            if reply["command"]["returncode"] != 0:
                raise RuntimeError("The runtime refused the owned normal close; inspect its saved receipt")
        deadline = time.monotonic() + self.args.command_budget
        while time.monotonic() < deadline:
            sample = self.sampler.sample()
            record = self.owned_record(session)
            # During L5 the other owned tree can still be alive; test this
            # generation's root here, and every tracked descendant at final cleanup.
            pid, witness = before.get("pid"), before.get("process_witness") or {}
            table = proc_table()
            gone = (witness.get("boot_id") == BOOT_ID and pid is not None
                    and (pid not in table or table[pid]["start_ticks"] != str(witness.get("start_ticks"))))
            if gone and record.get("owner") == "gone":
                return {"session": session, "generation": before.get("generation"), "gone": True,
                        "process_witness": witness, "sample_at": sample["at"]}
            time.sleep(self.args.poll)
        raise TimeoutError("The owned process exit was not proved within the observation budget")

    def replay_owned(self, session: str) -> list[dict]:
        events, cursor = [], None
        while True:
            page = self.host("Owned Claude event evidence", "replay", execution_id=session,
                             cursor=cursor, limit=500)["value"]
            if not isinstance(page, dict):
                raise RuntimeError("The owned event page was unavailable")
            events.extend(page.get("events", []))
            if not page.get("has_more"):
                return events
            cursor = page["cursor"]

    @staticmethod
    def lock_is_free(path: Path) -> bool:
        with path.open("rb") as stream:
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            return True

    # @beacon[
    #   id=claude-probe@Probe.assert_close,
    #   slice_labels=opc-claude-seats,opc-seat-lifecycle,
    #   kind=ast,
    #   comment=Measure L1 with two native Claude turns or continue saved evidence without resending inputs; keep the original baseline and census drain descriptor lock collection and retained-row checks, identify the installed claude_context_mcp.py helper within the owned census, then resume and close the new generation normally.,
    # ]
    def assert_close(self) -> None:
        """L1: use two native input records, then the same close/retention/resume assertions in either observer leg."""
        continued = getattr(self, "continuation", None)
        if continued:
            baseline = continued["baseline"]
            session, first = continued["session"], continued["first_record"]
            second = self.wait_owned_turn(session)
        else:
            baseline = self.sampler.sample()
            session = self.launch_owned("claude", self.args.socket)
            first = self.wait_owned_turn(session)
            self.oc("Owned second turn", "seat", "resume", session,
                    "--socket", self.args.resume_socket, "--no-wait")
            second = self.wait_owned_turn(session)
        self.check("Two distinct inputs ended in the same native generation",
                   bool(first.get("last_input_uuid"))
                   and first.get("last_input_uuid") != second.get("last_input_uuid")
                   and first.get("generation") == second.get("generation"), first=first.get("last_input_uuid"),
                   second=second.get("last_input_uuid"), generation=second.get("generation"))
        self.check("A fresh installed Claude seat is collectable",
                   second.get("collection_eligible") is True and second.get("collection_refusal") is None,
                   refusal=second.get("collection_refusal"),
                   envelope=(second.get("launch") or {}).get("collector_envelope"))
        transcript = Path(second["native_transcript_path_expected"])
        prefix = transcript.read_bytes()
        counts_before = self.row_counts()
        before_close = self.sampler.sample()
        self.check("Both process censuses were recorded before close",
                   bool(before_close["ancestry_processes"]) and bool(before_close["environment_bound_processes"]),
                   ancestry=before_close["ancestry_processes"],
                   environment=before_close["environment_bound_processes"],
                   comparison=before_close["census_comparison"])
        self.check("The native Claude process and its context helper were observed",
                   any(is_claude_print(row) for row in before_close["processes"])
                    and any(Path(arg).name in ("context_mcp.py", "claude_context_mcp.py")
                           for row in before_close["processes"] for arg in row["argv"]),
                   processes=before_close["processes"])
        self.close_owned(session)
        self.assert_closed_tree("First close", baseline)
        events = self.replay_owned(session)
        write_json(self.output / "assert_host_events.json", events)
        kinds = {event.get("kind") for event in events}
        self.check("Exit and drain witnesses are retained",
                   {"process_exit", "process_drains_settled"} <= kinds, kinds=sorted(kinds))
        rows = self.host("Rows retained after close", "rows", execution_id=session, limit=1)["value"] or {}
        drains_through = max((int(event["cursor"].rsplit(":", 1)[1]) for event in events
                              if event.get("kind") == "process_drains_settled"), default=0)
        self.check("The retained row set is complete after close",
                   rows.get("status") == "complete" and rows.get("source_complete") is True
                   and drains_through > 0 and rows.get("built_through", 0) >= drains_through,
                   status=rows.get("status"), source_complete=rows.get("source_complete"),
                   built_through=rows.get("built_through"), drains_through=drains_through)
        counts_after = self.row_counts()
        self.check("Close preserves receipts results and conversation rows",
                   all(isinstance(counts_before.get(db, {}).get(table), int)
                       and counts_before[db][table] > 0
                       and isinstance(counts_after.get(db, {}).get(table), int)
                       and counts_after[db][table] >= counts_before[db][table]
                       for db, table in (("host.sqlite3", "receipts"), ("host.sqlite3", "results")))
                   and any(isinstance(counts_before.get(db, {}).get("rows"), int)
                           and counts_before[db]["rows"] > 0 for db in counts_before)
                   and all(isinstance(counts_after.get(db, {}).get("rows"), int)
                           and counts_after[db]["rows"] >= value["rows"]
                           for db, value in counts_before.items()
                           if isinstance(value.get("rows"), int) and value["rows"] > 0),
                   before=counts_before, after=counts_after)
        self.check("The closed generation owner lock is free",
                   self.lock_is_free(self.sampler.root / session[3:] / "owner.lock"))
        resumed = self.oc("Owned post-close resume", "seat", "resume", session,
                          "--socket", self.args.resume_socket, "--no-wait")
        third = self.wait_owned_turn(session)
        self.check("The retained conversation resumes as a new generation",
                   resumed["command"]["returncode"] == 0
                   and third.get("native_uuid") == second.get("native_uuid")
                   and third.get("generation", 0) > second.get("generation", 0)
                   and transcript.read_bytes().startswith(prefix),
                   before_generation=second.get("generation"), after_generation=third.get("generation"),
                   transcript_prefix_sha256=hashlib.sha256(prefix).hexdigest())

    def assert_closed_tree(self, label: str, baseline: dict | None) -> None:
        sample = self.sampler.sample()
        self.check(label + ": every recorded descendant is absent", not sample["processes"],
                   remaining=sample["processes"], missing=sample["missing"], boot_id=BOOT_ID)
        self.check(label + ": no defunct child belongs to the host", not sample["host_defunct_children"],
                   defunct=sample["host_defunct_children"])
        if baseline is None:  # L5 specifies native continuity, not a shared-host FD comparison.
            return
        same_host = (sample.get("host") or {}).get("pid") == (baseline.get("host") or {}).get("pid") \
            and (sample.get("host") or {}).get("start_ticks") == (baseline.get("host") or {}).get("start_ticks")
        before_fds = (baseline.get("host") or {}).get("fd_count")
        after_fds = (sample.get("host") or {}).get("fd_count")
        self.check(label + ": host descriptors return to baseline",
                   same_host and type(before_fds) is int and type(after_fds) is int
                   and after_fds <= before_fds and not sample["host_target_fds"],
                   before=before_fds, after=after_fds, target_fds=sample["host_target_fds"],
                   qualification="The shared host's unrelated descriptor changes are recorded, not excused")

    def start_isolated_host(self) -> dict:
        """Start only the throwaway host constructed by L5, never an installed service."""
        log = (self.output / "isolated_host.log").open("ab")
        try:
            self.isolated_host = subprocess.Popen(
                ["bash", str(self.args.companion / "scripts/claude_host.sh"),
                 "--socket-path", self.env["OC_CLAUDE_HOST_SOCKET"],
                 "--state-root", str(self.isolated_root), "serve"],
                cwd=self.args.companion, env=self.env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        finally:
            log.close()
        append_json(self.output / "isolated_hosts.jsonl", {
            "at": utc(), "action": "Started the owned throwaway host", "pid": self.isolated_host.pid,
            "state_root": str(self.isolated_root), "socket": self.env["OC_CLAUDE_HOST_SOCKET"]})
        deadline = time.monotonic() + self.args.command_budget
        while time.monotonic() < deadline:
            reply = self.host("Isolated host readiness", "health")
            health = reply["value"]
            if isinstance(health, dict) and health.get("host_pid") == self.isolated_host.pid:
                return health
        raise TimeoutError("The throwaway host did not publish its own health witness")

    def await_settled_span(self, session: str) -> dict:
        """Read the owned Claude record until the host's own settled span starts, or the settle budget ends."""
        deadline = time.monotonic() + self.args.settle_budget
        observations = []
        while True:
            record = self.owned_record(session)  # command() spaces host calls by the poll interval
            observations.append({"at": utc(), "settled_since": record.get("settled_since"),
                                 "background_level_known": record.get("background_level_known"),
                                 "collection_refusal": record.get("collection_refusal")})
            write_json(self.output / "settled_span_wait.json", observations)
            if record.get("settled_since") is not None or time.monotonic() >= deadline:
                return record

    def stop_isolated_host(self, *, abrupt=False) -> None:
        # Popen owns this child until wait reaps it; no PID search or service stop.
        if abrupt:
            self.isolated_host.kill()
        else:
            self.isolated_host.terminate()
        self.isolated_host.wait(timeout=self.args.command_budget)
        append_json(self.output / "isolated_hosts.jsonl", {
            "at": utc(), "action": ("Abrupt end of the owned throwaway host" if abrupt
                                    else "Graceful departure of the owned throwaway host"),
            "pid": self.isolated_host.pid, "exit_code": self.isolated_host.returncode})

    # @beacon[
    #   id=claude-probe@Probe.assert_restart,
    #   slice_labels=opc-claude-seats,opc-seat-lifecycle,
    #   kind=ast,
    #   comment=L5 on an isolated host: retain one owned Claude and Neon generation across a real warm process replacement, after waiting (bounded) for the old host's own Claude settled span to start so its survival is tested rather than vacuous, then close and resume the same IDs for an abrupt host end during an admitted close; compare OS witnesses settlement and semantic input hashes before ordinary owned-session cleanup.,
    # ]
    def assert_restart(self) -> None:
        """L5: the same two native processes survive an owned warm host replacement without input replay."""
        claude = self.launch_owned("claude", self.args.socket)
        neon = self.launch_owned("antigravity", self.args.neon_socket)
        self.wait_owned_turn(claude)
        self.wait_owned_turn(neon)
        # A never-tasked Claude seat has no settled span until the collector's seed readback (one collection
        # cadence); departing before it would leave the span check with nothing to preserve.
        self.await_settled_span(claude)
        # Capture settlement after both turns, immediately before host departure.
        before = {session: self.owned_record(session) for session in (claude, neon)}
        inputs = {session: self.semantic_inputs(record) for session, record in before.items()}
        old_host = self.sampler.health
        self.sampler.sample()
        self.stop_isolated_host()
        between = proc_table()
        health = self.start_isolated_host()
        with self.sampler.lock:
            self.sampler.health = health
            self.sampler.epoch = {"host_pid": health["host_pid"], "process_witness": health["process_witness"],
                                  "metrics_since": (health.get("verbs") or {}).get("since"),
                                  "source_commit": (health.get("source") or {}).get("commit")}
        # Claude catch-up can issue readbacks; it must not issue semantic inputs.
        self.wait_owned_turn(claude)
        after = {session: self.owned_record(session) for session in (claude, neon)}
        self.check("Only the throwaway host was replaced",
                   old_host["host_pid"] != health["host_pid"]
                   and Path(health["state_root"]) == self.isolated_root,
                   before=old_host["process_witness"], after=health["process_witness"],
                   socket=self.env["OC_CLAUDE_HOST_SOCKET"], state_root=str(self.isolated_root))
        self.check("Both isolated host incarnations ran the same published source",
                   bool((old_host.get("source") or {}).get("commit"))
                   and (old_host.get("source") or {}).get("commit")
                   == (health.get("source") or {}).get("commit"),
                   before=old_host.get("source"), after=health.get("source"))
        for session in (claude, neon):
            prior, current = before[session], after[session]
            pid, witness = prior["pid"], prior["process_witness"]
            observed = between.get(pid) or {}
            self.check("The native generation survived host departure: " + session,
                       witness.get("boot_id") == BOOT_ID and observed.get("state") not in (None, "Z")
                       and observed.get("start_ticks") == str(witness.get("start_ticks"))
                       and current.get("process_witness") == witness
                       and current.get("pid") == pid and current.get("generation") == prior.get("generation"),
                       before=witness, between=observed, after=current.get("process_witness"))
            after_inputs = self.semantic_inputs(current)
            self.check("Warm attachment did not replay semantic input: " + session,
                       bool(inputs[session]["frames"]) and inputs[session] == after_inputs
                       and prior.get("last_input_uuid") == current.get("last_input_uuid"),
                       before=inputs[session], after=after_inputs)
            self.check("The same generation is attached to the replacement host: " + session,
                       current.get("owner") == ("host" if session.startswith("cc-") else "owned"),
                       owner=current.get("owner"), warm=health.get("warm"),
                       antigravity_warm=health.get("antigravity_warm"))
        self.check("Claude's monotonic settled span survives",
                   before[claude].get("settled_since") is not None
                   and before[claude].get("settled_since") == after[claude].get("settled_since"),
                   before=before[claude].get("settled_since"), after=after[claude].get("settled_since"))
        write_json(self.output / "restart_evidence.json", {
            "before": before, "after": after, "semantic_inputs_before": inputs,
            "host_before": old_host, "host_after": health})
        self.assert_abrupt_close((claude, neon), after)

    # @beacon[
    #   id=claude-probe@Probe.assert_abrupt_close,
    #   slice_labels=opc-claude-seats,opc-seat-lifecycle,
    #   kind=ast,
    #   comment=Run L5 second trial on the same owned IDs after native resume: abruptly end only the isolated host while a Claude close is admitted and its native PID still exists, then reconstruct and compare OS owner-lock generation and semantic-input witnesses without replay.,
    # ]
    def assert_abrupt_close(self, sessions: tuple[str, str], prior_trial: dict) -> None:
        """Second L5 trial, using the same owned IDs and new native generations."""
        for session in sessions:
            self.close_owned(session)
        self.assert_closed_tree("Warm trial close", None)
        for session, socket in zip(sessions, (self.args.socket, self.args.neon_socket)):
            resumed = self.oc("Owned abrupt-trial native resume", "seat", "resume", session,
                              "--socket", socket, "--no-wait")
            record = self.wait_owned_turn(session)
            with self.sampler.lock:
                self.sampler.extra_roots[int(record["pid"])] = str(record["process_witness"]["start_ticks"])
            self.check("The abrupt trial resumed the same ID in a new generation: " + session,
                       resumed["command"]["returncode"] == 0
                       and record.get("generation", 0) > prior_trial[session].get("generation", 0))
        before = {session: self.owned_record(session) for session in sessions}
        inputs = {session: self.semantic_inputs(record) for session, record in before.items()}
        self.sampler.sample()
        claude = sessions[0]
        admitted = self.host("Abrupt-trial close admission", "close_input",
                             execution_id=claude, generation=before[claude]["generation"])
        # Read just the exact PID, not a slow census between admission and the
        # abrupt end. A completed close does not satisfy the trial by accident.
        pid = before[claude]["pid"]
        try:
            raw = (Path("/proc") / str(pid) / "stat").read_text()
            fields = raw[raw.rfind(")") + 2:].split()
            at_cut = {"pid": pid, "state": fields[0], "start_ticks": fields[19], "boot_id": BOOT_ID}
        except OSError:
            at_cut = {"pid": pid, "absent": True, "boot_id": BOOT_ID}
        self.stop_isolated_host(abrupt=True)
        self.check("The isolated host ended abruptly during an admitted close",
                   (admitted["value"] or {}).get("status") == "input_close_queued"
                   and at_cut.get("state") not in (None, "Z")
                   and at_cut.get("start_ticks") == before[claude]["process_witness"]["start_ticks"]
                   and self.isolated_host.returncode == -9,
                   admission=admitted, process_at_cut=at_cut, host_exit_code=self.isolated_host.returncode)
        prior_source = self.sampler.health.get("source") or {}
        health = self.start_isolated_host()
        with self.sampler.lock:
            self.sampler.health = health
            self.sampler.epoch = {"host_pid": health["host_pid"], "process_witness": health["process_witness"],
                                  "metrics_since": (health.get("verbs") or {}).get("since"),
                                  "source_commit": (health.get("source") or {}).get("commit")}
        self.check("Abrupt recovery used the same published host source",
                   bool(prior_source.get("commit"))
                   and prior_source.get("commit") == (health.get("source") or {}).get("commit"),
                   before=prior_source, after=health.get("source"))
        self.wait_owned_turn(claude)
        after = {session: self.owned_record(session) for session in sessions}
        table = proc_table()
        for session in sessions:
            prior, current = before[session], after[session]
            witness = prior["process_witness"]
            observed = table.get(prior["pid"])
            same = bool(observed and observed["start_ticks"] == witness["start_ticks"])
            alive = same and observed["state"] != "Z" and witness["boot_id"] == BOOT_ID
            absent = not same and witness["boot_id"] == BOOT_ID
            lock = (self.sampler.root / session[3:] if session.startswith("cc-")
                    else Path(current["run_dir"]))
            lock_free = self.lock_is_free(lock / "owner.lock")
            attached = current.get("owner") == ("host" if session.startswith("cc-") else "owned")
            closed = current.get("owner") == "gone" and lock_free
            self.check("After the abrupt end the new host proves closed or alive: " + session,
                       current.get("generation") == prior.get("generation")
                       and current.get("pid") == prior.get("pid") and current.get("process_witness") == witness
                       and ((alive and attached) or (absent and closed)),
                       os_alive=alive, os_absent=absent, os_process=observed,
                       recorded_owner=current.get("owner"), lock_free=lock_free,
                       process_witness=witness)
            after_inputs = self.semantic_inputs(current)
            self.check("Abrupt recovery replayed no semantic input: " + session,
                       bool(inputs[session]["frames"]) and inputs[session] == after_inputs
                       and prior.get("last_input_uuid") == current.get("last_input_uuid"),
                       before=inputs[session], after=after_inputs)
        write_json(self.output / "abrupt_close_evidence.json", {
            "before": before, "after": after, "semantic_inputs_before": inputs,
            "close_admission": admitted, "process_at_cut": at_cut, "replacement_host": health})

    # @beacon[
    #   id=claude-probe@Probe.run_assertions,
    #   slice_labels=opc-claude-seats,opc-seat-lifecycle,
    #   kind=ast,
    #   comment=Run L1 or isolated L5 and write a JSON verdict with evidence checks owned IDs cleanup and source identity; L5 removes the caller's Claude and Neon session context from the throwaway host's environment and records the names; an explicit L1 continuation restores the saved first-turn record original baseline and recorded incarnations without replay, and names the observer interruption and sampling gap beside the verdict.,
    # ]
    def run_assertions(self) -> dict:
        """One JSON verdict, including cleanup failures and any explicit observer continuation."""
        started, errors, cleanup = utc(), [], []
        baseline = None
        continuation_evidence = None
        inherited_removed = []
        if self.args.assertion == "L5":
            self.isolated_root = self.output / f"isolated-state-{os.getpid()}"
            self.env["OC_CLAUDE_HOST_SOCKET"] = f"/tmp/opencode/re7euz-l5-{os.getpid()}.sock"
            # A service-started host carries no caller session context. Started from a Claude tool shell it
            # would pass names its strip list does not know to every seat, which refuses their collection.
            inherited_removed = sorted(name for name in self.env
                                       if name.startswith(("CLAUDE", "CC_CONTEXT_", "AGY_CONTEXT_")))
            for name in inherited_removed:
                self.env.pop(name)
        try:
            health = (self.start_isolated_host() if self.args.assertion == "L5"
                      else self.host("Initial assertion health", "health")["value"])
            self.sampler = Sampler(self.output, health, self.args.poll)
            baseline = self.sampler.sample()
            if getattr(self.args, "continue_from", None):
                prior = self.args.continue_from
                commands = json.loads((prior / "commands.json").read_text())
                samples = [json.loads(line) for line in (prior / "samples.jsonl").read_text().splitlines()]
                first_read = next(row for row in commands if row["label"] == "Owned Claude record")
                first_record = json.loads(Path(first_read["stdout"]).read_text())
                baseline = samples[0]
                self.continuation = {"baseline": baseline, "first_record": first_record,
                                     "session": first_record["execution_id"]}
                self.sampler.sid = first_record["execution_id"]
                self.owned = json.loads((prior / "owned_sessions.json").read_text())
                for owned in self.owned:
                    self.remember_owned(owned["session"], owned["backend"])
                for sample in samples:
                    for process in sample["processes"]:
                        self.sampler.tracked[process["pid"]] = process["start_ticks"]
                write_json(self.output / "owned_sessions.json", self.owned)
                prior_health = json.loads(Path(commands[0]["stdout"]).read_text())
                self.check("Continuation retained the original host incarnation",
                           prior_health.get("process_witness") == health.get("process_witness"),
                           before=prior_health.get("process_witness"), after=health.get("process_witness"))
                resumed_sample = self.sampler.sample()
                continuation_evidence = {
                    "prior_output": str(prior), "prior_source": json.loads((prior / "probe_source.json").read_text()),
                    "observer_restarted_at": started, "last_sample_before": samples[-1]["at"],
                    "first_sample_after": resumed_sample["at"],
                    "cause": "The shell tool terminated the original observer at its 120-second background timeout",
                    "sampling_qualification": "The gap between observers was not sampled; no uninterrupted sampling is claimed",
                    "continuation_point": "After the second input and before the first close",
                }
                started = commands[0]["started_at"]
                write_json(self.output / "continuation.json", continuation_evidence)
            self.sampler.thread.start()
            if self.args.assertion == "L1":
                self.assert_close()
            else:
                self.assert_restart()
        except Exception as error:
            errors.append({"at": utc(), "error": repr(error)})
        finally:
            if self.sampler:
                self.sampler.discover()
                if self.sampler.sid:
                    self.remember_owned(self.sampler.sid, "claude")
                try:
                    self.discover_owned_launches()
                    # A discarded L5 may have stopped between hosts. Reattach
                    # its own state so ordinary native closes still have an owner.
                    if self.owned and self.isolated_host and self.isolated_host.poll() is not None:
                        self.sampler.health = self.start_isolated_host()
                except Exception as error:
                    errors.append({"at": utc(), "error": repr(error)})
                for owned in self.owned:
                    try:
                        cleanup.append(self.close_owned(owned["session"]))
                    except Exception as error:
                        cleanup.append({"session": owned["session"], "gone": False, "error": repr(error)})
                try:
                    self.assert_closed_tree("Final cleanup", baseline if self.args.assertion == "L1" else None)
                except Exception as error:
                    errors.append({"at": utc(), "error": repr(error)})
                self.sampler.stop_event.set()
                self.sampler.thread.join(timeout=self.args.poll + 5)
            if self.isolated_host and self.isolated_host.poll() is None and all(
                    item["gone"] for item in cleanup):
                try:
                    self.stop_isolated_host()
                    Path(self.env["OC_CLAUDE_HOST_SOCKET"]).unlink(missing_ok=True)
                except Exception as error:
                    errors.append({"at": utc(), "error": repr(error)})
        passed = (not errors and bool(self.assertion_checks)
                  and all(check["passed"] for check in self.assertion_checks)
                  and bool(cleanup) and all(item["gone"] for item in cleanup))
        verdict = {"schema": "session-lifecycle-verdict/1", "measurement": self.args.assertion,
                   "contract": "[ap:E7O4O0] rev 1.1, section 8.2",
                   "started_at": started, "finished_at": utc(), "status": "pass" if passed else "fail",
                   "checks": self.assertion_checks, "sessions": self.owned, "cleanup": cleanup, "errors": errors,
                   "continuation": continuation_evidence,
                   "isolation": {"socket": self.env.get("OC_CLAUDE_HOST_SOCKET"),
                                 "inherited_env_names_removed": inherited_removed,
                                 "state_root": str(self.isolated_root) if self.args.assertion == "L5" else None,
                                 "host_pid": self.isolated_host.pid if self.isolated_host else None,
                                 "host_running": self.isolated_host.poll() is None if self.isolated_host else None},
                   "source": json.loads((self.output / "probe_source.json").read_text())}
        write_json(self.output / "verdict.json", verdict)
        return verdict

    # @beacon[
    #   id=claude-probe@Probe.run,
    #   slice_labels=opc-claude-seats,opc-seat-lifecycle,
    #   kind=ast,
    #   comment=Own the Claude lifecycle measurement entry: dispatch explicit L1 or isolated L5 assertions when requested, otherwise measure quick launch or native reattachment through idle follow-up and normal close with phase epochs process memory descriptors transcript and store evidence; never forget data or signal a native session.,
    # ]
    def run(self) -> dict:
        """Run the requested assertion scenario or the original epoch-tagged owned lifecycle measurement."""
        if getattr(self.args, "assertion", None):
            return self.run_assertions()
        health = self.host("Initial host health", "health")["value"]
        if not isinstance(health, dict):
            raise RuntimeError("Initial host health was unavailable")
        self.sampler = Sampler(self.output, health, self.args.poll)
        self.sampler.thread.start()
        try:
            self.begin_phase("Before launch census")
            baseline = self.census("Before launch census")
            if self.args.operation == "resume":
                self.sampler.sid = self.args.session
                write_json(self.output / "session.json", {"session": self.sampler.sid, "observed_at": utc()})
                self.begin_phase("Owned native reattachment")
                launch = self.oc("Owned native reattachment", "seat", "resume", self.sampler.sid,
                                 "--socket", self.args.socket, "--no-wait")
            else:
                self.begin_phase("Owned quick launch")
                launch = self.oc("Owned quick launch", "seat", "quick", "--agent", "quick-haiku55-low",
                                 "--socket", self.args.socket, "--program", self.args.program,
                                 "--no-map", "--no-wait", launch=True)
            self.sampler.discover()
            if not self.sampler.sid:
                raise RuntimeError("Launch ID was not observed; inspect the saved launch output")
            if launch["command"]["returncode"] != 0:
                raise RuntimeError("Launch did not return success; inspect this exact session without relaunching")
            self.checkpoint("After first input")
            self.wait_turn("First turn")
            self.begin_phase("Idle between turns")
            self.sampler.sample()
            time.sleep(self.args.idle_seconds)
            self.checkpoint("Idle between turns")
            self.begin_phase("Owned second turn")
            resume = self.oc("Owned second turn", "seat", "resume", self.sampler.sid,
                             "--socket", self.args.resume_socket, "--no-wait")
            if resume["command"]["returncode"] != 0:
                raise RuntimeError("Second input did not return success; inspect its saved receipt without resending")
            self.checkpoint("After second input")
            self.wait_turn("Second turn")
            self.checkpoint("Before close")
            note = self.output / "close_note.txt"
            note.write_text("The owned lifecycle probe completed both turns; close this probe seat normally.\n")
            self.begin_phase("Close requested")
            close = self.oc("Owned normal close", "seat", "cancel", self.sampler.sid,
                            "--note-file", str(note))
            closed_at = time.monotonic()
            self.sampler.phase = "Immediately after close acknowledgement"
            self.sampler.sample()
            for offset in self.args.post_close:
                time.sleep(max(0, closed_at + offset - time.monotonic()))
                self.checkpoint(f"After close at {offset:g} seconds")
            replay, cursor = [], None
            while True:
                page = self.host("Owned host events", "replay", execution_id=self.sampler.sid,
                                 cursor=cursor, limit=500)["value"]
                if not isinstance(page, dict):
                    break
                replay.extend(page.get("events", []))
                if not page.get("has_more"):
                    break
                cursor = page["cursor"]
            write_json(self.output / "host_events.json", replay)
            final_health = self.host("Final host health", "health")["value"]
            final_census = self.census("After close census")
            final_sample = self.sampler.sample()
            self.row_counts()
            witnesses = []
            for entry in final_sample["files"] + ([final_sample["transcript"]]
                                                  if final_sample.get("transcript") else []):
                path = Path(entry["path"])
                if path.is_file():
                    with path.open("rb") as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    witnesses.append({"path": str(path), "bytes": path.stat().st_size, "sha256": digest})
            write_json(self.output / "file_witnesses.json", witnesses)
            comparable = (isinstance(final_health, dict)
                          and health.get("process_witness") == final_health.get("process_witness")
                          and (health.get("verbs") or {}).get("since")
                          == (final_health.get("verbs") or {}).get("since"))
            result = {"session": self.sampler.sid, "host_source": health.get("source"),
                      "host_pid": health["host_pid"], "baseline_processes": len(baseline["processes"]),
                      "final_processes": len(final_census["processes"]), "close": close["command"],
                      "initial_health": health, "final_health": final_health,
                      "counter_windows_comparable": comparable,
                      "counter_qualification": ("One host incarnation and one counter epoch" if comparable else
                                               "Changed or unavailable host incarnation; do not subtract counters"),
                      "native_counts": self.sampler.tape.counts, "final_processes_owned": final_sample["processes"],
                      "output": str(self.output), "finished_at": utc()}
            write_json(self.output / "result.json", result)
            return {key: result[key] for key in ("session", "host_pid", "baseline_processes",
                                                "final_processes", "native_counts", "output", "finished_at")}
        finally:
            self.sampler.stop_event.set()
            self.sampler.thread.join(timeout=self.args.poll + 5)
            self.sampler.sample()


# @beacon[
#   id=claude-probe@main,
#   slice_labels=opc-claude-seats,opc-seat-lifecycle,
#   kind=ast,
#   comment=Entry point for Claude lifecycle measurements a read-only census L1 assertions with explicit saved-evidence continuation or isolated L5; writes a JSON verdict and records an L1 observer gap without resending prior inputs, while every L5 child uses its isolated socket.,
# ]
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("operation", choices=("run", "resume", "census"))
    parser.add_argument("--assert", dest="assertion", choices=("L1", "L5"),
                        help="run the requested section 8.2 measurement and write verdict.json")
    parser.add_argument("--companion", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--program")
    parser.add_argument("--socket")
    parser.add_argument("--resume-socket")
    parser.add_argument("--session", help="exact owned seat ID for native reattachment")
    parser.add_argument("--neon-socket", help="the trivial Neon assignment used only by isolated L5")
    parser.add_argument("--continue-from", type=Path,
                        help="continue L1 after the second input from an interrupted run's saved evidence")
    parser.add_argument("--not-before", help="ISO timestamp of the measurement validity boundary")
    parser.add_argument("--poll", type=float, default=5)
    parser.add_argument("--idle-seconds", type=float, default=30)
    parser.add_argument("--command-budget", type=float, default=540)
    parser.add_argument("--turn-budget", type=float, default=540)
    parser.add_argument("--settle-budget", type=float, default=240,
                        help="L5: longest wait for the old host's Claude settled span (one 180 s collection cadence)")
    parser.add_argument("--post-close", type=float, nargs="+", default=(0, 30, 120, 600))
    args = parser.parse_args()
    if args.operation in ("run", "resume") and not all((args.program, args.socket, args.resume_socket)):
        parser.error("run and resume need --program, --socket, and --resume-socket")
    if args.operation == "resume" and not args.session:
        parser.error("resume needs --session")
    if args.assertion and args.operation != "run":
        parser.error("--assert is a fresh run, not a census or a pre-existing session resume")
    if args.assertion == "L5" and not args.neon_socket:
        parser.error("L5 needs --neon-socket")
    if args.continue_from and args.assertion != "L1":
        parser.error("--continue-from is the saved-evidence continuation of L1")
    if args.not_before:
        boundary = datetime.fromisoformat(args.not_before.replace("Z", "+00:00")).timestamp()
        time.sleep(max(0, boundary - time.time()))
    probe = Probe(args)
    try:
        if args.assertion:
            verdict = probe.run()
            print(json.dumps({"status": verdict["status"], "verdict": str(args.output / "verdict.json")}))
            return 0 if verdict["status"] == "pass" else 1
        if args.operation == "census":
            result = probe.census("Read only census")
            print(json.dumps({"processes": len(result["processes"]), "output": str(args.output)}))
        else:
            print(json.dumps(probe.run(), indent=2))
        return 0
    except Exception as error:
        write_json(args.output / "interrupted.json", {"at": utc(), "error": repr(error),
                   "session": probe.sampler.sid if probe.sampler else None,
                   "observation": "No session signal, semantic retry, service restart, or forget was issued"})
        print(f"Probe stopped: {error}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
