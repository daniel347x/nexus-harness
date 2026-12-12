"""One stdlib witness of a Linux process's identity, safe against zombies and PID reuse.

The host callers that watch a launched process each used to parse ``/proc/<pid>/stat`` themselves, and one of
them could not tell a zombie from a live process. This module is the single reading: a witness is comparable
only on the boot that recorded it, so a witness carries ``boot_id`` beside the kernel's start tick.

The same reading serves the resident services: ``write`` publishes one ``service-runtime/1`` registration
beside a ``.pid`` file, ``verify`` answers whether that registration still names the exact live process, and
``pid-cpu`` samples the reading instead of every caller owning a raw stat parser.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path


PROC = Path("/proc")
BOOT_ID_PATH = PROC / "sys" / "kernel" / "random" / "boot_id"
DEAD_STATES = frozenset({"Z", "X"})
RUNTIME_SCHEMA = "service-runtime/1"


def boot_id() -> str | None:
    """This boot's id, or None where the kernel exposes none (non-Linux, unreadable)."""
    try:
        value = BOOT_ID_PATH.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return value or None


def _read_stat(pid: int) -> str | None:
    try:
        return (PROC / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _parse_stat(text: str) -> dict | None:
    """Fields 3 onward of one ``/proc/<pid>/stat`` line; ``comm`` may hold spaces and parentheses."""
    end = text.rfind(")")
    if end < 0:
        return None
    fields = text[end + 2:].split()
    if len(fields) < 20:
        return None
    try:
        start_ticks = int(fields[19])
    except ValueError:
        return None
    return {"state": fields[0], "start_ticks": start_ticks}


# @beacon[
#   id=proc-witness@proc_witness,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Read one Linux process witness from /proc/<pid>/stat after the final ')' (comm may contain spaces and parentheses), returning None for a zombie, dead, absent or invalid pid, with the boot id that keeps a recorded start tick comparable across reboots.,
# ]
def proc_witness(pid: int, *, include_boot_id: bool = True) -> dict | None:
    """One live process's identity witness, or None when it is not a live process now."""
    if type(pid) is not int or pid <= 0:
        return None
    text = _read_stat(pid)
    if text is None:
        return None
    parsed = _parse_stat(text)
    if parsed is None or parsed["state"] in DEAD_STATES:
        return None
    return {"pid": pid, "start_ticks": parsed["start_ticks"], "state": parsed["state"],
            "boot_id": boot_id() if include_boot_id else None}


def _start_ticks(value) -> int | None:
    """A start tick as this module writes it (int) or as a legacy host witness wrote it (decimal str)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


# @beacon[
#   id=proc-witness@witness_matches,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Compare live PID and start ticks without rereading the boot inside proc_witness; honor an explicit current boot and reject an unverified or mismatched recorded boot while retaining legacy witnesses without boot IDs.,
# ]
def witness_matches(recorded: dict | None, *, current_boot_id: str | None = None) -> bool | None:
    """Whether a recorded witness still names the same live process; None when the record is unusable.

    False is the fail-closed answer for a gone, zombie, reused or cross-boot PID, or an unverified recorded boot.
    An explicit current boot is authoritative; legacy witnesses without a boot ID still compare PID and ticks.
    """
    if not isinstance(recorded, dict):
        return None
    pid = recorded.get("pid")
    start_ticks = _start_ticks(recorded.get("start_ticks"))
    if type(pid) is not int or pid <= 0 or start_ticks is None:
        return None
    boot = recorded.get("boot_id")
    current = current_boot_id if current_boot_id is not None else boot_id()
    if boot is not None and (current is None or boot != current):
        return False
    live = proc_witness(pid, include_boot_id=False)
    if live is None or live["start_ticks"] != start_ticks:
        return False
    return True


# @beacon[
#   id=proc-witness@process_group_alive,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Read whether any non-zombie process on the recorded boot still belongs to a process group, using the shared proc root and stat reader. A missing group or a different boot is gone; unreadable boot or proc enumeration raises OSError so callers retain unknown rather than declaring a live child dead.,
# ]
def process_group_alive(pgid, boot=None) -> bool:
    """The allocator's process-group witness through the shared process owner; no writes or signals."""
    if not pgid:
        return False
    if boot:
        current = boot_id()
        if current is None:
            raise OSError("proc_boot_id_unreadable")
        if current != boot:
            return False
    try:
        entries = list(PROC.iterdir())
    except OSError as error:
        raise OSError(f"proc_unreadable: {error}") from error
    for entry in entries:
        if not entry.name.isdigit():
            continue
        text = _read_stat(int(entry.name))
        if text is None:
            continue
        end = text.rfind(")")
        if end < 0:
            continue
        parts = text[end + 2:].split()
        if len(parts) < 3 or parts[0] in DEAD_STATES:
            continue
        if parts[2] == str(pgid):
            return True
    return False


def _stat_fields(pid: int, *, proc: Path | None = None) -> list[str] | None:
    """Fields 3 onward of one ``/proc/<pid>/stat`` line, or None when the pid is absent or malformed."""
    if proc is None:
        text = _read_stat(pid)
    else:
        try:
            text = (proc / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = None
    if text is None:
        return None
    end = text.rfind(")")
    if end < 0:
        return None
    fields = text[end + 2:].split()
    if len(fields) < 20:
        return None
    return fields


# @beacon[
#   id=proc-witness@read_cpu_counters,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Read one process's CPU ticks and the proc uptime through the shared stat parser, honoring an explicit proc root for isolated callers and tests. Missing or malformed counters raise rather than inventing a low CPU reading; identity admission remains with proc_witness and witness_matches.,
# ]
def read_cpu_counters(pid: int, *, proc: Path | None = None) -> dict:
    """One counter sample without a sleep; the caller owns its identity check and interval calculation."""
    root = PROC if proc is None else proc
    fields = _stat_fields(pid, proc=root)
    if fields is None:
        raise ValueError("process counters unavailable")
    return {"ticks": int(fields[11]) + int(fields[12]),
            "at": float((root / "uptime").read_text(encoding="utf-8").split()[0]),
            "hz": os.sysconf("SC_CLK_TCK")}


def _rss_bytes(pid: int) -> int:
    """The resident set size the kernel reports for one pid, in bytes (0 when it cannot be read)."""
    try:
        for line in (PROC / str(pid) / "status").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _cpu_sample(pid: int, sample_ms: int) -> dict:
    """One CPU/RSS sample of a pid, describing a dead, zombie or reused identity without inventing live counters."""
    boot = boot_id()
    fields = _stat_fields(pid)
    if fields is None:
        return {"pid": pid, "alive": False, "state": "", "cpu_pct": 0.0, "rss_bytes": 0,
                "start_ticks": None, "boot_id": boot}
    state = fields[0]
    try:
        start_ticks = int(fields[19])
    except (ValueError, IndexError):
        start_ticks = None
    if state in DEAD_STATES or start_ticks is None:
        return {"pid": pid, "alive": False, "state": state, "cpu_pct": 0.0, "rss_bytes": 0,
                "start_ticks": start_ticks, "boot_id": boot}
    try:
        ticks0 = int(fields[11]) + int(fields[12])
    except (ValueError, IndexError):
        ticks0 = 0
    hz = os.sysconf("SC_CLK_TCK")
    started = time.monotonic()
    time.sleep(max(0.0, sample_ms / 1000.0))
    elapsed = max(time.monotonic() - started, 1e-6)
    after = _stat_fields(pid)
    if after is None:
        return {"pid": pid, "alive": False, "state": "", "cpu_pct": 0.0, "rss_bytes": 0,
                "start_ticks": start_ticks, "boot_id": boot}
    state = after[0]
    try:
        ticks1 = int(after[11]) + int(after[12])
        start_after = int(after[19])
    except (ValueError, IndexError):
        return {"pid": pid, "alive": False, "state": state, "cpu_pct": 0.0, "rss_bytes": 0,
                "start_ticks": start_ticks, "boot_id": boot}
    if state in DEAD_STATES or start_after != start_ticks:
        return {"pid": pid, "alive": False, "state": state, "cpu_pct": 0.0, "rss_bytes": 0,
                "start_ticks": start_after, "boot_id": boot}
    cpu_pct = round(max(0.0, (ticks1 - ticks0) / hz / elapsed * 100.0), 2)
    return {"pid": pid, "alive": True, "state": state, "cpu_pct": cpu_pct,
            "rss_bytes": _rss_bytes(pid), "start_ticks": start_ticks, "boot_id": boot}


def _emit(as_json: bool, payload: dict, code: int) -> int:
    """One verb's answer: the structured payload on --json, else a terse human line; always the given exit."""
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    elif payload.get("ok") is False:
        print(f"{payload.get('reason')}: {payload.get('pid', '')}".rstrip())
    elif payload.get("ok") is True:
        print(f"live: pid {payload.get('pid')} start_ticks {payload.get('start_ticks')}")
    else:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return code


def _write(args) -> int:
    """Publish one complete ``service-runtime/1`` registration for a live pid, atomically."""
    witness = proc_witness(args.pid)
    if witness is None:
        print(f"proc_witness.py: no live process for pid {args.pid}", file=sys.stderr)
        return 1
    record = {
        "schema": RUNTIME_SCHEMA,
        "service": args.service,
        "pid": witness["pid"],
        "start_ticks": witness["start_ticks"],
        "boot_id": witness["boot_id"],
        "commit": args.commit or "",
        "mode": args.mode or "published",
        "started_at": time.time(),
    }
    if args.port is not None:
        record["port"] = args.port
    target = Path(args.file)
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.parent / f".{target.name}.{os.getpid()}.tmp"
    try:
        with open(staged, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staged, target)
    except BaseException:
        try:
            staged.unlink()
        except OSError:
            pass
        raise
    return 0


def _verify(args) -> int:
    """Answer whether one registration still names the exact live process it recorded."""
    path = Path(args.file)
    if not path.exists():
        return _emit(args.json, {"ok": False, "reason": "missing"}, 1)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _emit(args.json, {"ok": False, "reason": "corrupt"}, 2)
    if (not isinstance(data, dict) or data.get("schema") != RUNTIME_SCHEMA
            or type(data.get("pid")) is not int or type(data.get("start_ticks")) is not int):
        return _emit(args.json, {"ok": False, "reason": "corrupt"}, 2)
    if witness_matches(data) is True:
        return _emit(args.json, {"ok": True, **data}, 0)
    return _emit(args.json, {"ok": False, "reason": "mismatch", "pid": data.get("pid")}, 1)


def _pid_cpu(args) -> int:
    sample = _cpu_sample(args.pid, args.sample_ms)
    if args.json:
        print(json.dumps(sample, ensure_ascii=False, sort_keys=True))
    else:
        print(f"pid {sample['pid']} alive {sample['alive']} state {sample['state'] or '?'} "
              f"cpu {sample['cpu_pct']}% rss {sample['rss_bytes']} bytes")
    return 0 if sample["alive"] else 1


# @beacon[
#   id=proc-witness@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The proc_witness CLI behind the resident service-runtime/1 registrations: write atomically publishes one live witness (pid, start ticks, boot id, commit, mode, port) beside a .pid file, verify answers 0 for the exact live identity and 1 for a missing, dead, reused or cross-boot one and 2 for a corrupt record, and pid-cpu samples /proc/<pid>/stat and VmRSS with the same safe comm parsing and no invented counters for a dead identity.,
# ]
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="proc_witness.py",
                                     description="Read, register and verify one Linux process identity.")
    sub = parser.add_subparsers(dest="verb", required=True)

    write = sub.add_parser("write", help="publish one service-runtime/1 registration for a live pid")
    write.add_argument("--file", required=True)
    write.add_argument("--service", required=True)
    write.add_argument("--pid", type=int, required=True)
    write.add_argument("--port", type=int)
    write.add_argument("--commit", default="")
    write.add_argument("--mode", default="published")

    verify = sub.add_parser("verify", help="verify a registration against the live process table")
    verify.add_argument("--file", required=True)
    verify.add_argument("--json", action="store_true")

    pid_cpu = sub.add_parser("pid-cpu", help="sample one pid's CPU percentage and resident memory")
    pid_cpu.add_argument("--pid", type=int, required=True)
    pid_cpu.add_argument("--sample-ms", type=int, default=1000)
    pid_cpu.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    if args.verb == "write":
        return _write(args)
    if args.verb == "verify":
        return _verify(args)
    return _pid_cpu(args)


if __name__ == "__main__":
    raise SystemExit(main())
