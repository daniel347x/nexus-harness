"""Bounded recent diagnostic tails, never operation receipts. Shared by the pane's two log writers."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import gzip
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

MAX_BYTES = 4 * 1024 * 1024
KEEP_BYTES = 2 * 1024 * 1024
CHUNK_BYTES = 64 * 1024


@contextmanager
def _locked(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Retain the inode: no renamed file that a concurrent writer could keep growing forever.
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT, 0o600), "r+b", buffering=0) as out:
        fcntl.flock(out, fcntl.LOCK_EX)
        yield out


def _tail(data):
    tail = data[-KEEP_BYTES:]
    # Prefer whole diagnostic lines; a single huge line still has a bounded tail.
    newline = tail.find(b"\n")
    return tail[newline + 1:] if newline >= 0 and newline < len(tail) - 1 else tail


def _trim(out, incoming=b""):
    size = out.seek(0, os.SEEK_END)
    if size + len(incoming) > MAX_BYTES:
        if len(incoming) >= KEEP_BYTES:
            tail = _tail(incoming)
        else:
            out.seek(max(0, size - KEEP_BYTES))
            tail = _tail(out.read() + incoming)
        out.seek(0)
        out.write(tail)
        out.truncate()
    else:
        out.write(incoming)


# @beacon[
#   id=opc-history@preserve_history_log,
#   slice_labels=opc-history,opc-pane,
#   kind=ast,
#   comment=Before the first history diagnostic trim preserve the legacy mixed log byte-for-byte in one fixed gzip; older restore/prune receipts survive the cut-over. New receipts belong to oc_history.history_log's unrotated operations log.,
# ]
def preserve_history_log(out, path):
    """Called under the log inode lock, before any trim; publish one complete legacy image only."""
    if path.name != "history.log" or not os.fstat(out.fileno()).st_size:
        return
    target = path.with_name("history-operations-legacy.log.gz")
    if target.exists():
        return
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".history-legacy-", suffix=".gz")
    try:
        with os.fdopen(fd, "wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=1) as zipped:
                out.seek(0)
                shutil.copyfileobj(out, zipped, 1024 * 1024)
            raw.flush()
            os.fsync(raw.fileno())
        os.replace(tmp, target)
    finally:
        Path(tmp).unlink(missing_ok=True)


# @beacon[
#   id=opc-pane@DiagnosticLog,
#   slice_labels=opc-pane,opc-history,
#   kind=ast,
#   comment=Shared write-time diagnostic tail: at most 4 MiB per log and a recent 2 MiB tail on overflow or oversized startup; inode flock serializes writers without stranded descriptors. The legacy mixed history log is preserved once before trimming; new operation receipts use their separate unrotated sink.,
# ]
class DiagnosticLog:
    """Small text/byte sink; subprocess output is drained through write(), never its raw descriptor."""
    def __init__(self, path):
        self.path = Path(path)
        self.trim()

    def trim(self):
        with _locked(self.path) as out:
            preserve_history_log(out, self.path)
            _trim(out)

    def write(self, data):
        raw = data.encode("utf-8", errors="replace") if isinstance(data, str) else data
        with _locked(self.path) as out:
            _trim(out, raw)
        return len(data)


def copy_stream(source, out):
    """Drain bytes promptly even without newlines; never accumulate a child's whole output."""
    while chunk := source.read1(CHUNK_BYTES):
        out.write(chunk)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args[0:1] == ["--run"]:
        log = DiagnosticLog(args[1])
        with subprocess.Popen(args[2:], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT) as child:
            copy_stream(child.stdout, log)
            return child.wait()
    trim_only = args[0:1] == ["--trim"]
    log = DiagnosticLog(args[-1])
    if not trim_only:
        copy_stream(sys.stdin.buffer, log)
    return 0


if __name__ == "__main__":
    sys.exit(main())
