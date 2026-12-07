#!/usr/bin/env python3
"""Measure one owned OpenCode seat without changing the service or other seats.

Run this measurement in the background. Supply two existing probe sockets whose
tasks finish a turn, for example a short foreground sleep followed by an OK.
The script launches through oc.sh, waits through oc.sh, resumes through oc.sh,
and explicitly tears down its allocated session through oc_client.oc_delete,
the same DELETE path used by oc_sessions._delete and History's trim executor.
Ordinary seat completion does NOT call that deleter.

Example:
  python3 scripts/lifecycle_probes/opencode_probe.py run \
    --repo /absolute/path/to/opencode-companion --out /absolute/scratch/evidence \
    --program '[ap:PROGRAM]' --first-socket '[ap:FIRST]' \
    --second-socket '[ap:SECOND]'

Only run creates or deletes a seat, and it only deletes the ID returned by its
own launch receipt. census is read only. SQLite connections use mode=ro.
No credential API, restart, signal, store write, or production change is used.
Raw measurements belong outside Git. Shared process changes are not attributed
to the probe: only an exact OPENCODE_SESSION_ID environment value identifies a
tool process as belonging to the measured session.

L2 of [ap:E7O4O0] rev 1.1, section 8.2:
  python3 scripts/lifecycle_probes/opencode_probe.py run --assert \
    --repo /absolute/path/to/opencode-companion --out /absolute/scratch/L2 \
    --program '[ap:PROGRAM]' --first-socket '[ap:FIRST]' \
    --second-socket '[ap:SECOND]' --archive-socket '[ap:ARCHIVE]'

The first two sockets finish short turns without writing reports. The archive
socket runs a foreground sleep of 120 seconds before finishing, leaving time to
observe an archived execution. Assertion mode starts two ordinary GPT seats,
creates one native background shell on the first, and writes verdict.json.
It deletes every allocated session in finally, including on a failed run, and
checks GET 404 and zero native rows. It records retained usage, proxy summaries,
receipts and shell files separately; these are not a conversation archive.

For an interrupted driver whose first session was already collected and deleted,
run --assert --assert-continue with the same output directory and sockets. This
reads interrupted-verdict.json and starts only the remaining archive session.
The original interruption remains a failed verdict; no turn is replayed and no
unobserved canonical state is invented.

Run --assert --assert-archive-only in a separate output directory to measure
only the archive case on one newly allocated session. Earlier verdicts are not
read or rewritten. Native session.update acknowledges archive with HTTP 204.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request


def utc():
    return datetime.now(timezone.utc).isoformat()


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def file_size(path):
    try:
        stat = path.stat()
        return {"path": str(path), "bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns}
    except OSError as error:
        return {"path": str(path), "error": type(error).__name__}


def database(path):
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    con.execute("PRAGMA query_only=ON")
    deadline = time.monotonic() + 60
    con.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
    return con


def store_sample(path, sid=None):
    """Count native rows and serialized payload bytes, never claimed as page ownership."""
    with closing(database(path)) as con:
        result = {
            "files": [file_size(Path(str(path) + suffix)) for suffix in ("", "-wal", "-shm")],
            "session_count": con.execute("SELECT count(*) FROM session_v2").fetchone()[0],
            "page_size": con.execute("PRAGMA page_size").fetchone()[0],
            "page_count": con.execute("PRAGMA page_count").fetchone()[0],
            "freelist_count": con.execute("PRAGMA freelist_count").fetchone()[0],
        }
        if sid:
            counts = {}
            for table, key, payload in (
                ("session_v2", "id", "metadata"),
                ("session_message", "session_id", "data"),
                ("session_part", "session_id", "data"),
                ("session_inbox", "session_id", "payload"),
                ("event", "aggregate_id", "data"),
                ("event_sequence", "aggregate_id", None),
                ("job", "session_id", "output"),
                ("blob_ref", "session_id", None),
                ("instruction_entry", "session_id", "value"),
                ("instruction_state", "session_id", "current_values"),
            ):
                size = f"coalesce(sum(length(cast({payload} AS blob))),0)" if payload else "0"
                row = con.execute(f"SELECT count(*), {size} FROM {table} WHERE {key}=?", (sid,)).fetchone()
                counts[table] = {"rows": row[0], "payload_bytes": row[1]}
            result["target_rows"] = counts
            result["target_event_types"] = dict(con.execute(
                "SELECT type,count(*) FROM event WHERE aggregate_id=? GROUP BY type", (sid,)))
            result["target_message_types"] = dict(con.execute(
                "SELECT type,count(*) FROM session_message WHERE session_id=? GROUP BY type", (sid,)))
        return result


# @beacon[
#   id=opc-lifecycle-probes@opencode_census,
#   slice_labels=opc-seat-lifecycle,
#   kind=ast,
#   comment=Read native OpenCode session counts payload sizes storage paths and History trim receipts without opening a writable store or printing credentials.,
# ]
def census(data_root, history_path):
    """A read-only fleet census; payload bytes and physical file bytes stay separate."""
    path = data_root / "opencode.db"
    result = {"at": utc(), "native_store": store_sample(path)}
    with closing(database(path)) as con:
        result["native_store"]["session_clocks"] = dict(zip(
            ("oldest_created_ms", "newest_created_ms", "archived", "suspended", "busy_clock_newer_than_idle"),
            con.execute(
                "SELECT min(time_created),max(time_created),sum(time_archived IS NOT NULL),"
                "sum(time_suspended IS NOT NULL),sum(coalesce(time_busy,0)>coalesce(time_idle,0)) "
                "FROM session_v2").fetchone()))
        result["native_store"]["tables"] = {}
        for table, payload in (("session_v2", "metadata"), ("session_message", "data"),
                               ("session_part", "data"), ("event", "data"), ("blob", "data")):
            rows, size = con.execute(
                f"SELECT count(*),coalesce(sum(length(cast({payload} AS blob))),0) FROM {table}").fetchone()
            result["native_store"]["tables"][table] = {"rows": rows, "payload_bytes": size}
    result["storage_directories"] = []
    for child in sorted(data_root.iterdir()):
        if child.is_dir():
            measured = subprocess.run(["du", "-sb", str(child)], capture_output=True, text=True, timeout=60)
            result["storage_directories"].append(
                {"path": str(child), "du_exit": measured.returncode, "du": measured.stdout.strip()})
        else:
            result["storage_directories"].append(file_size(child))
    if history_path.exists():
        with closing(database(history_path)) as con:
            result["history"] = {
                "path": str(history_path),
                "backend_counts": [list(row) for row in con.execute(
                    "SELECT backend,count(*),sum(pruned_at IS NOT NULL) FROM sessions GROUP BY backend")],
                "opencode_last_trim_ms": con.execute(
                    "SELECT max(pruned_at) FROM sessions WHERE backend='opencode'").fetchone()[0],
            }
    return result


def process_table():
    result = {}
    boot = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                if line.startswith("btime "))
    ticks_per_second = os.sysconf("SC_CLK_TCK")
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            stat = (entry / "stat").read_text()
            fields = stat[stat.rfind(")") + 2:].split()
            command = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
            result[int(entry.name)] = {
                "pid": int(entry.name), "ppid": int(fields[1]), "state": fields[0],
                "start_ticks": int(fields[19]),
                "start_epoch_s": boot + int(fields[19]) / ticks_per_second,
                "threads": int(fields[17]), "cmdline": command,
            }
        except (OSError, ValueError, IndexError):
            continue
    return result


def process_sample(service_pid, proxy_pid, sid, tracked, parents):
    """Include witnessed shared tool parents even when outside the service tree."""
    table = process_table()
    selected = {pid for pid in (service_pid, proxy_pid) if pid in table}
    while True:
        children = {pid for pid, row in table.items() if row["ppid"] in selected}
        if children <= selected:
            break
        selected |= children
    owned = set()
    for pid in table:
        if not sid:
            break
        try:
            if f"OPENCODE_SESSION_ID={sid}".encode() in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
                owned.add(pid)
                tracked[pid] = table[pid]["start_ticks"]
        except OSError:
            pass
    # The persistent PTY daemon is not necessarily a child of the service.
    # Retain only a witnessed immediate parent, not its other session children.
    for pid in owned:
        parent = table[pid]["ppid"]
        if parent > 1 and parent in table and parent not in owned and parent not in selected:
            parents[parent] = table[parent]["start_ticks"]
    selected |= owned | {pid for pid, ticks in tracked.items()
                         if pid in table and table[pid]["start_ticks"] == ticks}
    selected |= {pid for pid, ticks in parents.items()
                 if pid in table and table[pid]["start_ticks"] == ticks}
    rows = []
    for pid in sorted(selected):
        row = table[pid]
        root = Path(f"/proc/{pid}")
        row["attribution"] = ("target session environment" if pid in owned else
                              "shared target parent" if pid in parents else "shared process tree")
        row["memory_kib"] = {}
        try:
            for line in (root / "smaps_rollup").read_text().splitlines():
                key, _, value = line.partition(":")
                if key in ("Rss", "Pss", "Private_Clean", "Private_Dirty", "Swap"):
                    row["memory_kib"][key] = int(value.split()[0])
        except OSError as error:
            row["memory_error"] = type(error).__name__
        try:
            fds = list((root / "fd").iterdir())
            row["fd_count"] = len(fds)
            links = []
            for fd in fds:
                try:
                    link = os.readlink(fd)
                    if link.startswith(("socket:", "/tmp/", "/dev/pts/")):
                        links.append({"fd": int(fd.name), "target": link})
                except OSError:
                    pass
            row["socket_and_temp_fds"] = links
            row["cwd"] = os.readlink(root / "cwd")
        except OSError as error:
            row["fd_error"] = type(error).__name__
        rows.append(row)
    return {"processes": rows, "target_pids": sorted(owned),
            "tracked_target_pids_absent": [pid for pid, ticks in tracked.items()
                                           if pid not in table or table[pid]["start_ticks"] != ticks],
            "zombies": [row["pid"] for row in rows if row["state"] == "Z"]}


class Probe:
    def __init__(self, args):
        self.args = args
        self.out = args.out
        self.out.mkdir(parents=True, exist_ok=True)
        sys.path.insert(0, str(args.repo / "scripts"))
        from oc_client import oc_delete, oc_get, oc_messages, oc_request, oc_running_shells
        self.delete = oc_delete
        self.get = oc_get
        self.messages = oc_messages
        self.request = oc_request
        self.shells = oc_running_shells
        self.sid = None
        self.owned_ids = []
        self.tracked = {}
        self.parents = {}
        self.shell_ids = set()
        self.external_paths = set()
        self.current_epoch = None
        self.started = time.monotonic()
        self.sequence = 0

    def record(self, kind, value):
        row = {"at": utc(), "elapsed_s": round(time.monotonic() - self.started, 3),
               "kind": kind, "host_epoch": self.current_epoch, **value}
        with (self.out / "timeline.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    def host_epoch(self):
        """Read typed host identity and the metrics epoch; never infer either from prose."""
        from oc_backend import HostConnection, host_socket
        try:
            health = HostConnection(host_socket()).call("health", wait=False)
            self.current_epoch = {
                "observed_at": utc(), "host_pid": health["host_pid"],
                "metrics_since": health["verbs"]["since"],
                "process_witness": health.get("process_witness"),
                "source": health.get("source"), "verbs": health["verbs"],
            }
        except Exception as error:
            self.current_epoch = {"observed_at": utc(), "error": type(error).__name__}
        return self.current_epoch

    def phase_epoch(self, phase):
        return self.record("phase epoch", {"phase": phase, "epoch": self.host_epoch()})

    def command(self, *args, timeout=90):
        start = time.monotonic()
        command = ["bash", str(self.args.repo / "scripts/oc.sh"), *args]
        env = None
        if getattr(self.args, "assert_mode", False):
            # The launcher's existing pre-create receipt pins an ID even if its
            # HTTP reply is lost. Keep this run's receipts in its own evidence.
            env = {**os.environ, "OC_FIRST_INPUT_DIR": str(self.out / "first-inputs")}
        try:
            result = subprocess.run(command, cwd=self.args.repo, env=env,
                                    capture_output=True, text=True, timeout=timeout)
            value = {"argv": command, "exit": result.returncode, "stdout": result.stdout, "stderr": result.stderr}
        except subprocess.TimeoutExpired as error:
            def text(value):
                return value.decode(errors="replace") if isinstance(value, bytes) else (value or "")
            value = {"argv": command, "exit": None, "error": "observer command timed out",
                     "stdout": text(error.stdout), "stderr": text(error.stderr)}
        value["duration_s"] = round(time.monotonic() - start, 3)
        self.record("command", value)
        return value

    def owned_inputs(self):
        """Recover only IDs recorded by this run's launcher before native create."""
        if getattr(self.args, "assert_mode", False):
            for path in sorted((self.out / "first-inputs").glob("*.json")):
                row = json.loads(path.read_text(encoding="utf-8"))
                if row.get("backend") == "opencode" and row.get("socket") == self.args.first_socket:
                    sid = row["session"]
                    if sid not in self.owned_ids:
                        self.owned_ids.append(sid)
                    self.external_paths.add(path)

    def proxy(self):
        query = "?session=" + urllib.parse.quote(self.sid) if self.sid else ""
        try:
            with urllib.request.urlopen(self.args.proxy_url + "/_proxy/status" + query, timeout=10) as reply:
                return json.load(reply)
        except Exception as error:
            return {"error": type(error).__name__}

    def native(self):
        code, session = self.request("GET", f"/api/session/{self.sid}", timeout=15)
        active = self.get("/api/session/active", timeout=15)
        result = {"session_http": code, "session": session, "active": active.get(self.sid),
                  "active_count": len(active)}
        if code == 200:
            result["inbox"] = self.get(f"/api/session/{self.sid}/inbox", timeout=15)
            location = session.get("location") or {}
            result["own_running_shells"] = self.shells(directories=[location["directory"]], timeout=10).get(self.sid, [])
            for shell in result["own_running_shells"]:
                if isinstance(shell.get("id"), str):
                    self.shell_ids.add(shell["id"])
                if isinstance(shell.get("file"), str):
                    self.external_paths.add(Path(shell["file"]))
        return result

    def observe(self, label, info=False):
        self.sequence += 1
        epoch_before = self.host_epoch()
        native = self.native() if self.sid else None
        proxy = self.proxy()
        processes = process_sample(self.service_pid, proxy.get("pid"), self.sid, self.tracked, self.parents)
        storage = store_sample(self.args.data_root / "opencode.db", self.sid)
        state = self.command("seat", "state", self.sid, "--json") if self.sid else None
        detail = self.command("seat", "info", self.sid) if self.sid and info else None
        after = self.native() if self.sid else None
        if self.sid:
            self.external_paths.add(
                Path.home() / ".local/state/opencode-companion/first-inputs" / f"{self.sid}.json")
        for shell_id in self.shell_ids:
            self.external_paths.update((self.args.data_root / "shell").glob(f"*/{shell_id}.*"))
        epoch_after = self.host_epoch()
        identity = lambda epoch: (epoch.get("host_pid"), epoch.get("metrics_since"))
        return self.record("sample", {
            "label": label, "native_before": native, "belief": state, "info": detail,
            "native_after": after, "processes": processes, "storage": storage, "proxy": proxy,
            "external_artifacts": [file_size(path) for path in sorted(self.external_paths)],
            "host_epoch_before": epoch_before, "host_epoch_after": epoch_after,
            "same_host_epoch": (identity(epoch_before) == identity(epoch_after)
                                if "error" not in epoch_before and "error" not in epoch_after else None),
        })

    def wait_turn(self, label):
        self.phase_epoch(label)
        wait_path = self.out / f"{label}.wait.txt"
        with wait_path.open("w", encoding="utf-8") as log:
            waiter = subprocess.Popen(
                ["bash", str(self.args.repo / "scripts/oc.sh"), "seat", "wait",
                 self.sid, "--max", str(self.args.turn_timeout)],
                cwd=self.args.repo, stdout=log, stderr=subprocess.STDOUT)
            self.record("wait armed", {"label": label, "pid": waiter.pid, "path": str(wait_path)})
            deadline = time.monotonic() + self.args.turn_timeout + 30
            while waiter.poll() is None:
                self.observe(label + " running")
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"The {label} waiter has not returned; see {wait_path}")
                time.sleep(self.args.poll)
            self.record("wait returned", {"label": label, "exit": waiter.returncode, "path": str(wait_path)})
            self.observe(label + " ended", info=True)
            save(self.out / f"{label}.messages.json", self.messages(self.sid))
            if waiter.returncode:
                raise RuntimeError(f"The {label} wait returned {waiter.returncode}; retain the owned session for inspection")

    def launch(self):
        self.phase_epoch("launch")
        result = self.command(
            "seat", "quick", "--agent", "quick-sol61-low", "--program", self.args.program,
            "--socket", self.args.first_socket, "--no-wait", "--json", timeout=180)
        receipts = []
        for line in result.get("stdout", "").splitlines():
            try:
                value = json.loads(line)
                if isinstance(value, dict) and value.get("receipt") == 1:
                    receipts.append(value)
            except ValueError:
                pass
        receipt = receipts[-1] if receipts else {}
        # Allocation receipts can precede a failed ignition or observer timeout.
        # Assertion mode must also close those exact owned sessions.
        self.owned_ids = list(dict.fromkeys(
            [*self.owned_ids, *(r["session"] for r in receipts if r.get("session"))]))
        self.sid = receipt.get("session")
        save(self.out / "launch.json", {"command": result, "receipt": receipt})
        if not self.sid or receipt.get("outcome") != "ok":
            raise RuntimeError("Launch outcome is unavailable; reconcile launch.json before another run")
        print(f"Owned probe session: {self.sid}", flush=True)


# @beacon[
#   id=opc-lifecycle-probes@run_opencode_probe,
#   slice_labels=opc-seat-lifecycle,
#   kind=ast,
#   comment=Launch one owned ordinary GPT seat through oc.sh tag phases and samples with typed host PID and metrics epochs observe two turns and idle then DELETE through the existing API and measure surviving rows processes shared tool parents RAM fds and proxy state.,
# ]
def run_probe(probe):
    """Two real turns, an idle interval, explicit teardown, and timed aftercare."""
    args = probe.args
    if args.not_before is not None:
        time.sleep(max(0, args.not_before - time.time()))
    probe.phase_epoch("before launch census")
    info = probe.get("/api/info", timeout=15)
    probe.service_pid = info["pid"]
    probe.record("service", info)
    probe.command("claude", "health", timeout=60)
    before = census(args.data_root, args.history)
    before["host_epoch"] = probe.current_epoch
    before["host_epoch_after"] = probe.host_epoch()
    save(probe.out / "census.before.json", before)
    probe.observe("before launch")
    probe.launch()
    probe.observe("after launch", info=True)
    probe.wait_turn("first turn")
    time.sleep(args.idle_seconds)
    probe.observe("idle before resume", info=True)
    probe.phase_epoch("resume")
    resume = probe.command("seat", "resume", probe.sid, "--socket", args.second_socket,
                           "--no-wait", "--json", timeout=180)
    save(probe.out / "resume.json", resume)
    if resume["exit"] != 0:
        raise RuntimeError("Resume failed; retain the owned session for inspection")
    probe.observe("after resume", info=True)
    probe.wait_turn("second turn")
    probe.observe("before explicit delete", info=True)
    probe.phase_epoch("delete")
    # The allocated ID above is the only deletion target. No fleet prune is run.
    code, answer = probe.delete(probe.sid)
    closed = time.monotonic()
    probe.record("explicit delete", {"session": probe.sid, "http": code, "answer": answer,
                                    "path": "oc_client.oc_delete -> DELETE /api/session/{id}"})
    for offset in args.post_close:
        time.sleep(max(0, closed + offset - time.monotonic()))
        probe.observe(f"after delete {offset} seconds", info=True)
    probe.command("claude", "health", timeout=60)
    probe.phase_epoch("aftercare census")
    after = census(args.data_root, args.history)
    after["host_epoch"] = probe.current_epoch
    after["host_epoch_after"] = probe.host_epoch()
    save(probe.out / "census.after.json", after)
    probe.record("finished", {"session": probe.sid, "delete_http": code})
    return 0 if code in (200, 204) else 1


def retained_artifacts(probes):
    """List target diagnostic remnants without copying unrelated log contents."""
    sessions = {sid for probe in probes for sid in probe.owned_ids}
    state = Path.home() / ".local/state"
    from usage_db_sources import tap_files
    paths = [*tap_files(state / "opencode-companion"),
             *sorted((state / "opencode-payload-proxy").glob("requests.jsonl*"))]
    logs = []
    for path in paths:
        row = {**file_size(path), "attribution": "exact session ID bytes in a retained log line",
               "sessions": {sid: {"rows": 0, "bytes": 0} for sid in sorted(sessions)}}
        if path.exists():
            with path.open("rb") as stream:
                for line in stream:
                    for sid in sessions:
                        if sid.encode() in line:
                            row["sessions"][sid]["rows"] += 1
                            row["sessions"][sid]["bytes"] += len(line)
        logs.append(row)
    paths = {path for probe in probes for path in probe.external_paths}
    paths.update(state / "opencode-companion/first-inputs" / f"{sid}.json" for sid in sessions)
    return {"logs": logs, "files": [file_size(path) for path in sorted(paths)]}


# @beacon[
#   id=opc-lifecycle-probes@assert_opencode_truth,
#   slice_labels=opc-seat-lifecycle,
#   kind=ast,
#   comment=Measure L2 or its separately labelled one-session archive case: native archive acknowledges with 204 before active versus adapter-gone comparison and DELETE proof; interrupted-run continuation preserves the first session's evidence and original failure without replay.,
# ]
def run_assertions(probe):
    """Execute L2, continue its interrupted archive stage, or measure the archive case alone."""
    from copy import copy

    archive_only = bool(getattr(probe.args, "assert_archive_only", False))
    verdict = {"measurement": "L2", "contract": "[ap:E7O4O0] rev 1.1, section 8.2",
               "scenario": "archive case only" if archive_only else "full L2",
               "started_at": utc(), "status": "failed", "checks": [], "sessions": [],
               "cleanup": [], "retained_artifacts": None, "error": None,
               "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    probes = [probe]
    closed = set()

    def check(name, passed, evidence):
        verdict["checks"].append({"name": name, "passed": bool(passed), "evidence": evidence})
        if not passed:
            raise AssertionError(name)

    def belief(sample):
        result = sample["belief"]
        if result["exit"] != 0:
            raise RuntimeError("The canonical seat state command failed: " + str(result))
        # The command's --json mode emits a single typed seat-state/1 object.
        return json.loads(result["stdout"])

    def idle(target, label, previous=None):
        deadline = time.monotonic() + target.args.turn_timeout
        while True:
            native = target.native()
            messages = target.messages(target.sid)
            last = messages[-1] if messages else {}
            if (native["session_http"] == 200 and native["active"] is None and not native["inbox"]
                    and last.get("type") == "idle" and last.get("id") != previous):
                save(target.out / f"{label}.messages.json", messages)
                target.record("typed idle", {"label": label, "session": target.sid, "idle": last})
                check(label, last.get("outcome") == "succeeded", last)
                return last
            if time.monotonic() >= deadline:
                raise TimeoutError("No fresh typed idle message for " + label)
            time.sleep(target.args.poll)

    def close(target):
        try:
            target.owned_inputs()
        except Exception as error:
            verdict["error"] = {"type": type(error).__name__, "detail": str(error),
                                "operation": "Read this run's pre-create receipts"}
        for sid in target.owned_ids:
            if sid in closed:
                continue
            row = {"session": sid}
            verdict["cleanup"].append(row)
            try:
                http, _ = target.request("GET", f"/api/session/{sid}", timeout=15)
                if http != 404:
                    row["delete_http"], row["delete_reply"] = target.delete(sid)
                row["session_http"], _ = target.request("GET", f"/api/session/{sid}", timeout=15)
                row["target_rows"] = store_sample(
                    target.args.data_root / "opencode.db", sid)["target_rows"]
                row["gone"] = (row["session_http"] == 404 and
                               all(item["rows"] == 0 for item in row["target_rows"].values()))
                target.record("assertion cleanup", row)
                if row["gone"]:
                    closed.add(sid)
            except Exception as error:
                row["gone"] = False
                row["error"] = {"type": type(error).__name__, "detail": str(error)}

    try:
        if probe.args.not_before is not None:
            time.sleep(max(0, probe.args.not_before - time.time()))
        service = probe.get("/api/info", timeout=15)
        probe.service_pid = service["pid"]
        verdict["service_before"] = service
        probe.record("assertion service", service)
        if getattr(probe.args, "assert_continue", False):
            prior_path = probe.out / "interrupted-verdict.json"
            prior = json.loads(prior_path.read_text(encoding="utf-8"))
            verdict.update(started_at=prior["started_at"], checks=list(prior["checks"]),
                           cleanup=list(prior["cleanup"]), error=prior["error"],
                           continued_from=str(prior_path), interruption=prior["error"],
                           original_script_sha256=prior["script_sha256"],
                           continuation_started_at=utc(),
                           not_measured=["Second-turn canonical state sample"])
            probe.owned_inputs()
            check("Continuation uses only the first session's existing allocation",
                  len(probe.owned_ids) == 1 and probe.owned_ids == prior["sessions"],
                  {"receipts": probe.owned_ids, "prior_sessions": prior["sessions"]})
            probe.sid = probe.owned_ids[0]
            closed.update(row["session"] for row in prior["cleanup"] if row.get("gone"))
            for row in prior["retained_artifacts"]["files"]:
                probe.external_paths.add(Path(row["path"]))
            recovered = prior["recovered_second_turn"]
            check("Recovered history records two distinct succeeded native turns",
                  len(recovered) == 2 and recovered[0]["id"] != recovered[1]["id"] and
                  all(row.get("type") == "idle" and row.get("outcome") == "succeeded" for row in recovered),
                  recovered)
            http, _ = probe.request("GET", f"/api/session/{probe.sid}", timeout=15)
            counts = store_sample(probe.args.data_root / "opencode.db", probe.sid)["target_rows"]
            check("First session remains absent before the archive continuation",
                  probe.sid in closed and http == 404 and all(row["rows"] == 0 for row in counts.values()),
                  {"session": probe.sid, "http": http, "target_rows": counts})
            check("Continuation observes the original native service process",
                  service["pid"] == prior["service_before"]["pid"],
                  {"original": prior["service_before"], "current": service})
            probe.record("measurement continuation", {"session": probe.sid, "prior_verdict": str(prior_path),
                                                      "interruption": prior["error"]})
        elif not archive_only:
            probe.launch()
            first = idle(probe, "first turn")
            sample = probe.observe("first typed idle")
            check("First turn is done without deleting its session",
                  belief(sample)["phase"] == "done" and sample["native_after"]["session_http"] == 200,
                  {"idle": first, "belief": belief(sample)})

            directory = sample["native_after"]["session"]["location"]["directory"]
            query = "?" + urllib.parse.urlencode({"location[directory]": directory})
            # This is the native shell registry used by OpenCode's background tool.
            # It owns only a finite sleep and carries this probe session's exact ID.
            code, shell = probe.request("POST", "/api/shell" + query,
                                        {"command": "sleep 120", "cwd": directory,
                                         "metadata": {"sessionID": probe.sid}}, timeout=20)
            probe.record("background shell created", {"http": code, "shell": shell})
            check("Native background shell was created", code == 200 and shell.get("status") == "running", shell)
            probe.shell_ids.add(shell["id"])
            probe.external_paths.add(Path(shell["file"]))
            sample = probe.observe("idle with owned background shell")
            check("Owned background shell keeps the idle seat waiting",
                  belief(sample)["phase"] == "waiting" and
                  all(sample[key]["active"] is None and any(
                      item["id"] == shell["id"] for item in sample[key]["own_running_shells"])
                      for key in ("native_before", "native_after")),
                  {"belief": belief(sample), "native_before": sample["native_before"],
                   "native_after": sample["native_after"]})
            code, answer = probe.request("DELETE", f"/api/shell/{shell['id']}" + query, timeout=20)
            probe.record("background shell closed", {"http": code, "answer": answer, "shell": shell["id"]})
            check("Owned background shell was closed", code == 204, {"http": code})

            resumed = probe.command("seat", "resume", probe.sid, "--socket", probe.args.second_socket,
                                    "--no-wait", "--json", timeout=180)
            save(probe.out / "resume.json", resumed)
            check("Second input was accepted", resumed["exit"] == 0, resumed)
            second = idle(probe, "second turn", previous=first["id"])
            sample = probe.observe("second typed idle")
            check("Two different native idle messages closed two turns",
                  first["id"] != second["id"] and belief(sample)["phase"] == "done",
                  {"first_idle": first, "second_idle": second, "belief": belief(sample)})
            # Release the first socket before the second owned launch.
            close(probe)
            check("Two-turn session is gone after DELETE", probe.sid in closed, verdict["cleanup"])

        args = copy(probe.args)
        args.out = probe.out / "archive"
        args.first_socket = args.archive_socket
        archived = Probe(args)
        archived.service_pid = probe.service_pid
        probes.append(archived)
        archived.launch()
        active = archived.get("/api/session/active", timeout=15)
        check("Archive target has a native execution", archived.sid in active,
              {"session": archived.sid, "active": active.get(archived.sid)})
        code, answer = archived.request("PATCH", f"/api/session/{archived.sid}",
                                        {"archived": True}, timeout=20)
        archived.record("archive while active", {"session": archived.sid, "http": code, "answer": answer})
        check("Native archive was accepted", code == 204, {"http": code})
        sample = archived.observe("archived while running")
        check("Archive is native active but the current adapter says gone",
              belief(sample)["phase"] == "gone" and
              all(sample[key]["session_http"] == 200 and
                  sample[key]["session"]["time"].get("archived") and
                  sample[key]["active"] is not None for key in ("native_before", "native_after")),
              {"belief": belief(sample), "native_before": sample["native_before"],
               "native_after": sample["native_after"],
               "change_in_study": "Section 2.2 and section 2.3, item 10"})
        save(archived.out / "before delete.messages.json", archived.messages(archived.sid))
        close(archived)
        check("Archived running session is gone after DELETE", archived.sid in closed, verdict["cleanup"])
        verdict["service_after"] = probe.get("/api/info", timeout=15)
        check("Native active observations share the same service process",
              service["pid"] == verdict["service_after"]["pid"],
              {"before": service, "after": verdict["service_after"]})
    except BaseException as error:
        verdict["error"] = {"type": type(error).__name__, "detail": str(error)}
    finally:
        # Discarded runs owe the same cleanup proof as successful measurements.
        for target in probes:
            close(target)
        verdict["sessions"] = [sid for target in probes for sid in target.owned_ids]
        try:
            verdict["retained_artifacts"] = retained_artifacts(probes)
            verdict["retained_proxy_status"] = {
                target.sid: target.proxy() for target in probes if target.sid}
        except Exception as error:
            verdict["artifact_error"] = {"type": type(error).__name__, "detail": str(error)}
        verdict["finished_at"] = utc()
        verdict["elapsed_s"] = round(
            (datetime.now(timezone.utc) - datetime.fromisoformat(verdict["started_at"])).total_seconds(), 3)
        expected_sessions = 1 if archive_only else 2
        verdict["status"] = ("passed" if verdict["error"] is None and "artifact_error" not in verdict and
                              len(verdict["sessions"]) == expected_sessions and
                              set(verdict["sessions"]) <= closed else "failed")
        save(probe.out / "verdict.json", verdict)
    return 0 if verdict["status"] == "passed" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("run", "census"))
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, default=Path.home() / ".local/share/opencode")
    parser.add_argument("--history", type=Path,
                        default=Path.home() / ".local/state/opencode-companion/history/archive.sqlite3")
    parser.add_argument("--proxy-url", default="http://127.0.0.1:4097")
    parser.add_argument("--program")
    parser.add_argument("--first-socket")
    parser.add_argument("--second-socket")
    parser.add_argument("--archive-socket", help="L2 socket: a foreground sleep of 120 seconds, then finish")
    parser.add_argument("--assert", dest="assert_mode", action="store_true",
                        help="Run L2 on two owned sessions and write verdict.json, including cleanup on failure")
    parser.add_argument("--assert-continue", action="store_true",
                        help="Finish only the archive stage from interrupted-verdict.json; retain its failure")
    parser.add_argument("--assert-archive-only", action="store_true",
                        help="Measure only the archive case on one new session in a separate output directory")
    parser.add_argument("--poll", type=float, default=5)
    parser.add_argument("--idle-seconds", type=float, default=30)
    parser.add_argument("--turn-timeout", type=int, default=300)
    parser.add_argument("--not-before", type=float,
                        help="Earliest Unix seconds for this measurement window; no service behavior changes")
    parser.add_argument("--post-close", type=float, nargs="+", default=[0, 30, 120, 600])
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.mode == "census":
        save(args.out / "census.json", census(args.data_root, args.history))
        return 0
    if not all((args.program, args.first_socket, args.second_socket)):
        parser.error("run needs a program and both probe sockets")
    if args.assert_mode and not args.archive_socket:
        parser.error("run --assert also needs its archive probe socket")
    probe = Probe(args)
    try:
        if args.assert_mode:
            return run_assertions(probe)
        return run_probe(probe)
    except Exception as error:
        probe.record("measurement stopped", {"session": probe.sid, "error": type(error).__name__,
                                            "detail": str(error)})
        raise


if __name__ == "__main__":
    raise SystemExit(main())
