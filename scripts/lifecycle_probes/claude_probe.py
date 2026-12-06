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
"""

from __future__ import annotations

import argparse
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
            selected = roots | {pid for pid, start in self.tracked.items()
                                if pid in table and table[pid]["start_ticks"] == start}
            while True:
                expanded = selected | {pid for pid, row in table.items() if row["ppid"] in selected}
                if expanded == selected:
                    break
                selected = expanded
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
            child = subprocess.Popen(words, cwd=self.args.companion, stdin=subprocess.PIPE,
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
        return self.command(label, ["bash", str(self.args.companion / "scripts/claude_host.sh"),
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

    # @beacon[
    #   id=claude-probe@Probe.run,
    #   slice_labels=opc-claude-seats,opc-seat-lifecycle,
    #   kind=ast,
    #   comment=Measure quick launch or native reattachment of one owned Haiku seat through idle follow-up and normal close; reread and tag host epochs before each phase and preserve native process memory descriptor transcript and store evidence without signalling or forgetting.,
    # ]
    def run(self) -> dict:
        """Run an owned lifecycle or reattachment with explicit phase epochs and exact input receipts."""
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
#   comment=Entry point for an owned Claude lifecycle measurement or a read-only process and host census; writes only explicit evidence files outside runtime stores and uses published launchers for host operations.,
# ]
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("operation", choices=("run", "resume", "census"))
    parser.add_argument("--companion", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--program")
    parser.add_argument("--socket")
    parser.add_argument("--resume-socket")
    parser.add_argument("--session", help="exact owned seat ID for native reattachment")
    parser.add_argument("--not-before", help="ISO timestamp of the measurement validity boundary")
    parser.add_argument("--poll", type=float, default=5)
    parser.add_argument("--idle-seconds", type=float, default=30)
    parser.add_argument("--command-budget", type=float, default=540)
    parser.add_argument("--turn-budget", type=float, default=540)
    parser.add_argument("--post-close", type=float, nargs="+", default=(0, 30, 120, 600))
    args = parser.parse_args()
    if args.operation in ("run", "resume") and not all((args.program, args.socket, args.resume_socket)):
        parser.error("run and resume need --program, --socket, and --resume-socket")
    if args.operation == "resume" and not args.session:
        parser.error("resume needs --session")
    if args.not_before:
        boundary = datetime.fromisoformat(args.not_before.replace("Z", "+00:00")).timestamp()
        time.sleep(max(0, boundary - time.time()))
    probe = Probe(args)
    try:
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
