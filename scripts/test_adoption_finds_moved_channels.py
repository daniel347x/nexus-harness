"""A warm restart adopts a live native process wherever it keeps its run folder's channels.

Neon's `agy acp` moves stdout.bin/stderr.bin to higher descriptors and points 1/2 at its own log; the old
adoption check demanded descriptors 0/1/2, so every warm restart orphaned every live Neon session (Desk-1102,
12-17). Claude keeps them on 0/1/2 and duplicates them (fd 5/6). One check now serves both: the process must
hold each channel file, with the right access, on some descriptor. Real child processes, real /proc.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from claude_headless import channels
from engine.state.process import capture_witness

AGY_LIKE = r"""
import os, time
os.dup2(1, 10); os.dup2(2, 11)            # keep the channels, like agy
log = os.open(os.environ["LOG"], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
os.dup2(log, 1); os.dup2(log, 2)          # then point 1/2 at its own log
os.write(10, b"ready\n")
time.sleep(60)
"""

CLAUDE_LIKE = r"""
import os, time
os.dup(1); os.dup(2)                      # duplicates, as the Claude CLI holds them
os.write(1, b"ready\n")
time.sleep(60)
"""

DROPS_STDOUT = r"""
import os, time
os.write(1, b"ready\n")
null = os.open(os.devnull, os.O_WRONLY)
os.dup2(null, 1)                          # no descriptor holds stdout.bin any more
time.sleep(60)
"""


def _run_dir(tmp_path: Path) -> Path:
    run_dir = tmp_path / "g000001"
    run_dir.mkdir()
    os.mkfifo(run_dir / "stdin.fifo", 0o600)
    (run_dir / "stdout.bin").write_bytes(b"")
    (run_dir / "stderr.bin").write_bytes(b"")
    return run_dir


def _spawn(run_dir: Path, code: str, tmp_path: Path) -> subprocess.Popen:
    fds = [os.open(run_dir / "stdin.fifo", os.O_RDWR)]
    fds += [os.open(run_dir / name, os.O_WRONLY | os.O_APPEND) for name in ("stdout.bin", "stderr.bin")]
    try:
        child = subprocess.Popen([sys.executable, "-c", code], stdin=fds[0], stdout=fds[1], stderr=fds[2],
                                 env={**os.environ, "LOG": str(tmp_path / "native.log")}, close_fds=True)
    finally:
        for fd in fds:
            os.close(fd)
    deadline = time.monotonic() + 10
    while b"ready" not in (run_dir / "stdout.bin").read_bytes():
        assert time.monotonic() < deadline, "child never became ready"
        time.sleep(0.02)
    return child


@pytest.mark.parametrize("code", [AGY_LIKE, CLAUDE_LIKE], ids=["agy-moves-channels", "claude-duplicates-channels"])
def test_a_live_process_is_adopted_wherever_it_keeps_its_channels(tmp_path, code):
    run_dir = _run_dir(tmp_path)
    child = _spawn(run_dir, code, tmp_path)
    try:
        process = channels.attach(child.pid, run_dir=run_dir, proof=capture_witness(child.pid))
        assert process.pid == child.pid
        process.close_readers()
    finally:
        child.kill()
        child.wait()


def test_a_process_that_no_longer_holds_its_stdout_is_refused_by_name(tmp_path):
    run_dir = _run_dir(tmp_path)
    child = _spawn(run_dir, DROPS_STDOUT, tmp_path)
    try:
        with pytest.raises(ValueError, match="does not hold its channel: stdout.bin"):
            channels.attach(child.pid, run_dir=run_dir, proof=capture_witness(child.pid))
    finally:
        child.kill()
        child.wait()
