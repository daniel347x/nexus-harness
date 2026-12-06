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


def execution_rows(session: str) -> tuple[dict, dict]:
    host_uuid = session[4:]
    with sqlite3.connect(f"file:{STATE / 'host.sqlite3'}?mode=ro", uri=True,
                         timeout=2) as db:
        row = db.execute(
            "SELECT body FROM agy_records WHERE kind=? AND host_uuid=? AND record_key=?",
            ("execution", host_uuid, ""),
        ).fetchone()
        record = json.loads(row[0]) if row else {}
        counts = {}
        # These predicates use the existing (kind, host_uuid, record_key) key.
        for kind in ("execution", "receipt", "source", "native", "call", "result", "delivery"):
            count, size = db.execute(
                "SELECT count(*), coalesce(sum(length(body)), 0) FROM agy_records "
                "WHERE kind=? AND host_uuid=?", (kind, host_uuid),
            ).fetchone()
            counts[kind] = {"rows": count, "body_characters": size}
        receipts = [json.loads(row[0]) for row in db.execute(
            "SELECT body FROM agy_records WHERE kind=? AND host_uuid=? ORDER BY record_key",
            ("receipt", host_uuid),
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
#   comment=Measure operator-started Neon seats through read-only process and store samples plus existing CLI state info and health; refresh host incarnation evidence and retain execution-wide descriptor coverage across generations while bounded close invokes the existing owner once and never signals leftovers.,
# ]
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("operation", choices=("watch", "mark", "close"))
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
