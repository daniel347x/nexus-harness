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
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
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
        try:
            result = subprocess.run(command, cwd=self.args.repo, capture_output=True, text=True, timeout=timeout)
            value = {"argv": command, "exit": result.returncode, "stdout": result.stdout, "stderr": result.stderr}
        except subprocess.TimeoutExpired as error:
            def text(value):
                return value.decode(errors="replace") if isinstance(value, bytes) else (value or "")
            value = {"argv": command, "exit": None, "error": "observer command timed out",
                     "stdout": text(error.stdout), "stderr": text(error.stderr)}
        value["duration_s"] = round(time.monotonic() - start, 3)
        self.record("command", value)
        return value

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
    probe = Probe(args)
    try:
        return run_probe(probe)
    except Exception as error:
        probe.record("measurement stopped", {"session": probe.sid, "error": type(error).__name__,
                                            "detail": str(error)})
        raise


if __name__ == "__main__":
    raise SystemExit(main())
