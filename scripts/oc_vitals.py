#!/usr/bin/env python3
"""oc.sh vitals — the whole system's vital signs, one record a minute, and the one way to read them.

So that "is it the machine?" is a lookup, not an investigation, without the instrument becoming a load. A system
timer (oc-vitals.timer, at :30 past every minute) runs ``--sample``: it reads /proc and a few cheap, fixed answers
(the Claude host's ``health``, OpenCode's ``/api/info`` and active list, the Workflowy daemon's control snapshot and
one tiny ``node.read``, the daemon's Windows CPU and memory through ``tasklist``) and appends one JSON line to
``~/.local/state/opencode-companion/vitals/YYYY-MM-DD.jsonl`` (UTC day; closed days gzipped, 120 days kept; WSL
backup group A). It never lists sessions through the Claude host. Every source has a short timeout; a slow or failed
source writes null and its reason (``missing``) instead of delaying or failing the sample.

Reading (New York time unless --utc):
  oc.sh vitals                 the last hour: min/p50/max summary, slow/failed minutes (with why), and last 5
  oc.sh vitals --all           every minute in the window (no nominal collapse)
  oc.sh vitals --since 6h      any window: 30m, 6h, 2d or an ISO time (--until likewise)
  oc.sh vitals --slow          only the minutes where something answered slowly or a source failed, and why
  oc.sh vitals --hourly        one line an hour: medians and worst
  oc.sh vitals --json          the records themselves as JSON lines (with --hourly, the hourly summaries)
The timer (run as the user; sudo -n; safe to rerun):
  oc.sh vitals --install | --status | --uninstall
  oc.sh vitals --sample        take one sample now (what the timer runs)

The record schema (version 1: every field, its unit and its source) is docs/vitals.md.
"""
from __future__ import annotations

import argparse
import fcntl
import gzip
import json
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

STARTED = time.time()
SCHEMA = 1
HERE = Path(__file__).resolve().parent
PROC = Path("/proc")
LOG_DIR = Path(os.environ.get("OC_VITALS_DIR") or Path.home() / ".local/state/opencode-companion/vitals")
RETAIN_DAYS = 120
UNIT = "oc-vitals"
UNIT_DIR = Path("/etc/systemd/system")
SLOT_SECOND = 30   # keep in sync with OnCalendar in scripts/systemd/oc-vitals.timer
# claude_headless.host.SOCKET_PATH, not imported: importing host.py costs about 0.3 s of CPU, every minute.
HOST_SOCKET = Path(f"/tmp/opencode/cc-{os.getuid()}/host.sock")
# The Slice Catalog's #opc-basic entry: a permanent 10-byte node, read live once a minute as the Workflowy stopwatch.
WORKFLOWY_PROBE_NODE = "bf17da7f-a5b7-4f35-87b0-304c5fe0fdb4"
TASKLIST = "/mnt/c/Windows/System32/tasklist.exe"
LOCAL_WAIT = 3.0        # seconds: the host socket, OpenCode, the daemon's control route
WORKFLOWY_WAIT = 10.0   # seconds: the MCP handshake and one node.read together (normal: about 1.2 s)
TASKLIST_WAIT = 5.0
OVERALL_WAIT = 12.0     # a source still running then is recorded as a timeout and left behind
MB = 1 << 20
NY = "America/New_York"

# A reading aid for --slow, never an alarm: what counts as a slow minute.
SLOW = (("claude_host.answer_ms", 1000, "host answer"), ("claude_host.loop_lag_max_ms", 1000, "host loop lag"),
        ("claude_host.busy_pct", 50, "host busy"), ("workflowy.read_ms", 5000, "Workflowy read"),
        ("workflowy.control_ms", 1000, "daemon control"), ("opencode.answer_ms", 1000, "OpenCode answer"),
        ("components.nexus_daemon.cpu_pct", 90, "daemon CPU"), ("cpu.busy_pct", 80, "machine CPU"),
        ("sampler.start_lag_ms", 5000, "sampler late"))
# Reasons that say a figure cannot exist yet, not that a source failed (--slow skips them).
BENIGN = ("no previous sample", "first sample", "restarted", "predates", "manual sample", "not running here",
          "published snapshot")
KINDS = ("claude", "claude_host", "agy", "opencode", "python", "node", "other")
COMPONENTS = {"payload_proxy": "oc_payload_proxy.py", "manager_app": "transcription-pane/server.py"}
# P1 §8 / reader.NEON_READER_OPERATIONS: stored Neon reads that must never appear as core slow steps.
STORED_NEON_READ_OPS = frozenset(
    f"antigravity.{op}" for op in (
        "state", "card", "list", "changes", "select", "inputs", "events",
        "tool_step", "turn_reply", "receipt", "resolve", "delivery", "export_original",
    )
)


# ============================================================================= /proc readers (cheap, no sleep)

def read_cpu(proc=PROC):
    """/proc/stat: the all-core and per-core tick counters (user nice system idle iowait irq softirq steal) and the
    context-switch and blocked-process counters."""
    total, cores, extra = None, [], {}
    with open(proc / "stat", encoding="ascii") as stream:
        for line in stream:
            if line.startswith("cpu"):
                parts = line.split()
                ticks = [int(value) for value in parts[1:9]]
                if parts[0] == "cpu":
                    total = ticks
                else:
                    cores.append(ticks)
            elif line.startswith(("ctxt ", "procs_running ", "procs_blocked ")):
                key, value = line.split()[:2]
                extra[key] = int(value)
    return {"total": total, "cores": cores, **extra}


def shares(previous, now):
    """(busy %, iowait %, steal %) of the ticks between two counter rows; None when no time passed."""
    delta = [n - p for n, p in zip(now, previous)]
    spent = sum(delta)
    if spent <= 0:
        return None
    return (100 * (spent - delta[3] - delta[4]) / spent, 100 * delta[4] / spent, 100 * delta[7] / spent)


def read_meminfo(proc=PROC):
    found = {}
    with open(proc / "meminfo", encoding="ascii") as stream:
        for line in stream:
            key, _, rest = line.partition(":")
            found[key] = int(rest.split()[0]) * 1024
    return found


def read_psi(proc=PROC):
    """/proc/pressure: the share of the last 60 s in which some (or all) runnable work waited for CPU, I/O or memory."""
    out = {}
    for resource in ("cpu", "io", "memory"):
        with open(proc / "pressure" / resource, encoding="ascii") as stream:
            for line in stream:
                level, *pairs = line.split()
                values = dict(pair.split("=") for pair in pairs)
                out[f"{resource[:3]}_{level}"] = float(values["avg60"])
    return out


def root_device(proc=PROC):
    """The major:minor of the block device mounted at / (WSL's ext4 disk), from mountinfo."""
    with open(proc / "self" / "mountinfo", encoding="utf-8") as stream:
        for line in stream:
            parts = line.split()
            if parts[4] == "/":
                return parts[2]
    return None


def read_disk(device, proc=PROC):
    """/proc/diskstats for one major:minor: sectors read and written, ms doing I/O, I/Os in flight."""
    major, minor = device.split(":")
    with open(proc / "diskstats", encoding="ascii") as stream:
        for line in stream:
            parts = line.split()
            if parts[0] == major and parts[1] == minor:
                return {"name": parts[2], "read_sectors": int(parts[5]), "write_sectors": int(parts[9]),
                        "in_flight": int(parts[11]), "io_ms": int(parts[12])}
    return None


def kind_of(comm, argv0):
    """The process kind a count belongs to: comm first (the kernel's name), then argv[0] for renamed processes."""
    if comm == "claude" or os.path.basename(argv0) == "claude":
        return "claude"
    if comm.startswith("claude-"):
        return "claude_host"   # the host's Reader, door, forker, projector and query workers rename themselves
    if comm in ("agy", "opencode"):
        return comm
    if comm in ("node", "MainThread") or os.path.basename(argv0) == "node":
        return "node"
    if comm.startswith("python"):
        return "python"
    return "other"


def read_procs(proc=PROC):
    """Every process: pid, comm, ppid, CPU ticks, start ticks, RSS bytes, threads, and argv for the few kinds whose
    name alone says too little (Python, node, OpenCode)."""
    page = os.sysconf("SC_PAGE_SIZE")
    rows = []
    for name in os.listdir(proc):
        if not name.isdigit():
            continue
        try:
            with open(f"{proc}/{name}/stat", "rb") as stream:
                raw = stream.read()
            left, right = raw.find(b"("), raw.rfind(b")")
            comm = raw[left + 1:right].decode("utf-8", "replace")
            fields = raw[right + 2:].split()
            argv = []
            if comm.startswith("python") or comm in ("node", "MainThread", "opencode"):
                with open(f"{proc}/{name}/cmdline", "rb") as stream:
                    argv = [part.decode("utf-8", "replace") for part in stream.read().split(b"\0") if part]
        except (OSError, ValueError, IndexError):
            continue   # gone while read
        rows.append({"pid": int(name), "comm": comm, "ppid": int(fields[1]), "ticks": int(fields[11]) + int(fields[12]),
                     "start": int(fields[19]), "rss": int(fields[21]) * page, "threads": int(fields[17]),
                     "argv": argv})
    return rows


def component_pids(rows, host_pid=None):
    """The pids of the parts this log follows by name: the Claude host core, the OpenCode server, the payload proxy,
    the Manager App and the engine's keeper (None for a part not running)."""
    found = {"claude_host": None, "opencode_server": None, "payload_proxy": None, "manager_app": None,
             "engine_keeper": None}
    for row in rows:
        line = " ".join(row["argv"])
        if row["pid"] == host_pid or (host_pid is None and "claude_host.py" in line and str(HOST_SOCKET) in line
                                      and row["comm"].startswith("python")):
            found["claude_host"] = row["pid"]
        elif row["comm"] == "opencode" and "serve" in row["argv"][1:2]:
            found["opencode_server"] = row["pid"]
        elif "oc_engine.py" in line and "run" in row["argv"]:
            found["engine_keeper"] = row["pid"]
        else:
            for part, marker in COMPONENTS.items():
                if marker in line and row["comm"].startswith("python"):
                    found[part] = row["pid"]
    return found


def open_files(pid, proc=PROC):
    try:
        return len(os.listdir(f"{proc}/{pid}/fd"))
    except OSError:
        return None


# ============================================================================= the probes (each bounded, never raises)

def _exact(sock, length, deadline):
    buffer = bytearray()
    while len(buffer) < length:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"no answer within {LOCAL_WAIT:g} s")
        sock.settimeout(remaining)
        chunk = sock.recv(min(1 << 20, length - len(buffer)))
        if not chunk:
            raise ConnectionError("the host closed the connection")
        buffer.extend(chunk)
    return bytes(buffer)


def host_health(path=HOST_SOCKET, wait=LOCAL_WAIT):
    """One ``health`` call on the host's socket in its own frame (claude_headless.wire: 8-byte length, JSON): the
    answer, its size, and the round trip in ms. The host answers it on its core loop in about 3 ms."""
    started = time.monotonic()
    deadline = started + wait
    request = json.dumps({"method": "health", "params": {}, "caller": "oc_vitals"}).encode("utf-8")  # P1 §5.1
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(wait)
        sock.connect(str(path))
        sock.sendall(struct.pack("!Q", len(request)) + request)
        length = struct.unpack("!Q", _exact(sock, 8, deadline))[0]
        if length > 64 * MB:
            raise ValueError("oversize health answer")
        body = _exact(sock, length, deadline)
    elapsed = (time.monotonic() - started) * 1000
    reply = json.loads(body)
    if not isinstance(reply, dict) or reply.get("ok") is not True or not isinstance(reply.get("result"), dict):
        raise RuntimeError("the host refused health: " + str(reply.get("error") if isinstance(reply, dict) else reply)[:120])
    return reply["result"], len(body), elapsed


def opencode_probe(wait=LOCAL_WAIT):
    """OpenCode's fixed-cost answer (``/api/info``, ms and its pid) and its busy sessions (``/api/session/active``)."""
    from oc_client import oc_raw
    started = time.monotonic()
    status, info = oc_raw("GET", "/api/info", timeout=wait)
    answer = (time.monotonic() - started) * 1000
    if status >= 400:
        raise RuntimeError(f"/api/info answered HTTP {status}")
    info = info.get("data", info) if isinstance(info, dict) else {}
    status, active = oc_raw("GET", "/api/session/active", timeout=wait)
    active = active.get("data", active) if isinstance(active, dict) else active
    count = len(active) if status < 400 and isinstance(active, (dict, list)) else None
    return {"answer_ms": answer, "pid": info.get("pid") if type(info.get("pid")) is int else None, "active": count,
            "active_error": None if count is not None else f"/api/session/active answered HTTP {status}"}


def workflowy_endpoint():
    """The daemon's MCP URL and bearer token, found the way oc_view's _mcp_url and _token find them (environment, then
    OpenCode's MCP config and the broker_token file). Not imported from there: oc_view and oc_common are thousands of
    lines that every new published snapshot recompiles, about 0.3 s of CPU in a minute when origin/main moves."""
    token = os.environ.get("WORKFLOWY_BROKER_TOKEN", "").strip() or None
    if token is None:
        import glob
        explicit = os.environ.get("WORKFLOWY_BROKER_TOKEN_FILE")
        for path in [explicit] if explicit else [os.path.expanduser("~/.local/share/workflowy-mcp/broker_token"),
                                                 *sorted(glob.glob("/mnt/c/Users/*/AppData/Local/workflowy-mcp/broker_token"))]:
            if path and os.path.exists(path):
                with open(path, encoding="utf-8") as stream:
                    token = stream.read().strip()
                break
    url = os.environ.get("WORKFLOWY_MCP_URL")
    if not url:
        host = os.environ.get("WORKFLOWY_MCP_HTTP_DIAL_HOST")
        if not host:
            from urllib.parse import urlparse
            try:
                with open(os.path.expanduser("~/.config/opencode/opencode.json"), encoding="utf-8") as stream:
                    servers = json.load(stream).get("mcp", {}).get("servers", {})
                host = urlparse(servers.get("workflowy", {}).get("url", "")).hostname
            except (OSError, ValueError, AttributeError):
                host = None
        url = (f"http://{host or '127.0.0.1'}:{os.environ.get('WORKFLOWY_MCP_HTTP_PORT', '8766')}"
               f"{os.environ.get('WORKFLOWY_MCP_HTTP_PATH', '/mcp')}")
    return url, token


def daemon_control(wait=LOCAL_WAIT):
    """The Workflowy daemon's read-only control snapshot (the engine check's probe): ms, pid and its work counters."""
    from urllib.request import Request, urlopen
    url, token = workflowy_endpoint()
    request = Request(url.rstrip("/") + "/_nexus/drain",
                      headers={"Accept": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    started = time.monotonic()
    with urlopen(request, timeout=wait) as response:
        snapshot = json.load(response)
    elapsed = (time.monotonic() - started) * 1000
    if not isinstance(snapshot, dict) or type(snapshot.get("pid")) is not int:
        raise ValueError("the daemon returned no usable control snapshot")
    return {"control_ms": elapsed, "pid": snapshot["pid"], "phase": snapshot.get("phase"),
            **{key: snapshot.get(key) for key in ("active_work", "active_operations", "active_background")}}


def windows_process(pid, wait=TASKLIST_WAIT, run=subprocess.run):
    """One Windows process's CPU seconds (1 s resolution) and working set, from ``tasklist /v`` filtered to its pid
    (about 80 ms of Windows CPU)."""
    done = run([TASKLIST, "/fi", f"PID eq {pid}", "/fo", "csv", "/nh", "/v"], capture_output=True, timeout=wait)
    text = done.stdout.decode("utf-8", "replace").strip()
    match = re.match(r'"[^"]*","(\d+)","[^"]*","\d+","([\d,.]+) K","[^"]*","[^"]*","(\d+):(\d\d):(\d\d)"', text)
    if done.returncode != 0 or not match or int(match.group(1)) != pid:
        raise RuntimeError("tasklist did not list the process" + (f": {text[:80]}" if text else ""))
    hours, minutes, seconds = (int(match.group(n)) for n in (3, 4, 5))
    return {"cpu_s": hours * 3600 + minutes * 60 + seconds, "at": time.time(),
            "ws_mb": int(re.sub(r"[,.]", "", match.group(2))) / 1024}


def workflowy_read(node=WORKFLOWY_PROBE_NODE, wait=WORKFLOWY_WAIT, endpoint=workflowy_endpoint):
    """One MCP session, one attempt, no retry (a stopwatch must not retry): the handshake, then one tiny live
    ``node.read`` (ms each), then the session closed. The same Streamable-HTTP framing as oc_common.WorkflowyHTTP,
    without its recovery machinery or its import cost; every socket wait is bounded by ``wait``."""
    import http.client
    from urllib.parse import urlsplit
    url, token = endpoint()
    parts = urlsplit(url)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               **({"Authorization": f"Bearer {token}"} if token else {})}
    deadline = time.monotonic() + wait
    connection = (http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection)(
        parts.hostname, parts.port, timeout=wait)

    def post(body):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"no answer within {wait:g} s")
        connection.timeout = remaining
        if connection.sock is not None:
            connection.sock.settimeout(remaining)
        connection.request("POST", path, json.dumps(body).encode("utf-8"), headers)
        response = connection.getresponse()
        if response.getheader("Mcp-Session-Id"):
            headers["Mcp-Session-Id"] = response.getheader("Mcp-Session-Id")
        raw = response.read().decode("utf-8", "replace")
        if response.status not in (200, 202, 204):
            raise RuntimeError(f"Workflowy MCP answered HTTP {response.status}")
        if "id" not in body:
            return None
        if (response.getheader("Content-Type") or "").split(";", 1)[0] == "text/event-stream":
            messages = [json.loads("\n".join(line[5:].lstrip(" ") for line in event.splitlines()
                                             if line.startswith("data:")))
                        for event in raw.replace("\r\n", "\n").split("\n\n") if "data:" in event]
        else:
            messages = [json.loads(raw)] if raw else []
        for message in messages:
            if isinstance(message, dict) and message.get("id") == body["id"]:
                if "error" in message:
                    raise RuntimeError("Workflowy MCP error: " + str(message["error"])[:120])
                return message.get("result") or {}
        raise RuntimeError("Workflowy MCP reply ended without the request's answer")

    try:
        started = time.monotonic()
        opened_with = post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                       "clientInfo": {"name": "oc-vitals", "version": "1"}}})
        headers["MCP-Protocol-Version"] = opened_with.get("protocolVersion", "2025-03-26")
        post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        opened = time.monotonic()
        result = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                       "params": {"name": "node", "arguments": {"verb": "read",
                                                                "params": {"node_handle": node, "max_lines": 5}}}})
        read = time.monotonic()
    finally:
        try:
            if "Mcp-Session-Id" in headers and deadline > time.monotonic():
                connection.request("DELETE", path, headers=headers)
                connection.getresponse().read()
        except Exception:  # noqa: BLE001 — closing the session is best effort; the reading stands
            pass
        connection.close()
    text = " ".join(item.get("text", "") for item in result.get("content") or [] if isinstance(item, dict))
    if result.get("isError") or "[name:" not in text[:200]:
        raise RuntimeError("node.read answered: " + " ".join(text.split())[:120])
    return {"handshake_ms": (opened - started) * 1000, "read_ms": (read - opened) * 1000}


def _why(error):
    """A failure in a few words for the record: the exception's kind and message, credentials never quoted."""
    text = " ".join(str(error).split())
    text = re.sub(r"(?i)(bearer|basic|token|password)\S*\s*\S+", r"\1 …", text)
    if isinstance(error, (TimeoutError, socket.timeout)) or "timed out" in text.lower():
        return f"timeout ({type(error).__name__})"
    return f"{type(error).__name__}: {text}"[:160]


def run_probes(jobs, overall=OVERALL_WAIT):
    """Run each named probe in its own thread at once; return {name: (result, None) | (None, reason)}. A probe still
    running after ``overall`` seconds is left behind as a timeout (its thread is a daemon thread)."""
    results = {}

    def work(name, probe):
        try:
            results[name] = (probe(), None)
        except BaseException as error:  # noqa: BLE001 — every failure is a reading, never a crash
            results[name] = (None, _why(error))

    threads = [threading.Thread(target=work, args=item, daemon=True) for item in jobs.items()]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + overall
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    return {name: results.get(name, (None, f"timeout (still running after {overall:g} s)")) for name in jobs}


# ============================================================================= the record

def _round(value, digits=1):
    return None if value is None else round(value, digits)


class Record:
    """One record under construction: values by dotted path, and the reason for each null."""

    def __init__(self):
        self.data = {}
        self.missing = {}

    def put(self, path, value, why=None):
        node = self.data
        *parents, leaf = path.split(".")
        for part in parents:
            node = node.setdefault(part, {})
        node[leaf] = value
        if value is None:
            self.missing[path] = why or "not available"

    def nulls(self, prefix, fields, why):
        """Every field of one block null for one reason, recorded once at the block's path."""
        for field in fields:
            self.put(f"{prefix}.{field}", None)
            self.missing.pop(f"{prefix}.{field}")
        self.missing[prefix] = why


def per_pid_cpu(rows, previous, interval, hz):
    """CPU % of one core per pid over the interval, for pids seen in the previous sample with the same start (a new
    pid started since then counts from its start); {pid: percent}."""
    out = {}
    if not interval:
        return out
    for row in rows:
        seen = previous.get(str(row["pid"]))
        if seen and seen[0] == row["start"]:
            out[row["pid"]] = 100 * (row["ticks"] - seen[1]) / hz / interval
        elif previous.get("_boot_ticks") is not None and row["start"] > previous["_boot_ticks"]:
            out[row["pid"]] = 100 * row["ticks"] / hz / interval
    return out


def uptime_ticks(proc=PROC, hz=100):
    with open(proc / "uptime", encoding="ascii") as stream:
        return int(float(stream.read().split()[0]) * hz)


def build(state, *, now=None, read_t=None, proc=PROC, probes=None, slot=None, source=None):
    """One record (and the next state) from /proc, the probes and the previous sample's counters in ``state``.
    ``now`` is the sample's start; ``read_t`` when its /proc counters are read (the delta basis)."""
    now = STARTED if now is None else now
    read_t = time.time() if read_t is None else read_t
    hz = os.sysconf("SC_CLK_TCK")
    rec = Record()
    rec.put("v", SCHEMA)
    rec.put("at", datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    rec.put("t", round(now, 3))
    previous_t = state.get("read_t")
    interval = (read_t - previous_t if type(previous_t) in (int, float) and 0 < read_t - previous_t < 3600
                else None)
    rec.put("interval_s", _round(interval), "first sample" if previous_t is None else "no previous sample within the hour")
    first_why = "no previous sample within the hour"
    new = {"t": now, "read_t": read_t}

    # ---- CPU and load (WSL's virtual machine: Windows-side processes such as the Workflowy daemon are not in it)
    cpu = read_cpu(proc)
    new["cpu"] = cpu
    rec.put("cpu.cores", len(cpu["cores"]))
    old = state.get("cpu") if interval else None
    whole = shares(old["total"], cpu["total"]) if old else None
    rec.put("cpu.busy_pct", _round(whole and whole[0]), first_why)
    rec.put("cpu.iowait_pct", _round(whole and whole[1], 2), first_why)
    rec.put("cpu.steal_pct", _round(whole and whole[2], 2), first_why)
    per_core = ([shares(p, n) for p, n in zip(old["cores"], cpu["cores"])]
                if old and len(old["cores"]) == len(cpu["cores"]) else None)
    busy = [s[0] for s in per_core or [] if s]
    core_why = first_why if not old else "the number of cores changed"
    rec.put("cpu.busiest_core_pct", _round(max(busy)) if busy else None, core_why)
    rec.put("cpu.cores_busy_90", sum(b >= 90 for b in busy) if busy else None, core_why)
    rec.put("cpu.ctxt_per_s", _round((cpu["ctxt"] - old["ctxt"]) / interval, 0) if old else None, first_why)
    with open(proc / "loadavg", encoding="ascii") as stream:
        load = stream.read().split()
    for index, key in enumerate(("load1", "load5", "load15")):
        rec.put(f"cpu.{key}", float(load[index]))
    rec.put("cpu.running", cpu.get("procs_running"))
    rec.put("cpu.blocked", cpu.get("procs_blocked"))

    # ---- pressure, memory, disk, file handles
    try:
        for key, value in read_psi(proc).items():
            rec.put(f"psi.{key}_pct", value)
    except OSError as error:
        rec.nulls("psi", ("cpu_some_pct", "io_some_pct", "io_full_pct", "mem_some_pct", "mem_full_pct"), _why(error))
    rec.data.get("psi", {}).pop("cpu_full_pct", None)   # always 0 machine-wide: not recorded
    mem = read_meminfo(proc)
    rec.put("mem.total_mb", round(mem["MemTotal"] / MB))
    rec.put("mem.available_mb", round(mem["MemAvailable"] / MB))
    rec.put("mem.swap_total_mb", round(mem["SwapTotal"] / MB))
    rec.put("mem.swap_used_mb", round((mem["SwapTotal"] - mem["SwapFree"]) / MB))
    rec.put("mem.dirty_mb", round(mem.get("Dirty", 0) / MB))
    device = root_device(proc)
    disk = read_disk(device, proc) if device else None
    new["disk"] = disk
    old_disk = state.get("disk") if interval else None
    if disk and old_disk and old_disk.get("name") == disk["name"]:
        rec.put("disk.read_mb_s", _round((disk["read_sectors"] - old_disk["read_sectors"]) * 512 / MB / interval, 2))
        rec.put("disk.write_mb_s", _round((disk["write_sectors"] - old_disk["write_sectors"]) * 512 / MB / interval, 2))
        rec.put("disk.busy_pct", _round(min(100.0, (disk["io_ms"] - old_disk["io_ms"]) / 10 / interval)))
    else:
        for key in ("read_mb_s", "write_mb_s", "busy_pct"):
            rec.put(f"disk.{key}", None, first_why if disk else "the root disk is not in /proc/diskstats")
    rec.put("disk.device", disk and disk["name"], "the root disk is not in /proc/diskstats")
    rec.put("disk.in_flight", disk and disk["in_flight"], "the root disk is not in /proc/diskstats")
    with open(proc / "sys/fs/file-nr", encoding="ascii") as stream:
        rec.put("files.open", int(stream.read().split()[0]))

    # ---- processes by kind, and the parts this log follows by name
    rows = read_procs(proc)
    host_answer, host_why = (probes or {}).get("host", (None, "not probed"))
    host_pid = host_answer[0].get("host_pid") if host_answer else None
    previous_pids = state.get("pids", {}) if interval else {}
    cpu_by_pid = per_pid_cpu(rows, previous_pids, interval, hz)
    parts = component_pids(rows, host_pid if type(host_pid) is int else None)
    rec.put("procs.total", len(rows))
    rec.put("procs.threads", sum(row["threads"] for row in rows))
    kinds = {kind: {"n": 0, "rss_mb": 0.0, "cpu_pct": 0.0} for kind in KINDS}
    for row in rows:
        kind = "claude_host" if row["pid"] == parts["claude_host"] else kind_of(row["comm"], (row["argv"] or [""])[0])
        kinds[kind]["n"] += 1
        kinds[kind]["rss_mb"] += row["rss"] / MB
        kinds[kind]["cpu_pct"] += cpu_by_pid.get(row["pid"], 0.0)
    for kind, values in kinds.items():
        rec.put(f"procs.{kind}.n", values["n"])
        rec.put(f"procs.{kind}.rss_mb", round(values["rss_mb"]))
        rec.put(f"procs.{kind}.cpu_pct", _round(values["cpu_pct"]) if interval else None, first_why)
    new["pids"] = {str(row["pid"]): [row["start"], row["ticks"]] for row in rows}
    new["pids"]["_boot_ticks"] = uptime_ticks(proc, hz)
    by_pid = {row["pid"]: row for row in rows}
    for part, pid in parts.items():
        row = by_pid.get(pid)
        if row is None:
            rec.nulls(f"components.{part}", ("pid", "cpu_pct", "rss_mb", "threads", "fds"), "not running here")
            continue
        rec.put(f"components.{part}.pid", pid)
        rec.put(f"components.{part}.cpu_pct", _round(cpu_by_pid.get(pid)) if pid in cpu_by_pid else None,
                first_why if not interval else "restarted since the previous sample")
        rec.put(f"components.{part}.rss_mb", round(row["rss"] / MB))
        rec.put(f"components.{part}.threads", row["threads"])
        rec.put(f"components.{part}.fds", open_files(pid, proc), "its fd folder cannot be read")

    # ---- the Claude host's own answer: busy fraction and slow steps over the interval, from its cumulative counters
    host_fields = ("answer_ms", "pid", "loop_lag_max_ms", "busy_pct", "stalls", "stall_s", "worst_step_ms",
                   "busy_pct_since_start", "uptime_s", "wal_mb", "rows_behind_sets", "reader_queued", "health_kb",
                   "slow_steps", "observer", "reader_fenced", "lifecycle")
    predates = "host predates this count (next warm restart)"
    held = running = None
    if host_answer:
        health, size, elapsed = host_answer
        steps = health.get("slow_steps") if isinstance(health.get("slow_steps"), dict) else {}
        verbs = health.get("verbs") if isinstance(health.get("verbs"), dict) else {}
        load_part = health.get("load") if isinstance(health.get("load"), dict) else {}
        reader = health.get("reader") if isinstance(health.get("reader"), dict) else {}
        incarnation = [health.get("host_pid"), verbs.get("since")]
        counters = {"busy_s": steps.get("busy_s"), "uptime_s": verbs.get("uptime_s"), "stalls": steps.get("stalls"),
                    "stall_s": steps.get("stall_s")}
        new["host"] = {"incarnation": incarnation, **counters}
        old_host = state.get("host") if interval else None
        same = bool(old_host) and old_host.get("incarnation") == incarnation and all(
            type(old_host.get(k)) in (int, float) and type(v) in (int, float) for k, v in counters.items())
        why = first_why if not old_host else "the host restarted since the previous sample" if not same else None
        rec.put("claude_host.answer_ms", _round(elapsed))
        rec.put("claude_host.pid", health.get("host_pid"))
        rec.put("claude_host.loop_lag_max_ms", load_part.get("loop_lag_ms_max_60s"), "the host keeps no loop lag")
        span = counters["uptime_s"] - old_host["uptime_s"] if same else 0
        rec.put("claude_host.busy_pct", _round(100 * (counters["busy_s"] - old_host["busy_s"]) / span)
                if same and span > 0 else None, why or "no time passed")
        rec.put("claude_host.stalls", counters["stalls"] - old_host["stalls"] if same else None, why)
        rec.put("claude_host.stall_s", _round(counters["stall_s"] - old_host["stall_s"], 2) if same else None, why)
        since = previous_t if interval else now - 60
        raw_recent = steps.get("recent") if isinstance(steps.get("recent"), list) else []
        recent_entries = [
            entry for entry in raw_recent
            if isinstance(entry, dict) and type(entry.get("at")) in (int, float)
            and entry["at"] >= since and type(entry.get("ms")) in (int, float)
        ]
        worst = max(recent_entries, key=lambda entry: entry["ms"]) if recent_entries else None
        rec.put("claude_host.worst_step_ms", worst["ms"] if worst else 0.0)
        recent_rows = [
            {"at": round(entry["at"], 3), "ms": round(entry["ms"], 3), "step": entry.get("step"),
             "operation": entry.get("operation"), "caller": entry.get("caller")}
            for entry in recent_entries
        ]
        rec.put("claude_host.slow_steps", {
            "worst_ms": round(worst["ms"], 3) if worst else 0.0,
            "worst_step": worst.get("step") if worst else None,
            "worst_operation": worst.get("operation") if worst else None,
            "worst_caller": worst.get("caller") if worst else None,
            "stored_neon_reads": sum(1 for row in recent_rows if row["operation"] in STORED_NEON_READ_OPS),
            "recent": recent_rows,
        })
        fraction = steps.get("busy_fraction")
        rec.put("claude_host.busy_pct_since_start", _round(100 * fraction) if type(fraction) in (int, float) else None,
                "the host keeps no step recorder")
        rec.put("claude_host.uptime_s", _round(counters["uptime_s"], 0), "the host keeps no verb counters")
        wal = load_part.get("wal_bytes")
        rec.put("claude_host.wal_mb", round(wal / MB) if type(wal) is int else None, "the host could not stat its WAL")
        rec.put("claude_host.rows_behind_sets", load_part.get("rows_behind_sets"), "not in this host's health")
        rec.put("claude_host.reader_queued", reader.get("queued"), "this host has no Reader")
        rec.put("claude_host.health_kb", round(size / 1024))
        # P1 §8 / R8 / P2 §8 24 h evidence from the same single read-only health answer (zero extra RPCs or scans).
        agy_part = health.get("antigravity") if isinstance(health.get("antigravity"), dict) else {}
        observer = agy_part.get("observer")
        if isinstance(observer, dict):
            raw_oversize = observer.get("oversize")
            oversize = [
                {key: item.get(key) for key in ("execution_id", "puts", "bytes", "at")}
                for item in (raw_oversize if isinstance(raw_oversize, list) else [])[-10:]
                if isinstance(item, dict)
            ]
            oldest_failing = observer.get("oldest_failing_s")
            tick_error = observer.get("tick_error")
            last_error = observer.get("last_error")
            rec.put("claude_host.observer", {
                "worker": observer.get("worker"),
                "loop_ms_max": observer.get("loop_ms_max"),
                "frame_bytes_max": observer.get("frame_bytes_max"),
                "frame_puts_max": observer.get("frame_puts_max"),
                "oversize_units": observer.get("oversize_units"),
                "oversize": oversize,
                "failing": observer.get("failing"),
                "oldest_failing_s": oldest_failing,
                "failing_over_1h": (oldest_failing >= 3600) if type(oldest_failing) in (int, float) else False,
                "tick_error": tick_error[:200] if isinstance(tick_error, str) else tick_error,
                "last_error": last_error[:200] if isinstance(last_error, str) else last_error,
            })
        else:
            rec.put("claude_host.observer", None, "host predates observer health")
        fenced = reader.get("fenced")
        if isinstance(fenced, dict):
            rec.put("claude_host.reader_fenced", {
                "count": fenced.get("count"),
                "peak": fenced.get("peak"),
                "oldest_age_s": fenced.get("oldest_age_s"),
            })
        else:
            rec.put("claude_host.reader_fenced", None, "host predates reader.fenced")
        lifecycle = health.get("lifecycle")
        if isinstance(lifecycle, dict):
            past_grace = lifecycle.get("past_grace") if isinstance(lifecycle.get("past_grace"), dict) else {}
            rec.put("claude_host.lifecycle", {
                "past_grace_count": past_grace.get("count"),
                "past_grace_without_item": past_grace.get("without_item"),
                "close_stuck": lifecycle.get("close_stuck"),
                "closes_in_flight": lifecycle.get("closes_in_flight"),
            })
        else:
            rec.put("claude_host.lifecycle", None, "host predates lifecycle health")
        held, running = load_part.get("sessions_held"), load_part.get("sessions_running")
    else:
        rec.nulls("claude_host", host_fields, host_why)
        predates = host_why

    # ---- OpenCode, the Workflowy daemon (its control route, one live read, its Windows CPU and memory)
    answer, opencode_why = (probes or {}).get("opencode", (None, "not probed"))
    if answer:
        rec.put("opencode.answer_ms", _round(answer["answer_ms"]))
        rec.put("opencode.pid", answer["pid"], "/api/info gave no pid")
    else:
        rec.nulls("opencode", ("answer_ms", "pid"), opencode_why)
    control, why = (probes or {}).get("daemon", (None, "not probed"))
    if control:
        rec.put("workflowy.control_ms", _round(control["control_ms"]))
        rec.put("workflowy.pid", control["pid"])
        for key in ("active_work", "active_operations", "active_background"):
            rec.put(f"workflowy.{key}", control.get(key), "not in this daemon's control snapshot")
    else:
        rec.nulls("workflowy", ("control_ms", "pid", "active_work", "active_operations", "active_background"), why)
    read, why = (probes or {}).get("workflowy", (None, "not probed"))
    rec.put("workflowy.handshake_ms", _round(read and read["handshake_ms"]), why)
    rec.put("workflowy.read_ms", _round(read and read["read_ms"]), why)
    win, why = (probes or {}).get("windows", (None, "not probed"))
    if win:
        pid, cpu_s, at = win["pid"], win["cpu_s"], win["at"]
        new["daemon"] = {"pid": pid, "cpu_s": cpu_s, "at": at}
        old_daemon = state.get("daemon") if interval else None
        same = (bool(old_daemon) and old_daemon.get("pid") == pid and cpu_s >= old_daemon.get("cpu_s", cpu_s + 1)
                and 0 < at - old_daemon.get("at", at) < 3600)
        rec.put("components.nexus_daemon.pid", pid)
        rec.put("components.nexus_daemon.cpu_pct", _round(100 * (cpu_s - old_daemon["cpu_s"]) / (at - old_daemon["at"]))
                if same else None, first_why if not old_daemon else "the daemon restarted since the previous sample")
        rec.put("components.nexus_daemon.ws_mb", round(win["ws_mb"]))
    else:
        rec.nulls("components.nexus_daemon", ("pid", "cpu_pct", "ws_mb"), why)

    # ---- session counts per runtime (cheap counters only; never a session list)
    rec.put("sessions.claude_processes", kinds["claude"]["n"])
    rec.put("sessions.claude_host_children", sum(1 for row in rows if row["ppid"] == parts["claude_host"]
                                                 and kind_of(row["comm"], (row["argv"] or [""])[0]) == "claude")
            if parts["claude_host"] else None, "the Claude host is not running here")
    rec.put("sessions.claude_host_held", held, predates)
    rec.put("sessions.claude_host_running", running, predates)
    rec.put("sessions.opencode_active", answer and answer["active"],
            (answer or {}).get("active_error") or opencode_why)
    rec.put("sessions.agy_processes", kinds["agy"]["n"])

    # ---- the sampler itself (its process; the bash launcher before it is not included)
    rec.put("sampler.source", source, "not started from a published snapshot")
    rec.put("sampler.start_lag_ms", round(((now - slot) % 60) * 1000) if slot is not None else None, "manual sample")
    rec.data["missing"] = rec.missing
    return rec, new


def finish(rec):
    """The sampler's own cost, set last: wall from its first line of Python; CPU of the whole launched process, which
    carries across the launcher's execs (its git lookups, a snapshot materialization), with its waited children."""
    spent = os.times()
    rec.data.setdefault("sampler", {})
    rec.data["sampler"]["wall_ms"] = round((time.time() - STARTED) * 1000)
    rec.data["sampler"]["cpu_ms"] = round((spent.user + spent.system + spent.children_user + spent.children_system) * 1000)
    order = ["v", "at", "t", "interval_s", "cpu", "psi", "mem", "disk", "files", "procs", "components", "claude_host",
             "opencode", "workflowy", "sessions", "sampler", "missing"]
    return {key: rec.data[key] for key in order if key in rec.data}


# ============================================================================= files: append, state, housekeeping

def day_file(day, folder=None):
    return (folder or LOG_DIR) / f"{day.isoformat()}.jsonl"


def write_state(state, folder=None):
    path = (folder or LOG_DIR) / "state.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")
    temporary.replace(path)


def read_state(folder=None):
    try:
        state = json.loads(((folder or LOG_DIR) / "state.json").read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def housekeep(today, folder=None, retain=RETAIN_DAYS):
    """Gzip every closed day's file and delete days older than ``retain``; returns what it did."""
    folder = folder or LOG_DIR
    done = []
    for path in sorted(folder.glob("*.jsonl")):
        try:
            day = date.fromisoformat(path.stem)
        except ValueError:
            continue
        if day >= today:
            continue
        target = path.with_suffix(".jsonl.gz")
        with open(path, "rb") as source, gzip.open(target.with_suffix(".tmp"), "wb", compresslevel=6) as sink:
            sink.write(source.read())
        target.with_suffix(".tmp").replace(target)
        path.unlink()
        done.append(f"gzipped {path.name}")
    for path in sorted(folder.glob("*.jsonl*")):
        try:
            day = date.fromisoformat(path.name.split(".")[0])
        except ValueError:
            continue
        if day < today - timedelta(days=retain):
            path.unlink()
            done.append(f"removed {path.name}")
    return done


def published_commit():
    try:
        return json.loads((HERE.parent / ".published-source.json").read_text(encoding="utf-8")).get("commit")
    except (OSError, ValueError):
        return None


# @beacon[
#   id=oc-vitals@sample,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=The once-a-minute system telemetry sample (oc-vitals.timer): five bounded probes in four parallel threads (host health over its socket, OpenCode info and active, daemon control snapshot then tasklist, one single-attempt MCP node.read), then /proc, deltas against the previous sample's counters, and P1/R8/P2 host health sub-records (slow_steps by operation/caller, observer, reader_fenced, lifecycle) from that same health answer, one JSON line appended. Never lists sessions or runs host scans; a slow or failed source becomes null plus its reason; never alarms or acts.,
# ]
def sample(folder=None, slot=None, proc=PROC):
    """Take one sample and append it; one sampler at a time (a second exits at once)."""
    folder = folder or LOG_DIR
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("vitals: another sample is still running; this one is skipped", file=sys.stderr)
            return 0
        state = read_state(folder)

        def windows():   # the control snapshot names the daemon's pid, then tasklist reads that process
            control = daemon_control()
            try:
                return control, windows_process(control["pid"]), None
            except BaseException as error:  # noqa: BLE001 — a reading, never a crash
                return control, None, _why(error)

        # The probes first, in parallel; /proc after them, so no stopwatch shares the interpreter with the scan.
        found = run_probes({"host": host_health, "opencode": opencode_probe, "windows": windows,
                            "workflowy": workflowy_read})
        both, why = found.pop("windows")
        control, win, win_why = both if both else (None, None, why)
        found["daemon"] = (control, None if control else why)
        found["windows"] = (dict(win, pid=control["pid"]) if win else None, None if win else win_why)
        rec, new = build(state, proc=proc, probes=found, slot=slot, source=published_commit())
        today = datetime.fromtimestamp(STARTED, timezone.utc).date()
        if state.get("housekept") != today.isoformat():
            try:
                housekeep(today, folder)
            except OSError as error:
                print(f"<4>vitals: housekeeping failed: {_why(error)}", file=sys.stderr)
        new["housekept"] = today.isoformat()
        line = json.dumps(finish(rec), separators=(",", ":"), ensure_ascii=False) + "\n"
        with open(day_file(today, folder), "a", encoding="utf-8") as stream:
            stream.write(line)
        write_state(new, folder)
    return 0


# ============================================================================= reading

def parse_when(text, now):
    """'30m', '6h', '2d' back from now, or an ISO time (naive = New York)."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([mhd])", text.strip())
    if match:
        return now - float(match.group(1)) * {"m": 60, "h": 3600, "d": 86400}[match.group(2)]
    moment = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    if moment.tzinfo is None:
        from zoneinfo import ZoneInfo
        moment = moment.replace(tzinfo=ZoneInfo(NY))
    return moment.timestamp()


def load(since, until, folder=None):
    """Every record with since <= t <= until, oldest first, from the day files that can hold them."""
    first = datetime.fromtimestamp(since, timezone.utc).date()
    last = datetime.fromtimestamp(until, timezone.utc).date()
    records, day = [], first
    while day <= last:
        for path in (day_file(day, folder), day_file(day, folder).with_suffix(".jsonl.gz")):
            if path.exists():
                opener = gzip.open if path.suffix == ".gz" else open
                with opener(path, "rt", encoding="utf-8") as stream:
                    for line in stream:
                        try:
                            record = json.loads(line)
                        except ValueError:
                            continue   # a torn last line
                        if since <= record.get("t", 0) <= until:
                            records.append(record)
        day += timedelta(days=1)
    return sorted(records, key=lambda record: record["t"])


def get(record, path):
    node = record
    for part in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def slow_reasons(record):
    """Why a minute counts as slow (SLOW thresholds), and which sources failed; empty when it was a quiet minute."""
    reasons = [f"{label} {get(record, path):g}" for path, limit, label in SLOW
               if type(get(record, path)) in (int, float) and get(record, path) >= limit]
    available = get(record, "mem.available_mb")
    if type(available) is int and available < 0.05 * (get(record, "mem.total_mb") or 1):
        reasons.append(f"memory available {available} MB")
    for path, why in (record.get("missing") or {}).items():
        if not any(word in why for word in BENIGN):
            reasons.append(f"{path}: {why}")
    return reasons


def _clock(t, utc):
    if utc:
        return datetime.fromtimestamp(t, timezone.utc)
    from zoneinfo import ZoneInfo
    return datetime.fromtimestamp(t, ZoneInfo(NY))


def _f(value, unit="", digits=0, width=6):
    if value is None:
        return "—".rjust(width)
    if unit == "s":
        text = f"{value / 1000:.1f}s" if value >= 1000 else f"{value:.0f}ms"
    elif unit == "G":
        text = f"{value / 1024:.0f}G"
    else:
        text = f"{value:.{digits}f}{unit}"
    return text.rjust(width)


HEADER = ("time      cpu  core  load  free  host   lag busy%  wf read wf ctl  oc ans  claude  agy  py  "
          "daemon%  d.mem")


def line(record, utc=False):
    g = lambda path: get(record, path)  # noqa: E731
    failed = record.get("missing") or {}
    host = "ERR".rjust(6) if "claude_host" in failed else _f(g("claude_host.answer_ms"), "s")
    wf = "ERR".rjust(8) if "workflowy.read_ms" in failed else _f(g("workflowy.read_ms"), "s", width=8)
    return (f"{_clock(record['t'], utc):%m-%d %H:%M}"
            f"{_f(g('cpu.busy_pct'), '%', width=5)}{_f(g('cpu.busiest_core_pct'), '%', width=6)}"
            f"{_f(g('cpu.load1'), width=6)}{_f(g('mem.available_mb'), 'G', width=6)}"
            f"{host}{_f(g('claude_host.loop_lag_max_ms'), 's')}{_f(g('claude_host.busy_pct'), '%')}"
            f"{wf}{_f(g('workflowy.control_ms'), 's', width=7)}{_f(g('opencode.answer_ms'), 's', width=8)}"
            f"{_f(g('procs.claude.n'), width=8)}{_f(g('procs.agy.n'), width=5)}{_f(g('procs.python.n'), width=4)}"
            f"{_f(g('components.nexus_daemon.cpu_pct'), '%', width=9)}{_f(g('components.nexus_daemon.ws_mb'), 'G', width=7)}")


def _median(values):
    values = sorted(values)
    return None if not values else values[len(values) // 2]


TAIL_MINUTES = 5
DEFAULT_SLOW_ROWS = 15
DEFAULT_SLOW_MODE_ROWS = 25


def _minmax_p50(records, path):
    values = [get(r, path) for r in records if type(get(r, path)) in (int, float)]
    if not values:
        return None
    values.sort()
    return values[0], values[len(values) // 2], values[-1]


def _fmt_val(value, unit=""):
    if value is None:
        return "—"
    if unit == "s":
        return f"{value / 1000:.1f}s" if value >= 1000 else f"{value:.0f}ms"
    if unit == "G":
        return f"{value / 1024:.0f}G"
    return f"{value:.0f}{unit}"


def _fmt_triple(triple, unit=""):
    if triple is None:
        return "—"
    lo, mid, hi = (_fmt_val(v, unit) for v in triple)
    return lo if lo == mid == hi else f"{lo}/{mid}/{hi}"


def summary_lines(records, slow_count, utc=False):
    """Compact min/p50/max window summary plus latest process counts."""
    tz = "UTC" if utc else "NY"
    span = f"{_clock(records[0]['t'], utc):%m-%d %H:%M}–{_clock(records[-1]['t'], utc):%H:%M} {tz}"
    wf_errs = sum(1 for r in records if "workflowy.read_ms" in (r.get("missing") or {})
                  or "workflowy" in (r.get("missing") or {}))
    host_errs = sum(1 for r in records if "claude_host" in (r.get("missing") or {}))
    wf_tail = f" ({wf_errs} err)" if wf_errs else ""
    host_tail = f" ({host_errs} err)" if host_errs else ""
    last = records[-1]
    t = lambda path, unit="": _fmt_triple(_minmax_p50(records, path), unit)  # noqa: E731
    return [
        f"Vitals · {len(records)} samples · {slow_count} slow/failed · {span}",
        "Summary (min/p50/max):",
        f"  cpu {t('cpu.busy_pct', '%')} (core {t('cpu.busiest_core_pct', '%')}) · load {t('cpu.load1')} · free {t('mem.available_mb', 'G')}",
        f"  host {t('claude_host.answer_ms', 's')}{host_tail} · lag {t('claude_host.loop_lag_max_ms', 's')} · "
        f"busy {t('claude_host.busy_pct', '%')} · oc {t('opencode.answer_ms', 's')}",
        f"  wf read {t('workflowy.read_ms', 's')}{wf_tail} · wf ctl {t('workflowy.control_ms', 's')} · "
        f"daemon {t('components.nexus_daemon.cpu_pct', '%')} · {t('components.nexus_daemon.ws_mb', 'G')}",
        f"  procs latest: claude {_fmt_val(get(last, 'procs.claude.n'))} · agy {_fmt_val(get(last, 'procs.agy.n'))} · "
        f"py {_fmt_val(get(last, 'procs.python.n'))}",
    ]


HOURLY = (("cpu.busy_pct", "cpu %"), ("cpu.busiest_core_pct", "core %"), ("claude_host.answer_ms", "host ms"),
          ("claude_host.loop_lag_max_ms", "lag ms"), ("claude_host.busy_pct", "host busy %"),
          ("workflowy.read_ms", "wf read ms"), ("workflowy.control_ms", "wf ctl ms"),
          ("opencode.answer_ms", "oc ms"), ("components.nexus_daemon.cpu_pct", "daemon %"),
          ("procs.claude.n", "claude"), ("procs.agy.n", "agy"), ("mem.available_mb", "free MB"))


def hourly(records, utc=False):
    """One summary per hour: samples, slow minutes, and for each figure its median and worst (lowest for memory)."""
    hours = {}
    for record in records:
        hours.setdefault(_clock(record["t"], utc).strftime("%Y-%m-%d %H:00"), []).append(record)
    out = []
    for hour, group in hours.items():
        row = {"hour": hour, "samples": len(group), "slow_minutes": sum(1 for r in group if slow_reasons(r))}
        for path, _ in HOURLY:
            values = [get(r, path) for r in group if type(get(r, path)) in (int, float)]
            worst = (min if path == "mem.available_mb" else max)(values) if values else None
            row[path] = {"median": _median(values), "worst": worst}
        out.append(row)
    return out


# @beacon[
#   id=oc-vitals@read,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Render vitals log windows: default text prints a min/p50/max summary, slow/failed minutes (with why, newest 15) and the last 5 minutes with a shared oc_common.cap_line omission footer (--all prints every minute); --slow, --hourly and --json keep their schemas and lazily import oc_common only when reading text.,
# ]
def read(args):
    now = time.time()
    since = parse_when(args.since or ("24h" if args.hourly else "1h"), now)
    until = parse_when(args.until, now) if args.until else now
    records = load(since, until)
    show_all = bool(getattr(args, "all", False))
    if args.hourly:
        rows = hourly(records, args.utc)
        if args.json:
            for row in rows:
                print(json.dumps(row))
            return 0
        print(f"{'hour':<16} {'n':>3} {'slow':>4}  " + " ".join(f"{label:>13}" for _, label in HOURLY))
        for row in rows:
            cells = " ".join(f"{_num(row[p]['median']) + '/' + _num(row[p]['worst']):>13}" for p, _ in HOURLY)
            print(f"{row['hour']} {row['samples']:>3} {row['slow_minutes']:>4}  {cells}")
        print("(each figure: median/worst over the hour; memory's worst is its lowest)")
        return 0
    if args.slow:
        records = [r for r in records if slow_reasons(r)]
    if args.json:
        for record in records:
            print(json.dumps(record, ensure_ascii=False))
        return 0
    if not records:
        print(f"no {'slow ' if args.slow else ''}records between {_clock(since, args.utc):%Y-%m-%d %H:%M} and "
              f"{_clock(until, args.utc):%Y-%m-%d %H:%M} ({'UTC' if args.utc else 'New York'}) in {LOG_DIR}")
        return 0
    from oc_common import cap_line, cap_list
    if args.slow:
        shown, more = cap_list(
            records,
            None if show_all else DEFAULT_SLOW_MODE_ROWS,
            flag="--all",
            noun="earlier slow minutes",
            tail=True,
        )
        print(HEADER + "   why")
        if more:
            print(more)
        for record in shown:
            print(line(record, args.utc) + "   " + "; ".join(slow_reasons(record)))
        return 0
    reasons_by_idx = {i: slow_reasons(r) for i, r in enumerate(records)}
    slow_idxs = [i for i, reasons in reasons_by_idx.items() if reasons]
    for out_line in summary_lines(records, len(slow_idxs), args.utc):
        print(out_line)
    if show_all:
        shown_idxs = list(range(len(records)))
        more = None
    else:
        kept_slow, _ = cap_list(slow_idxs, DEFAULT_SLOW_ROWS, tail=True)
        slow_omitted = len(slow_idxs) - len(kept_slow)
        recent_start = max(0, len(records) - TAIL_MINUTES)
        shown_idxs = sorted(set(kept_slow) | set(range(recent_start, len(records))))
        omitted = len(records) - len(shown_idxs)
        nominal_omitted = omitted - slow_omitted
        if omitted <= 0:
            more = None
        elif slow_omitted:
            more = cap_line(omitted, flag="--all", noun=f"minutes ({slow_omitted} slow, {nominal_omitted} nominal)")
        else:
            more = cap_line(omitted, flag="--all", noun="nominal minute" if omitted == 1 else "nominal minutes")
    has_why = any(reasons_by_idx[i] for i in shown_idxs)
    print()
    print(HEADER + ("   why" if has_why else ""))
    for i in shown_idxs:
        reasons = reasons_by_idx[i]
        tail = ("   " + "; ".join(reasons)) if reasons else ""
        print(line(records[i], args.utc) + tail)
    if more:
        print(more)
    return 0


def _num(value):
    return "—" if value is None else f"{value:.0f}" if abs(value) >= 10 else f"{value:.1f}"


# ============================================================================= the system timer

def sudo(*command, input_text=None):
    """One non-interactive sudo call (Dan's passwordless rule); a refusal names the command and stops."""
    done = subprocess.run(["sudo", "-n", *command], input=input_text, capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(f"sudo {' '.join(command)}: {(done.stderr or done.stdout or '').strip()[:300]}")
    return done.stdout


def render_units(user, home):
    """The repository's unit text with the canonical launcher (systemd-escaped), the user and the home filled in."""
    from published_source import stable_entry
    launcher = str(stable_entry("scripts/oc.sh", origin=__file__)).replace("\\", "\\\\").replace('"', '\\"') \
        .replace("%", "%%").replace("$", "$$")
    return {name: (HERE / "systemd" / name).read_text(encoding="utf-8")
            .replace("@OC_SH@", launcher).replace("@USER@", user).replace("@HOME@", home)
            for name in (f"{UNIT}.service", f"{UNIT}.timer")}


def _systemctl(*args):
    done = subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=30)
    return (done.stdout.strip() or done.stderr.strip()).splitlines()[0] if (done.stdout or done.stderr) else ""


# @beacon[
#   id=oc-vitals@install,
#   slice_labels=opc-engine,opc-runtime-code,
#   kind=ast,
#   comment=oc.sh vitals --install: writes /etc/systemd/system/oc-vitals.{service,timer} bound to the canonical stable_entry oc.sh path (each tick runs published origin/main), rewriting only changed unit text through sudo -n, then daemon-reload and enable --now; run as the user; safe to rerun.,
# ]
def install(unit_dir=UNIT_DIR, run=sudo, out=print):
    if os.geteuid() == 0:
        raise RuntimeError("run --install as the user the sampler runs as (it uses sudo -n itself), not as root")
    import pwd
    user, home = pwd.getpwuid(os.getuid()).pw_name, str(Path.home())
    for name, content in render_units(user, home).items():
        target = unit_dir / name
        current = target.read_text(encoding="utf-8") if target.exists() else None
        if current != content:
            run("tee", str(target), input_text=content)
            run("chmod", "0644", str(target))
            out(f"installed {target}")
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", "--now", f"{UNIT}.timer")
    out(f"{UNIT}.timer enabled and started: one record a minute at :{SLOT_SECOND:02d} into {LOG_DIR}")
    return 0


def uninstall(unit_dir=UNIT_DIR, run=sudo, out=print):
    if (unit_dir / f"{UNIT}.timer").exists():
        run("systemctl", "disable", "--now", f"{UNIT}.timer")
    for name in (f"{UNIT}.timer", f"{UNIT}.service"):
        if (unit_dir / name).exists():
            run("rm", "-f", str(unit_dir / name))
            out(f"removed {unit_dir / name}")
    run("systemctl", "daemon-reload")
    out(f"the log stays in {LOG_DIR} (delete it by hand if it is no longer wanted)")
    return 0


def status(unit_dir=UNIT_DIR, out=print):
    """The timer's state and the newest record's age and gaps; exit 1 when it is not installed and sampling."""
    installed = (unit_dir / f"{UNIT}.timer").exists()
    enabled = _systemctl("is-enabled", f"{UNIT}.timer") if installed else "not installed"
    active = _systemctl("is-active", f"{UNIT}.timer") if installed else "inactive"
    out(f"timer {UNIT}.timer: installed {'yes' if installed else 'no'} · enabled {enabled} · active {active}")
    now = time.time()
    records = load(now - 3600, now)
    if not records:
        out(f"log {LOG_DIR}: no record in the last hour" + ("" if installed else " (run: oc.sh vitals --install)"))
        return 1
    newest = records[-1]
    age = now - newest["t"]
    failed = [f"{path}: {why}" for path, why in (newest.get("missing") or {}).items()
              if not any(word in why for word in BENIGN)]
    out(f"log {LOG_DIR}: {len(records)} records in the last hour; newest {age:.0f} s ago "
        f"(sampler {get(newest, 'sampler.wall_ms')} ms wall, {get(newest, 'sampler.cpu_ms')} ms CPU)")
    out("newest record: every source answered" if not failed else "newest record, sources that failed: " +
        "; ".join(failed))
    files = sorted(LOG_DIR.glob("*.jsonl*"))
    size = sum(path.stat().st_size for path in files)
    out(f"files: {len(files)} days, {size / MB:.1f} MB; kept {RETAIN_DAYS} days; backed up with WSL backup group A")
    return 0 if installed and enabled == "enabled" and active == "active" and age < 180 else 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog="oc.sh vitals", description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n\n", 1)[1])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--sample", action="store_true", help="take one sample and append it (what the timer runs)")
    mode.add_argument("--install", action="store_true", help="install and start the system timer (sudo -n)")
    mode.add_argument("--status", action="store_true", help="the timer's state and the newest record (exit 1: not sampling)")
    mode.add_argument("--uninstall", action="store_true", help="stop and remove the system timer; the log stays")
    parser.add_argument("--slot", type=int, help=argparse.SUPPRESS)   # the timer's second, for sampler.start_lag_ms
    parser.add_argument("--since", help="window start: 30m, 6h, 2d or an ISO time (default 1h; --hourly 24h)")
    parser.add_argument("--until", help="window end, same forms (default now)")
    parser.add_argument("--slow", action="store_true", help="only slow minutes and failed sources, with why")
    parser.add_argument("--all", action="store_true", help="every minute in the window (uncaps default and --slow)")
    parser.add_argument("--hourly", action="store_true", help="one summary line an hour")
    parser.add_argument("--json", action="store_true", help="JSON lines instead of text")
    parser.add_argument("--utc", action="store_true", help="times in UTC (default New York)")
    args = parser.parse_args(argv)
    try:
        if args.sample:
            return sample(slot=args.slot)
        if args.install:
            return install()
        if args.uninstall:
            return uninstall()
        if args.status:
            return status()
        return read(args)
    except RuntimeError as error:
        print(f"vitals: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    code = main()
    if "--sample" in sys.argv[1:]:
        # The record is written. A probe left behind past its timeout must not hold the process open (asyncio's
        # worker threads are joined at exit), so the sampler ends here, every minute, whatever is still waiting.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    sys.exit(code)
