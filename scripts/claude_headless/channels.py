"""Kernel-held native stdio, protocol 1. No subprocess transport, output writer or poll per session.

spawn/attach are synchronous, including when reconstruction has no running loop. NativeSession.start
activates pidfd observation; its writer awaits connect() before using stdin. The host owns the single
tail_tick task. Local descriptor closure never ends a native session.
"""
import asyncio
import errno
import fcntl
import os
from pathlib import Path
import signal
import stat
import subprocess
import time

from .store import sync_directory

TAIL_SECONDS = .05
FIFO_BYTES = 1024 * 1024


class SetupError(OSError):
    """Channel preparation failed BEFORE Popen: the caller may take the pipe lane."""


class ShortFile(OSError):
    """A channel is shorter than its committed checkpoint. Never parse a replacement prefix."""


class SpaceExhausted(OSError):
    """The root tick observed zero available bytes; distinguish its automatic release after a host gap."""


class WriteProtocol(asyncio.streams.FlowControlMixin):
    """StreamWriter's normal flow control plus the close waiter FlowControlMixin lacks."""
    def __init__(self):
        super().__init__()
        self.closed = asyncio.get_running_loop().create_future()

    def connection_lost(self, exc):
        super().connection_lost(exc)
        if not self.closed.done():
            if exc is None:
                self.closed.set_result(None)
            else:
                self.closed.set_exception(exc)

    def _get_close_waiter(self, stream):
        return self.closed


class Input:
    """Deferred connection; a recorded native channel is rechecked before installing its writer."""
    def __init__(self, path):
        self.path, self.writer, self.closed = path, None, False

    async def connect(self):
        if self.writer is not None or self.closed:
            return
        loop = asyncio.get_running_loop()
        fd = os.open(self.path, os.O_WRONLY | os.O_NONBLOCK)
        if getattr(self, 'identity', None) is not None and not _same_file(os.fstat(fd), self.identity):
            os.close(fd)
            raise ValueError('native input channel changed before writer connection')
        pipe = os.fdopen(fd, 'wb', buffering=0)
        try:
            transport, protocol = await loop.connect_write_pipe(WriteProtocol, pipe)
        except BaseException:
            pipe.close()
            raise
        self.writer = asyncio.StreamWriter(transport, protocol, None, loop)
        if self.closed:
            self.writer.close()

    def write(self, data):
        if self.closed or self.writer is None:
            raise BrokenPipeError('native input is closed')
        self.writer.write(data)

    async def drain(self):
        if self.writer is None:
            if self.closed:
                raise BrokenPipeError('native input is closed')
            return
        await self.writer.drain()

    def close(self):
        self.closed = True
        if self.writer is not None:
            self.writer.close()

    async def wait_closed(self):
        if self.writer is not None:
            await self.writer.wait_closed()


class Reader:
    """pread cursor woken by the host's shared tick, never file EOF while the CLI lives."""
    def __init__(self, process, path, offset):
        self.process, self.path = process, Path(path)
        self.fd = os.open(path, os.O_RDONLY)
        self.offset = self.checkpoint = offset
        self.last_offset = offset
        self.revision = 0
        # Bytes already written when this reader starts (adoption) or rewinds are read late: their read
        # time is not their own, so call timings skip them. Only that diagnostic reads this.
        try:
            self.backlog_end = self.size()
        except OSError:
            self.backlog_end = float('inf')
        self.wake = asyncio.Event()
        self.error = None
        self.yield_read = False
        # Line R2 (contract [ap:GVRRGJ] R2.4, relaxed by clarification 105): under group sync a channel file is read as
        # inline reads it, but retained() makes no sync: the Syncer syncs a session's channel files at the barrier
        # before anything decided from them is acknowledged. syncer.attach installs Reader.sync_gate, and the gate this
        # reader's at_end(reader, size): the read has caught up with the file, so the Syncer wakes it at its next
        # growth (the tail). None (inline, or a file no group-mode host watches, such as the stdio probe's): retained()
        # syncs and tail_tick wakes, as today.
        self.at_end = None
        gate = getattr(Reader, 'sync_gate', None)
        if gate is not None:
            gate(self)

    def size(self):
        return os.fstat(self.fd).st_size if self.fd is not None else self.path.stat().st_size

    def tick(self):
        if self.fd is None or self.process.paused:
            return
        try:
            size = self.size()
            if size < self.checkpoint:
                raise ShortFile('channel shorter than committed stream end')
            if size > self.offset or self.process.returncode is not None:
                self.wake.set()
        except OSError as error:
            self.error = error
            self.wake.set()

    async def read(self, n):
        if self.yield_read:
            self.yield_read = False
            await asyncio.sleep(0)  # fairness between committed reads, never an idle poll
        while True:
            self.wake.clear()
            if not self.process.paused:
                if self.error:
                    error, self.error = self.error, None
                    raise error
                if self.fd is None:
                    return b''
                size = self.size()
                if size < self.checkpoint:
                    raise ShortFile('channel shorter than committed stream end')
                data = os.pread(self.fd, n, self.offset)
                if data:
                    self.last_offset = self.offset
                    self.offset += len(data)
                    self.yield_read = True
                    return data
                if self.process.returncode is not None:
                    return b''  # after a proved exit the file's length is final
                if self.at_end is not None:
                    self.at_end(self, size)  # group sync: caught up; the Syncer wakes this reader at the next growth
            await self.wake.wait()
            if self.at_end is not None:
                # Group sync (line R2, clarification 132(2)(a)): when this read resumed. A control frame's wake puts
                # this task first in the loop's queue; its next catch-up tells the Syncer how long the crossing took.
                self.resumed_at = asyncio.get_running_loop().time()

    def retained(self):
        # Native writes own growth; sync those bytes, never append them a second time. Under group sync the Syncer
        # syncs them at the barrier before anything decided from them is acknowledged: nothing to sync here.
        if self.at_end is None:
            os.fsync(self.fd)
        return self.last_offset

    def reset(self, offset):
        size = self.size()
        if size < offset:
            raise ShortFile('channel shorter than committed stream end')
        self.backlog_end = size
        self.offset = self.checkpoint = offset
        self.revision += 1
        self.error = None
        self.wake.set()

    def at_size(self):
        return self.offset == self.size()


# @beacon[
#   id=opc@channels.Process,
#   slice_labels=opc-basic,opc-claude-restart,opc-claude-host-sessions,
#   kind=ast,
#   comment=NativeSession-compatible FIFO/file seam: pidfd wakes exit once without idle polls and waitpid reaps only our child; attach preserves unknown codes, readers end after proved exit, and end_input journals one end_session through the owning session.,
# ]
class Process:
    def __init__(self, pid, run_dir, proof, *, popen=None, stdout_offset=0, stderr_offset=0):
        self.pid, self.proof, self.popen = pid, proof, popen
        self.returncode = None
        self.exit_code_unknown = False
        self.gone = asyncio.Event()
        self.pidfd, self.loop = None, None
        self.paused = False
        self.stdin = Input(Path(run_dir) / 'stdin.fifo')
        self.stdout = Reader(self, Path(run_dir) / 'stdout.bin', stdout_offset)
        try:
            self.stderr = Reader(self, Path(run_dir) / 'stderr.bin', stderr_offset)
        except BaseException:
            os.close(self.stdout.fd)
            raise
        self.on_end_input = None
        self.end_request = None

    def start(self):
        if self.loop is not None:
            return
        self.loop = asyncio.get_running_loop()
        if self.returncode is not None:
            return
        try:
            self.pidfd = os.pidfd_open(self.pid)
        except ProcessLookupError:
            self._exited()
        else:
            from .host import witness
            if self.popen is None and self.proof is not None and witness(self.pid) != self.proof:
                os.close(self.pidfd)
                self.pidfd = None
                self.returncode, self.exit_code_unknown = 0, True
                self.gone.set()
                self.stdin.close()
                self.stdout.wake.set()
                self.stderr.wake.set()
            else:
                self.loop.add_reader(self.pidfd, self._exited)

    def _exited(self):
        if self.pidfd is not None:
            self.loop.remove_reader(self.pidfd)
            os.close(self.pidfd)
            self.pidfd = None
        try:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
        except ChildProcessError:
            self.returncode, self.exit_code_unknown = 0, True
        else:
            if not pid:
                return  # only used after pidfd readiness or ESRCH
            self.returncode = os.waitstatus_to_exitcode(status)
            if self.popen is not None:
                self.popen.returncode = self.returncode  # no Popen poll/wait reaper beside pidfd
        self.stdout.wake.set()
        self.stderr.wake.set()
        self.gone.set()

    async def wait(self):
        if self.returncode is None:
            await self.gone.wait()  # pidfd notification, no per-session exit poll
        return self.returncode

    async def connect(self):
        if self.returncode is None:
            try:
                await self.stdin.connect()
            except OSError as error:
                if error.errno not in (errno.ENXIO, errno.ENOENT):
                    raise
                from .host import witness
                if witness(self.pid) == self.proof:
                    raise
                self.stdin.close()
        else:
            self.stdin.close()

    def terminate(self):
        from .host import witness
        if self.returncode is None and self.proof is not None and witness(self.pid) == self.proof:
            os.kill(self.pid, signal.SIGTERM)

    def end_input(self):
        if self.end_request is None:
            self.end_request = self.on_end_input()
        return self.end_request

    def pause(self):
        self.paused = True

    def close_readers(self):
        for reader in (self.stdout, self.stderr):
            if reader.fd is not None:
                os.close(reader.fd)
                reader.fd = None

    def resume(self, stdout_offset, stderr_offset):
        # Validate both before releasing either reader.
        if self.stdout.size() < stdout_offset or self.stderr.size() < stderr_offset:
            raise ShortFile('channel shorter than committed stream end')
        self.stdout.reset(stdout_offset)
        self.stderr.reset(stderr_offset)
        self.paused = False


def stream_end(store, sid, generation, stream):
    """Existing checkpoint; a missing cache row falls back to its indexed events, without a write."""
    row = store.db.execute('SELECT end FROM stream_ends WHERE sid=? AND generation=? AND stream=?',
                          (sid, generation, stream)).fetchone()
    if row is not None:
        return row[0]
    return store.db.execute('SELECT COALESCE(MAX(offset+length),0) FROM events '
        'WHERE sid=? AND generation=? AND stream=?', (sid, generation, stream)).fetchone()[0]


# @beacon[
#   id=opc@channels.spawn,
#   slice_labels=opc-basic,opc-claude-restart,
#   kind=ast,
#   comment=Prepare private FIFO and append files and capture their exact descriptor identities before plain Popen with O_RDWR stdin and inherited UUID lock; only pre-spawn setup errors permit pipe fallback. Group sync retains the launch part timings.,
# ]
def spawn(argv, *, run_dir, cwd, env, lock_fd, timing=None):
    """Capture channel device, inode, mode and status flags from the actual spawn descriptors.

    ``timing`` (line R2, clarification 134(2)(iii); ``Host.launch`` passes one under group sync only): a dict that
    gets each part's wall time in milliseconds, ``setup`` (the FIFO and the two append files), ``sync_dir`` (their
    directory's sync), ``readers``, ``popen`` and ``witness``, so the launch's spawn step can be split by part."""
    run_dir = Path(run_dir)
    fds = []
    mark = [time.monotonic()] if timing is not None else None

    def lap(part):
        if mark is not None:
            now = time.monotonic()
            timing[part] = (now - mark[0]) * 1000
            mark[0] = now
    try:
        try:
            os.mkfifo(run_dir / 'stdin.fifo', 0o600)
            fds.append(os.open(run_dir / 'stdin.fifo', os.O_RDWR))
            size = FIFO_BYTES
            while size > fcntl.fcntl(fds[0], fcntl.F_GETPIPE_SZ):
                try:
                    fcntl.fcntl(fds[0], fcntl.F_SETPIPE_SZ, size)
                    break
                except OSError as error:
                    if error.errno not in (errno.EPERM, errno.EINVAL, errno.ENOMEM):
                        raise
                    size //= 2  # best capacity the kernel permits; no minimum or frame cap
            for name in ('stdout.bin', 'stderr.bin'):
                fds.append(os.open(run_dir / name, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600))
            lap('setup')
            sync_directory(run_dir)
            lap('sync_dir')
            # Open readers before Popen too: a failure here is still eligible for pipe fallback.
            process = Process(0, run_dir, None)
            process.channel_identity = {
                name: _identity(os.fstat(fd), fcntl.fcntl(fd, fcntl.F_GETFL))
                for name, fd in zip(('stdin', 'stdout', 'stderr'), fds)}
            lap('readers')
        except OSError as error:
            raise SetupError(*error.args) from error
        try:
            child = subprocess.Popen(argv, cwd=cwd, env=env, stdin=fds[0], stdout=fds[1], stderr=fds[2],
                                     start_new_session=True, pass_fds=(lock_fd,))
        except BaseException:
            os.close(process.stdout.fd)
            os.close(process.stderr.fd)
            raise
        lap('popen')
        process.pid, process.popen = child.pid, child
        from .host import witness
        process.proof = witness(child.pid)
        lap('witness')
        return process
    finally:
        for fd in fds:
            os.close(fd)


async def spawn_pipes(argv, *, run_dir, cwd, env, lock_fd):
    """The existing host's ordinary-pipe fallback, with the same cwd and owner lock.

    Antigravity's bounded fresh-worker route uses this after its recorded FIFO
    check: session/close acknowledged but did not end its O_RDWR FIFO frontend.
    This lane deliberately promises no warm native adoption.
    """
    return await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=True, pass_fds=(lock_fd,))


def _identity(value, flags):
    # FD_CLOEXEC may change on dup without changing the underlying channel or its
    # open status flags. /proc/fdinfo includes it; F_GETFL does not.
    return {'device': value.st_dev, 'inode': value.st_ino, 'mode': value.st_mode,
            'flags': flags & ~os.O_CLOEXEC}


def _same_file(value, identity):
    return (value.st_dev, value.st_ino, value.st_mode) == (
        identity['device'], identity['inode'], identity['mode'])


# @beacon[
#   id=opc@channels._retained_fds,
#   slice_labels=opc-claude-restart,
#   kind=ast,
#   comment=Match each recorded ACP channel to exactly one current descriptor in its witnessed frontend by device inode mode and open status flags; redirected log descriptors are not ACP channels. Reads only proc metadata and refuses missing or ambiguous matches.,
# ]
def _retained_fds(pid, run_dir, identity):
    """Find unique live descriptors for the recorded channels, never paths or fd numbers alone."""
    names = ('stdin', 'stdout', 'stderr')
    if not isinstance(identity, dict) or set(identity) != set(names):
        raise ValueError('recorded native channel identities are unavailable')
    for name, filename in zip(names, ('stdin.fifo', 'stdout.bin', 'stderr.bin')):
        expected = identity[name]
        if (not isinstance(expected, dict) or set(expected) != {'device', 'inode', 'mode', 'flags'} or
                any(type(value) is not int or value < 0 for value in expected.values())):
            raise ValueError('invalid recorded native channel identity: ' + name)
        if not _same_file((run_dir / filename).stat(), expected):
            raise ValueError('recorded native channel identity differs: ' + name)
        if name == 'stdin':
            valid = stat.S_ISFIFO(expected['mode']) and expected['flags'] & os.O_ACCMODE == os.O_RDWR
        else:
            valid = (stat.S_ISREG(expected['mode']) and
                     expected['flags'] & os.O_ACCMODE in (os.O_WRONLY, os.O_RDWR) and
                     expected['flags'] & os.O_APPEND)
        if not valid:
            raise ValueError('recorded native channel type or flags differ: ' + name)
    matches = {name: [] for name in names}
    for path in (Path('/proc') / str(pid) / 'fd').iterdir():
        try:
            value = path.stat()
            # Skip unrelated sockets/files without reading their metadata.
            candidates = [name for name in names if _same_file(value, identity[name])]
            if not candidates:
                continue
            info = (Path('/proc') / str(pid) / 'fdinfo' / path.name).read_text()
            flags = int(next(line.split()[1] for line in info.splitlines() if line.startswith('flags:')), 8)
            current = _identity(path.stat(), flags)
            for name in candidates:
                if current == identity[name]:
                    matches[name].append(int(path.name))
        except FileNotFoundError:
            continue  # An unrelated transient native descriptor can close during this walk.
    for name, fds in matches.items():
        if len(fds) != 1:
            raise ValueError('native channel descriptor match is missing or ambiguous: ' + name)
    return {name: fds[0] for name, fds in matches.items()}


# @beacon[
#   id=opc@channels.attach,
#   slice_labels=opc-basic,opc-claude-restart,opc-claude-host-sessions,
#   kind=ast,
#   comment=Attach the exact live process and channels at committed offsets. Claude protocol 1 retains fd 0/1/2 checks; an ACP recorded identity requires one current descriptor per exact device/inode/mode/status-flags tuple even after stdio log redirection. No missing or ambiguous match installs a writer.,
# ]
def attach(pid, *, run_dir, proof, stdout_offset=0, stderr_offset=0, identity=None):
    """Verify current kernel facts, not stored equality; recorded ACP aliases may relocate stdio."""
    from .host import witness
    run_dir = Path(run_dir)
    alive = witness(pid)
    if alive is not None:
        if alive != proof:
            raise ValueError('native process witness differs')
        if identity is not None:
            _retained_fds(pid, run_dir, identity)
        else:
            # Existing Claude protocol 1 and older ACP records keep their exact
            # original read rule. No missing identity enables alias discovery.
            for fd, name in enumerate(('stdin.fifo', 'stdout.bin', 'stderr.bin')):
                actual, expected = os.stat(f'/proc/{pid}/fd/{fd}'), (run_dir / name).stat()
                if (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino):
                    raise ValueError('native channel identity differs')
                if not (stat.S_ISFIFO(expected.st_mode) if fd == 0 else stat.S_ISREG(expected.st_mode)):
                    raise ValueError('native channel type differs')
        if witness(pid) != proof:
            raise ValueError('native process changed during channel check')
    if (run_dir / 'stdout.bin').stat().st_size < stdout_offset or (
            run_dir / 'stderr.bin').stat().st_size < stderr_offset:
        raise ShortFile('channel shorter than committed stream end')
    process = Process(pid, run_dir, proof, stdout_offset=stdout_offset, stderr_offset=stderr_offset)
    if identity is not None:
        try:
            for name in ('stdout', 'stderr'):
                if not _same_file(os.fstat(getattr(process, name).fd), identity[name]):
                    raise ValueError('native output channel changed during attachment')
            process.stdin.identity = identity['stdin']
        except BaseException:
            process.close_readers()
            raise
    if alive is None:
        process.returncode, process.exit_code_unknown = 0, True
        process.gone.set()
        process.stdin.close()
    return process


def stdout_drained(process, *, stdout_eof=False):
    """Freeze/retirement seam: all available bytes reached the parser (not necessarily process exit)."""
    if isinstance(process, Process):
        return process.stdout.at_size() and not process.paused
    import array
    import termios
    pipe = process._transport.get_pipe_transport(1)
    if pipe is None:
        return stdout_eof  # preserve the pipe lane's journaled EOF proof, not merely reader EOF
    remaining = array.array('i', [0])
    fcntl.ioctl(pipe.get_extra_info('pipe').fileno(), termios.FIONREAD, remaining, True)
    return remaining[0] == 0 and not process.stdout._buffer


def pending_write_bytes(process):
    """drain() means below the low watermark, not empty; host departure needs the latter."""
    if process.returncode is not None:
        return 0
    writer = process.stdin.writer if isinstance(process, Process) else process.stdin
    transport = getattr(writer, 'transport', None)
    return transport.get_write_buffer_size() if transport is not None else 0


# @beacon[
#   id=opc@channels.tail_tick,
#   slice_labels=opc-basic,opc-claude-restart,opc-host-core,
#   kind=ast,
#   comment=The sole 50 ms channel poll for Claude and Antigravity: stat each resident channel reader once and wake only for new bytes, errors or proved exit; idle sessions have no poll task or wake, and pipes are untouched.,
# ]
async def tail_tick(host):
    while True:
        native = getattr(getattr(host, 'antigravity', None), 'sessions', {})
        for session in (*host.sessions.values(), *native.values()):
            if isinstance(session.process, Process):
                session.process.stdout.tick()
                session.process.stderr.tick()
        await asyncio.sleep(TAIL_SECONDS)
