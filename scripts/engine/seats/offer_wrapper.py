#!/usr/bin/env python3
"""Detached Desk offer wrapper (P3 [ap:Y1I5DT] rev 2.6 §E3.1).

Started by ``engine.seats.batch._offer`` in its own transient systemd user unit (``oc-desk-offer-<token>``)
or detached session so a keeper pass never waits on ``oc.sh desk run`` and a keeper restart neither kills
the wrapper nor loses its files.

Protocol inside ``--dir``:
1. Atomically writes ``started`` (``{pid, start, unit, at}``).
2. Runs ``batch._desk`` (``oc.sh desk run --batch-file F --json --offer-token T --offer-role R --offer-batch B``).
3. Atomically writes ``stdout``, ``stderr``, and finally ``exit`` (``{code, at}``).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time

SCRIPTS = Path(__file__).resolve().parents[2]
# Run by path, Python puts this file's own directory (engine/seats) first on sys.path, where seats/queue.py
# shadows the stdlib `queue` that concurrent.futures.thread imports: import the package from scripts/, never
# from beside its own modules.
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [entry for entry in sys.path if os.path.abspath(entry or os.getcwd()) != _HERE]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from engine.seats import batch  # noqa: E402


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _current_unit(fallback: str | None) -> str | None:
    try:
        text = Path("/proc/self/cgroup").read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            for part in reversed(line.split("/")):
                if part.endswith(".service") and part.startswith(batch.OFFER_UNIT_PREFIX):
                    return part[:-len(".service")]
    except OSError:
        pass
    return fallback if os.environ.get("INVOCATION_ID") else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", required=True, dest="offer_dir")
    parser.add_argument("--batch-file", required=True)
    parser.add_argument("--offer-token", required=True)
    parser.add_argument("--offer-role", required=True)
    parser.add_argument("--offer-batch", required=True)
    parser.add_argument("--unit", default=None)
    parser.add_argument("--launcher", default=None)
    args = parser.parse_args(argv)

    folder = Path(args.offer_dir)
    folder.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    started = {
        "pid": pid,
        "start": batch._proc_start(pid),
        "unit": _current_unit(args.unit),
        "at": time.time(),
    }
    _write_atomic(folder / "started", json.dumps(started, ensure_ascii=False, sort_keys=True) + "\n")

    rc, out, err = batch._desk(
        args.batch_file,
        offer_token=args.offer_token,
        offer_role=args.offer_role,
        offer_batch=args.offer_batch,
        launcher=args.launcher,
    )
    _write_atomic(folder / "stdout", out or "")
    _write_atomic(folder / "stderr", err or "")
    _write_atomic(folder / "exit", json.dumps({"code": rc, "at": time.time()}, ensure_ascii=False, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
