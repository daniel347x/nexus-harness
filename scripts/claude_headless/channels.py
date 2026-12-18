"""Kernel-held native stdio channels (FIFO-only, zero-buffered stdin, I-9 OS process reads).

Protocol 1 (``channels: 1``) owns ``stdin.fifo``, ``stdout.bin`` and ``stderr.bin`` per generation.
``spawn`` and ``attach`` are synchronous; ``Input.connect`` sets ``set_write_buffer_limits(high=0, low=0)``
so ``drain()`` returns only once every byte of a frame has left Python's buffer into the kernel pipe.
Process liveness uses strictly ``engine.state.process.{read_process, capture_witness}`` and
``close_task.open_verified_pidfd`` — never collapsing ``"not known"`` into ``"gone"``.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import errno
import fcntl
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
from typing import Any

_SCRIPTS = str(Path(__file__).resolve().parents[1])
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from engine.state.process import BOOT_ID_PATH, PROC, capture_witness, read_process
from .errors import coded
from .store import sync_directory

TAIL_SECONDS = 0.05
FIFO_BYTES = 1024 * 1024


class SetupError(OSError):
    """FIFO/channel preparation failed before spawn; refuses by name with no pipe-lane fallback."""


class ShortFile(OSError):
    """A channel file is shorter than its committed read_offset. Never parse a replacement prefix."""


class ProcessNotKnownError(RuntimeError):
    """OS process liveness returned 'not known'; never collapsed into 'gone'."""

    def __init__(self, message: str = "process state is not known") -> None:
        super().__init__(message)
        coded(self, "process_not_known")


def _witness_fields(proof: Any) -> tuple[Any, Any, Any]:
    if not isinstance(proof, dict):
        return (None, None, None)
    pid = proof.get("pid")
    pid_start = proof.get("pid_start")
    boot_id = proof.get("boot_id")
    return (pid, pid_start, boot_id)


def _check_proof(
    proof: Any,
    *,
    proc: Path = PROC,
    boot_id_path: Path = BOOT_ID_PATH,
) -> str:
    pid, pid_start, boot_id = _witness_fields(proof)
    return read_process(pid, pid_start, boot_id, proc=proc, boot_id_path=boot_id_path)


class WriteProtocol(asyncio.streams.FlowControlMixin):
    """StreamWriter flow control plus the close waiter FlowControlMixin lacks."""

    def __init__(self) -> None:
        super().__init__()
        self.closed: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def connection_lost(self, exc: BaseException | None) -> None:
        super().connection_lost(exc)
        if not self.closed.done():
            if exc is None:
                self.closed.set_result(None)
            else:
                self.closed.set_exception(exc)

    def _get_close_waiter(self, stream: Any) -> asyncio.Future[None]:
        return self.closed


class Input:
    """Deferred zero-buffered FIFO writer: drain() returns only once every byte is in the kernel pipe."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.writer: asyncio.StreamWriter | None = None
        self.closed = False

    async def connect(self) -> None:
        if self.writer is not None or self.closed:
            return
        loop = asyncio.get_running_loop()
        fd = os.open(self.path, os.O_WRONLY | os.O_NONBLOCK)
        pipe = os.fdopen(fd, "wb", buffering=0)
        try:
            transport, protocol = await loop.connect_write_pipe(WriteProtocol, pipe)
        except BaseException:
            pipe.close()
            raise
        # U3-P3: zero write-buffer limits ensure drain() returns only once every byte leaves Python into the pipe.
        transport.set_write_buffer_limits(high=0, low=0)
        self.writer = asyncio.StreamWriter(transport, protocol, None, loop)
        if self.closed:
            self.writer.close()

    def write(self, data: bytes) -> None:
        if self.closed or self.writer is None:
            raise BrokenPipeError("native input is closed")
        self.writer.write(data)

    async def drain(self) -> None:
        if self.writer is None:
            if self.closed:
                raise BrokenPipeError("native input is closed")
            return
        await self.writer.drain()

    def close(self) -> None:
        self.closed = True
        if self.writer is not None:
            self.writer.close()

    async def wait_closed(self) -> None:
        if self.writer is not None:
            await self.writer.wait_closed()


class Reader:
    """pread cursor woken by the host's shared tail_tick, never file EOF while the child lives."""

    def __init__(self, process: "Process", path: str | os.PathLike[str], offset: int) -> None:
        self.process = process
        self.path = Path(path)
        self.fd: int | None = os.open(self.path, os.O_RDONLY)
        self.offset = self.checkpoint = int(offset)
        self.last_offset = int(offset)
        self.revision = 0
        self.wake = asyncio.Event()
        self.error: OSError | None = None
        self.yield_read = False

    def size(self) -> int:
        return os.fstat(self.fd).st_size if self.fd is not None else self.path.stat().st_size

    def tick(self) -> None:
        if self.fd is None or self.process.paused:
            return
        try:
            size = self.size()
            if size < self.checkpoint:
                raise ShortFile("channel shorter than committed read_offset")
            if size > self.offset or self.process.returncode is not None:
                self.wake.set()
        except OSError as error:
            self.error = error
            self.wake.set()

    async def read(self, n: int) -> bytes:
        if self.yield_read:
            self.yield_read = False
            await asyncio.sleep(0)
        while True:
            self.wake.clear()
            if not self.process.paused:
                if self.error:
                    error, self.error = self.error, None
                    raise error
                if self.fd is None:
                    return b""
                size = self.size()
                if size < self.checkpoint:
                    raise ShortFile("channel shorter than committed read_offset")
                data = os.pread(self.fd, n, self.offset)
                if data:
                    self.last_offset = self.offset
                    self.offset += len(data)
                    self.yield_read = True
                    return data
                if self.process.returncode is not None:
                    return b""
            await self.wake.wait()

    def retained(self) -> int:
        if self.fd is not None:
            os.fsync(self.fd)
        return self.last_offset

    def reset(self, offset: int) -> None:
        size = self.size()
        if size < offset:
            raise ShortFile("channel shorter than committed read_offset")
        self.offset = self.checkpoint = int(offset)
        self.revision += 1
        self.error = None
        self.wake.set()

    def at_size(self) -> bool:
        return self.offset == self.size()


# @beacon[
#   id=opc-channels@Process,
#   slice_labels=opc-basic,opc-claude-restart,opc-claude-host-sessions,
#   kind=ast,
#   comment=FIFO/file process seam using verified pidfd exit notification and I-9 read_process without collapsing not known into gone; stdin uses zero-buffered Input and terminate uses pidfd_send_signal.,
# ]
class Process:
    """FIFO-backed child handle with verified pidfd exit observation and I-9 liveness checks."""

    def __init__(
        self,
        pid: int | None,
        run_dir: str | os.PathLike[str],
        proof: dict[str, Any] | None,
        *,
        popen: subprocess.Popen | None = None,
        stdout_offset: int = 0,
        stderr_offset: int = 0,
        proc: Path = PROC,
        boot_id_path: Path = BOOT_ID_PATH,
    ) -> None:
        self.pid = pid
        self.proof = proof
        self.popen = popen
        self.proc = Path(proc)
        self.boot_id_path = Path(boot_id_path)
        self.returncode: int | None = None
        self.exit_code_unknown = False
        self.gone = asyncio.Event()
        self.pidfd: int | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.paused = False
        self.run_scope: str | None = None
        self.stdin = Input(Path(run_dir) / "stdin.fifo")
        self.stdout = Reader(self, Path(run_dir) / "stdout.bin", stdout_offset)
        try:
            self.stderr = Reader(self, Path(run_dir) / "stderr.bin", stderr_offset)
        except BaseException:
            if self.stdout.fd is not None:
                os.close(self.stdout.fd)
                self.stdout.fd = None
            raise

    def start(self) -> None:
        if self.loop is not None:
            return
        self.loop = asyncio.get_running_loop()
        if self.returncode is not None:
            return
        if self.popen is None and self.proof is not None:
            from . import close_task

            pid, pid_start, boot_id = _witness_fields(self.proof)
            state, fd = close_task.open_verified_pidfd(
                pid,
                pid_start,
                boot_id,
                proc=self.proc,
                boot_id_path=self.boot_id_path,
            )
            if state == "not_known":
                raise ProcessNotKnownError(f"cannot verify pidfd for pid={pid!r}: process state not known")
            if state == "gone" or fd is None:
                self.returncode = 0
                self.exit_code_unknown = True
                self.gone.set()
                self.stdin.close()
                self.stdout.wake.set()
                self.stderr.wake.set()
                return
            self.pidfd = fd
            self.loop.add_reader(self.pidfd, self._exited)
            return
        if self.pid is None:
            self._exited()
            return
        try:
            self.pidfd = os.pidfd_open(self.pid)
        except ProcessLookupError:
            self._exited()
        else:
            self.loop.add_reader(self.pidfd, self._exited)

    def _exited(self) -> None:
        if self.pidfd is not None and self.loop is not None:
            self.loop.remove_reader(self.pidfd)
            os.close(self.pidfd)
            self.pidfd = None
        if self.pid is None:
            self.returncode = 0
            self.exit_code_unknown = True
        else:
            try:
                pid, status = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                self.returncode = 0
                self.exit_code_unknown = True
            else:
                if not pid:
                    return
                self.returncode = os.waitstatus_to_exitcode(status)
                if self.popen is not None:
                    self.popen.returncode = self.returncode
        self.stdout.wake.set()
        self.stderr.wake.set()
        self.gone.set()

    async def wait(self) -> int:
        if self.returncode is None:
            await self.gone.wait()
        return 0 if self.returncode is None else self.returncode

    async def connect(self) -> None:
        if self.returncode is None:
            try:
                await self.stdin.connect()
            except OSError as error:
                if error.errno not in (errno.ENXIO, errno.ENOENT):
                    raise
                state = _check_proof(self.proof, proc=self.proc, boot_id_path=self.boot_id_path)
                if state != "gone":
                    raise
                self.stdin.close()
        else:
            self.stdin.close()

    def terminate(self) -> None:
        if self.returncode is not None or self.proof is None:
            return
        from . import close_task

        pid, pid_start, boot_id = _witness_fields(self.proof)
        state, fd = close_task.open_verified_pidfd(
            pid,
            pid_start,
            boot_id,
            proc=self.proc,
            boot_id_path=self.boot_id_path,
        )
        if state == "alive" and fd is not None:
            try:
                signal.pidfd_send_signal(fd, signal.SIGTERM)
            except ProcessLookupError:
                pass
            finally:
                os.close(fd)

    def pause(self) -> None:
        self.paused = True

    def close_readers(self) -> None:
        for reader in (self.stdout, self.stderr):
            if reader.fd is not None:
                os.close(reader.fd)
                reader.fd = None

    def resume(self, stdout_offset: int, stderr_offset: int) -> None:
        if self.stdout.size() < stdout_offset or self.stderr.size() < stderr_offset:
            raise ShortFile("channel shorter than committed read_offset")
        self.stdout.reset(stdout_offset)
        self.stderr.reset(stderr_offset)
        self.paused = False


# @beacon[
#   id=opc-channels@spawn,
#   slice_labels=opc-basic,opc-claude-restart,
#   kind=ast,
#   comment=FIFO-only channel preparation and child spawn capturing whole I-9 process witness via capture_witness; raises SetupError on channel setup failure with zero pipe-lane fallback, marks positive pre-exec before_process_ran=True strictly on SetupError or subprocess.Popen failure when spawner is None (distinct from post-spawn capture_witness errors), and supports an optional scoped spawner callable.,
# ]
def spawn(
    argv: list[str],
    *,
    run_dir: str | os.PathLike[str],
    cwd: str | os.PathLike[str],
    env: dict[str, str],
    lock_fd: int | None = None,
    spawner: Callable[..., Any] | None = None,
    proc: Path = PROC,
    boot_id_path: Path = BOOT_ID_PATH,
) -> Process:
    """Prepare private FIFO/append channels, spawn child with close_fds=True, and capture whole I-9 witness."""
    run_path = Path(run_dir)
    fds: list[int] = []
    try:
        try:
            os.mkfifo(run_path / "stdin.fifo", 0o600)
            fds.append(os.open(run_path / "stdin.fifo", os.O_RDWR))
            size = FIFO_BYTES
            while size > fcntl.fcntl(fds[0], fcntl.F_GETPIPE_SZ):
                try:
                    fcntl.fcntl(fds[0], fcntl.F_SETPIPE_SZ, size)
                    break
                except OSError as error:
                    if error.errno not in (errno.EPERM, errno.EINVAL, errno.ENOMEM):
                        raise
                    size //= 2
            for name in ("stdout.bin", "stderr.bin"):
                fds.append(os.open(run_path / name, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600))
            sync_directory(run_path)
            process = Process(0, run_path, None, proc=proc, boot_id_path=boot_id_path)
        except OSError as error:
            setup_err = SetupError(*error.args)
            setattr(setup_err, "before_process_ran", True)
            raise setup_err from error

        pass_fds = (lock_fd,) if lock_fd is not None else ()
        run_scope: str | None = None
        try:
            if spawner is not None:
                spawned = spawner(
                    argv,
                    cwd=cwd,
                    env=env,
                    stdin=fds[0],
                    stdout=fds[1],
                    stderr=fds[2],
                    pass_fds=pass_fds,
                )
                if isinstance(spawned, tuple) and len(spawned) == 2:
                    child, run_scope = spawned
                else:
                    child = spawned
            else:
                try:
                    child = subprocess.Popen(
                        argv,
                        cwd=cwd,
                        env=env,
                        stdin=fds[0],
                        stdout=fds[1],
                        stderr=fds[2],
                        start_new_session=True,
                        close_fds=True,
                        pass_fds=pass_fds,
                    )
                except BaseException as error:
                    setattr(error, "before_process_ran", True)
                    raise
        except BaseException:
            process.close_readers()
            raise

        process.pid = child.pid
        process.popen = child
        process.run_scope = run_scope
        process.proof = capture_witness(child.pid, proc=proc, boot_id_path=boot_id_path)
        return process
    finally:
        for fd in fds:
            os.close(fd)


# @beacon[
#   id=opc-channels@_held_channels,
#   slice_labels=opc-claude-restart,
#   kind=ast,
#   comment=The one adoption channel check for every engine: the live process must hold its own run folder's stdin.fifo (a readable FIFO) and stdout.bin/stderr.bin (append-writable files) on at least one descriptor each, matched by device and inode with flags from /proc fdinfo. Which descriptor is free: Claude keeps them on 0/1/2 (and duplicates), Neon's agy moves stdout/stderr to higher descriptors and points 1/2 at its own log.,
# ]
def _held_channels(pid: int, run_dir: Path, *, proc: Path = PROC) -> dict[str, list[int]]:
    """Every descriptor of ``pid`` that holds each of the run folder's three channels, refusing a channel it lacks."""
    wanted = {}
    for name in ("stdin.fifo", "stdout.bin", "stderr.bin"):
        st = (run_dir / name).stat()
        if not (stat.S_ISFIFO(st.st_mode) if name == "stdin.fifo" else stat.S_ISREG(st.st_mode)):
            raise ValueError("native channel type differs: " + name)
        wanted[name] = (st.st_dev, st.st_ino)
    held: dict[str, list[int]] = {name: [] for name in wanted}
    proc_dir = Path(proc) / str(pid)
    for path in (proc_dir / "fd").iterdir():
        try:
            value = path.stat()
            names = [name for name, key in wanted.items() if (value.st_dev, value.st_ino) == key]
            if not names:
                continue
            info = (proc_dir / "fdinfo" / path.name).read_text(encoding="utf-8", errors="replace")
            flags = int(next(line.split()[1] for line in info.splitlines() if line.startswith("flags:")), 8)
        except (FileNotFoundError, StopIteration):
            continue
        for name in names:
            access = flags & os.O_ACCMODE
            ok = (access in (os.O_RDONLY, os.O_RDWR)) if name == "stdin.fifo" else (
                access in (os.O_WRONLY, os.O_RDWR) and bool(flags & os.O_APPEND))
            if ok:
                held[name].append(int(path.name))
    for name, fds in held.items():
        if not fds:
            raise ValueError("native process does not hold its channel: " + name)
    return held


# @beacon[
#   id=opc-channels@attach,
#   slice_labels=opc-basic,opc-claude-restart,opc-claude-host-sessions,
#   kind=ast,
#   comment=Attach a generation's FIFO/append channels at committed read_offset using I-9 read_process; raises ProcessNotKnownError when OS liveness returns not known and never collapses not known into gone.,
# ]
def attach(
    pid: int | None,
    *,
    run_dir: str | os.PathLike[str],
    proof: dict[str, Any] | None,
    stdout_offset: int = 0,
    stderr_offset: int = 0,
    proc: Path = PROC,
    boot_id_path: Path = BOOT_ID_PATH,
) -> Process:
    """Verify live process identity via I-9 read_process and attach FIFO/append channels at committed offsets."""
    run_path = Path(run_dir)
    proc_root = Path(proc)
    boot_path = Path(boot_id_path)

    if pid is None:
        state = "gone"
    else:
        _, pid_start, boot_id = _witness_fields(proof)
        state = read_process(pid, pid_start, boot_id, proc=proc_root, boot_id_path=boot_path)
        if state == "not known":
            raise ProcessNotKnownError(f"process {pid} liveness is not known; never collapsed into gone")

    if state == "alive":
        assert pid is not None
        _held_channels(pid, run_path, proc=proc_root)
        _, pid_start, boot_id = _witness_fields(proof)
        confirm = read_process(pid, pid_start, boot_id, proc=proc_root, boot_id_path=boot_path)
        if confirm == "not known":
            raise ProcessNotKnownError(f"process {pid} liveness became not known during channel check")
        if confirm != "alive":
            raise ValueError("native process changed during channel check")

    if (run_path / "stdout.bin").stat().st_size < stdout_offset or (
        run_path / "stderr.bin"
    ).stat().st_size < stderr_offset:
        raise ShortFile("channel shorter than committed read_offset")

    process = Process(
        pid if state == "alive" else None,
        run_path,
        proof,
        stdout_offset=stdout_offset,
        stderr_offset=stderr_offset,
        proc=proc_root,
        boot_id_path=boot_path,
    )
    if state == "gone":
        process.returncode = 0
        process.exit_code_unknown = True
        process.gone.set()
        process.stdin.close()
    return process


def stdout_drained(process: Process) -> bool:
    """True when all written stdout bytes reached the parser and the process is not paused."""
    return process.stdout.at_size() and not process.paused


def pending_write_bytes(process: Process | None) -> int:
    """Bytes still buffered in Python's userspace transport for stdin (0 when gone or empty)."""
    if process is None or process.returncode is not None:
        return 0
    writer = process.stdin.writer
    transport = getattr(writer, "transport", None)
    return int(transport.get_write_buffer_size()) if transport is not None else 0


# @beacon[
#   id=opc-channels@tail_tick,
#   slice_labels=opc-basic,opc-claude-restart,opc-host-core,
#   kind=ast,
#   comment=Sole 50 ms channel growth tick for Claude and Antigravity: stat each resident FIFO/file reader once and wake only for new bytes, errors or proved exit.,
# ]
async def tail_tick(host: Any) -> None:
    while True:
        native = getattr(getattr(host, "antigravity", None), "sessions", {})
        for session in (*host.sessions.values(), *native.values()):
            proc = getattr(session, "process", None)
            if isinstance(proc, Process):
                proc.stdout.tick()
                proc.stderr.tick()
        await asyncio.sleep(TAIL_SECONDS)
