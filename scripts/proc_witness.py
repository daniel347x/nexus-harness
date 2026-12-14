"""CLI wrapper over I-9 (engine.state.process) for resident service registrations and pid-cpu display.

Every process liveness judgment delegates exclusively to ``engine.state.process.read_process`` and
``capture_witness``. ``verify`` and ``pid-cpu`` keep ``alive``, ``gone``, and ``not known`` distinct
across human text (``process <value>``), JSON (``"process"``, never a legacy ``"alive"`` boolean),
and exit codes (0 = alive, 1 = gone, 2 = corrupt registration on verify, 3 = not known).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time

from engine.state.process import capture_witness, read_process


PROC = Path("/proc")
BOOT_ID_PATH = PROC / "sys" / "kernel" / "random" / "boot_id"
RUNTIME_SCHEMA = "service-runtime/1"


def _read_stat_display(pid: int) -> tuple[str, int] | None:
    """Read (state, utime + stime) as display figures only; never judges liveness."""
    try:
        text = (PROC / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    end = text.rfind(")")
    if end < 0 or text[end + 1 : end + 2] != " ":
        return None
    fields = text[end + 2 :].split()
    if len(fields) < 20:
        return None
    try:
        ticks = int(fields[11]) + int(fields[12])
    except ValueError:
        return None
    return fields[0], ticks


def _read_rss_bytes(pid: int) -> int | None:
    """Read kernel VmRSS in bytes as a display figure, or None if unavailable (never fabricated 0)."""
    try:
        for line in (PROC / str(pid) / "status").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _emit_verify(as_json: bool, payload: dict, text: str, code: int) -> int:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(text)
    return code


def _write(args) -> int:
    """Publish one complete ``service-runtime/1`` registration for a live pid, atomically."""
    witness = capture_witness(args.pid, proc=PROC, boot_id_path=BOOT_ID_PATH)
    if witness is None:
        print(f"proc_witness.py: no live process for pid {args.pid}", file=sys.stderr)
        return 1
    record = {
        "schema": RUNTIME_SCHEMA,
        "service": args.service,
        "pid": witness["pid"],
        "start_ticks": witness["pid_start"],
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
    """Answer whether one registration names a live process strictly via I-9 read_process."""
    path = Path(args.file)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _emit_verify(
            args.json,
            {"ok": False, "process": "not known", "reason": "missing"},
            "process not known (missing)",
            3,
        )
    except UnicodeDecodeError:
        return _emit_verify(
            args.json,
            {"ok": False, "process": "not known", "reason": "corrupt"},
            "corrupt: invalid utf-8 (process not known)",
            2,
        )
    except OSError:
        return _emit_verify(
            args.json,
            {"ok": False, "process": "not known", "reason": "unreadable"},
            "process not known (unreadable)",
            3,
        )

    try:
        data = json.loads(raw)
    except ValueError:
        return _emit_verify(
            args.json,
            {"ok": False, "process": "not known", "reason": "corrupt"},
            "corrupt: invalid json (process not known)",
            2,
        )

    if (
        not isinstance(data, dict)
        or data.get("schema") != RUNTIME_SCHEMA
        or type(data.get("pid")) is not int
        or type(data.get("start_ticks")) is not int
    ):
        return _emit_verify(
            args.json,
            {"ok": False, "process": "not known", "reason": "corrupt"},
            "corrupt: invalid registration (process not known)",
            2,
        )

    status = read_process(
        data["pid"],
        data["start_ticks"],
        data.get("boot_id"),
        proc=PROC,
        boot_id_path=BOOT_ID_PATH,
    )
    if status == "alive":
        clean_data = {k: v for k, v in data.items() if k != "alive"}
        return _emit_verify(
            args.json,
            {"ok": True, **clean_data, "process": "alive"},
            f"process alive: pid {data['pid']} start_ticks {data['start_ticks']}",
            0,
        )
    if status == "gone":
        return _emit_verify(
            args.json,
            {"ok": False, "process": "gone", "pid": data["pid"]},
            f"process gone: pid {data['pid']}",
            1,
        )
    return _emit_verify(
        args.json,
        {"ok": False, "process": "not known", "reason": "not_known", "pid": data["pid"]},
        f"process not known: pid {data['pid']}",
        3,
    )


def _pid_cpu(args) -> int:
    """Sample CPU and RSS display figures for one pid, judging liveness strictly via I-9."""
    witness = capture_witness(args.pid, proc=PROC, boot_id_path=BOOT_ID_PATH)
    if witness is None:
        sample = {
            "pid": args.pid,
            "process": "not known",
            "state": None,
            "cpu_pct": None,
            "rss_bytes": None,
            "pid_start": None,
            "boot_id": None,
        }
        code = 3
    else:
        before = _read_stat_display(witness["pid"])
        hz = os.sysconf("SC_CLK_TCK")
        started = time.monotonic()
        time.sleep(max(0.0, args.sample_ms / 1000.0))
        elapsed = max(time.monotonic() - started, 1e-6)
        after = _read_stat_display(witness["pid"])
        rss = _read_rss_bytes(witness["pid"])
        status = read_process(
            witness["pid"],
            witness["pid_start"],
            witness["boot_id"],
            proc=PROC,
            boot_id_path=BOOT_ID_PATH,
        )
        if status == "alive":
            state = after[0] if after is not None else None
            cpu_pct = (
                round(max(0.0, (after[1] - before[1]) / hz / elapsed * 100.0), 2)
                if before is not None and after is not None
                else None
            )
            rss_bytes = rss
            code = 0
        else:
            state = None
            cpu_pct = None
            rss_bytes = None
            code = 1 if status == "gone" else 3
        sample = {
            "pid": witness["pid"],
            "process": status,
            "state": state,
            "cpu_pct": cpu_pct,
            "rss_bytes": rss_bytes,
            "pid_start": witness["pid_start"],
            "boot_id": witness["boot_id"],
        }

    if args.json:
        print(json.dumps(sample, ensure_ascii=False, sort_keys=True))
    else:
        pct_str = f"{sample['cpu_pct']}%" if sample["cpu_pct"] is not None else "?"
        rss_str = f"{sample['rss_bytes']} bytes" if sample["rss_bytes"] is not None else "?"
        print(
            f"pid {sample['pid']} process {sample['process']} state {sample['state'] or '?'} "
            f"cpu {pct_str} rss {rss_str}"
        )
    return code


# @beacon[
#   id=proc-witness@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=CLI over I-9 (engine.state.process): write publishes service-runtime/1 only from a complete capture_witness, verify and pid-cpu report three-value process (alive/gone/not known) with distinct exits 0/1/3 (2 corrupt on verify) and no legacy alive boolean or stat-based liveness judgment.,
# ]
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="proc_witness.py",
        description="Read, register and verify one Linux process identity via I-9.",
    )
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
