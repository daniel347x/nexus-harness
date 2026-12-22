"""Units 2+3 Chain 3 Chunk a targeted tests: WO-1 (antigravity scoped spawn) & WO-3 (oc_agy.close)."""
from __future__ import annotations

import inspect
import os
from pathlib import Path
import selectors
import socket
import struct
import subprocess
import sys
import threading
from typing import Any

import pytest

from _test_u3_host_fixture import open_union_engine_store
from claude_headless import antigravity
from engine import identity
from engine.msg.store import Mail
from engine.room import Room
from engine.state import park_write_modules
from engine.store import Store as EngineStore
import oc_agy


CALLER = "ses_u23_c3_a_mgr"
ENV = {"OPENCODE_SESSION_ID": CALLER}


# ---------------------------------------------------------------------------
# Minimal in-process D-Bus v1 binary wire server over AF_UNIX socketpair
# ---------------------------------------------------------------------------


def _pack_reply(serial: int, reply_serial: int, sig: str = "", body: bytes = b"") -> bytes:
    fields = bytearray()
    antigravity._dbus_enc_field(fields, 5, "u", reply_serial)
    if sig:
        antigravity._dbus_enc_field(fields, 8, "g", sig)
    hdr = bytearray(struct.pack("<BBBBII", ord("l"), 2, 0, 1, len(body), serial))
    hdr.extend(struct.pack("<I", len(fields)))
    hdr.extend(fields)
    hdr.extend(b"\x00" * antigravity._dbus_pad(len(hdr), 8))
    return bytes(hdr) + body


def _pack_error(serial: int, reply_serial: int, error_name: str) -> bytes:
    fields = bytearray()
    antigravity._dbus_enc_field(fields, 4, "s", error_name)
    antigravity._dbus_enc_field(fields, 5, "u", reply_serial)
    hdr = bytearray(struct.pack("<BBBBII", ord("l"), 3, 0, 1, 0, serial))
    hdr.extend(struct.pack("<I", len(fields)))
    hdr.extend(fields)
    hdr.extend(b"\x00" * antigravity._dbus_pad(len(hdr), 8))
    return bytes(hdr)


def _pack_job_removed(serial: int, job_id: int, job_path: str, unit: str, result: str) -> bytes:
    body = bytearray(struct.pack("<I", job_id))
    antigravity._dbus_enc_str(body, job_path)
    antigravity._dbus_enc_str(body, unit)
    antigravity._dbus_enc_str(body, result)
    fields = bytearray()
    antigravity._dbus_enc_field(fields, 1, "o", "/org/freedesktop/systemd1")
    antigravity._dbus_enc_field(fields, 2, "s", "org.freedesktop.systemd1.Manager")
    antigravity._dbus_enc_field(fields, 3, "s", "JobRemoved")
    antigravity._dbus_enc_field(fields, 7, "s", ":1.0")
    antigravity._dbus_enc_field(fields, 8, "g", "uoss")
    hdr = bytearray(struct.pack("<BBBBII", ord("l"), 4, 0, 1, len(body), serial))
    hdr.extend(struct.pack("<I", len(fields)))
    hdr.extend(fields)
    hdr.extend(b"\x00" * antigravity._dbus_pad(len(hdr), 8))
    return bytes(hdr) + bytes(body)


def _pack_name_owner_changed(serial: int, name: str, old_owner: str, new_owner: str) -> bytes:
    body = bytearray()
    antigravity._dbus_enc_str(body, name)
    antigravity._dbus_enc_str(body, old_owner)
    antigravity._dbus_enc_str(body, new_owner)
    fields = bytearray()
    antigravity._dbus_enc_field(fields, 1, "o", "/org/freedesktop/DBus")
    antigravity._dbus_enc_field(fields, 2, "s", "org.freedesktop.DBus")
    antigravity._dbus_enc_field(fields, 3, "s", "NameOwnerChanged")
    antigravity._dbus_enc_field(fields, 7, "s", "org.freedesktop.DBus")
    antigravity._dbus_enc_field(fields, 8, "g", "sss")
    hdr = bytearray(struct.pack("<BBBBII", ord("l"), 4, 0, 1, len(body), serial))
    hdr.extend(struct.pack("<I", len(fields)))
    hdr.extend(fields)
    hdr.extend(b"\x00" * antigravity._dbus_pad(len(hdr), 8))
    return bytes(hdr) + bytes(body)


def _pack_variant_str(value: str) -> bytes:
    body = bytearray()
    antigravity._dbus_enc_sig(body, "s")
    antigravity._dbus_enc_str(body, value)
    return bytes(body)


class _FakeDbusServer:
    """Thread-backed fake system D-Bus peer speaking real D-Bus v1 framing over an AF_UNIX socket."""

    def __init__(
        self,
        server_sock: socket.socket,
        *,
        events: list[str],
        on_properties_get: Any = None,
    ) -> None:
        self.sock = server_sock
        self.events = events
        self.on_properties_get = on_properties_get
        self.serial = 0
        self.matches: list[str] = []
        self.subscribed = threading.Event()
        self.unsubscribed = threading.Event()
        self._send_lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def join(self) -> None:
        self._thread.join(timeout=5)
        assert not self._thread.is_alive(), "fake D-Bus server thread did not exit"

    def send_raw(self, payload: bytes) -> None:
        with self._send_lock:
            self.sock.sendall(payload)

    def emit_job_removed(self, job_id: int, job_path: str, unit: str, result: str) -> None:
        with self._send_lock:
            self.serial += 1
            self.sock.sendall(_pack_job_removed(self.serial, job_id, job_path, unit, result))

    def emit_systemd_disconnect(self) -> None:
        with self._send_lock:
            self.serial += 1
            self.sock.sendall(_pack_name_owner_changed(self.serial, "org.freedesktop.systemd1", ":1.0", ""))

    def close_peer(self) -> None:
        with self._send_lock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.sock.close()

    def _next_serial(self) -> int:
        self.serial += 1
        return self.serial

    def _run(self) -> None:
        try:
            nul = self.sock.recv(1)
            assert nul == b"\x00"
            line = bytearray()
            while not line.endswith(b"\r\n"):
                ch = self.sock.recv(1)
                if not ch:
                    return
                line.extend(ch)
            assert line.startswith(b"AUTH EXTERNAL ")
            self.send_raw(b"OK 0123456789abcdef0123456789abcdef\r\n")
            begin = bytearray()
            while not begin.endswith(b"\r\n"):
                ch = self.sock.recv(1)
                if not ch:
                    return
                begin.extend(ch)
            assert bytes(begin) == b"BEGIN\r\n"

            while True:
                try:
                    endian, msg_type, req_serial, fields, body = antigravity._dbus_read_msg(self.sock)
                except (EOFError, OSError):
                    return
                assert msg_type == 1
                iface = fields.get(2)
                member = fields.get(3)
                path = fields.get(1)
                if iface == "org.freedesktop.DBus" and member == "Hello":
                    self.events.append("dbus:Hello")
                    rb = bytearray()
                    antigravity._dbus_enc_str(rb, ":1.999")
                    self.send_raw(_pack_reply(self._next_serial(), req_serial, "s", bytes(rb)))
                elif iface == "org.freedesktop.DBus" and member == "AddMatch":
                    rule, _ = antigravity._dbus_read_str(body, 0, endian)
                    self.matches.append(rule)
                    self.events.append(f"dbus:AddMatch:{'JobRemoved' if 'JobRemoved' in rule else 'Owner'}")
                    self.send_raw(_pack_reply(self._next_serial(), req_serial))
                elif iface == "org.freedesktop.systemd1.Manager" and member == "Subscribe":
                    self.events.append("dbus:Subscribe")
                    self.send_raw(_pack_reply(self._next_serial(), req_serial))
                    self.subscribed.set()
                elif iface == "org.freedesktop.systemd1.Manager" and member == "Unsubscribe":
                    self.events.append("dbus:Unsubscribe")
                    self.send_raw(_pack_reply(self._next_serial(), req_serial))
                    self.unsubscribed.set()
                elif iface == "org.freedesktop.DBus.Properties" and member == "Get":
                    self.events.append(f"dbus:Properties.Get:{path}")
                    if self.on_properties_get is not None:
                        self.on_properties_get(self, req_serial, path)
                    else:
                        self.send_raw(_pack_error(self._next_serial(), req_serial, "org.freedesktop.DBus.Error.UnknownObject"))
                else:
                    self.send_raw(_pack_error(self._next_serial(), req_serial, "org.freedesktop.DBus.Error.UnknownMethod"))
        finally:
            try:
                self.sock.close()
            except OSError:
                pass


def _write_fake_cgroup(fake_proc: Path, pid: int, cgroup_path: str) -> None:
    pdir = fake_proc / str(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "cgroup").write_text(f"0::{cgroup_path}\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# WO-1 tests: antigravity.py pre-subscribed D-Bus JobRemoved + cgroup attestation
# ---------------------------------------------------------------------------


def test_wo1_no_busctl_monitor_remains_in_antigravity():
    src = inspect.getsource(antigravity.wait_job_removed) + "\n" + inspect.getsource(antigravity.spawn_in_transient_scope)
    assert "busctl" not in inspect.getsource(antigravity.wait_job_removed)
    assert "monitor_popen" not in src
    assert "--system" not in inspect.getsource(antigravity.wait_job_removed)
    argv = antigravity.build_start_transient_unit_argv("oc-neon-check-g1.scope", 12345)
    assert not any(a == "--timeout" or a.startswith("--timeout=") for a in argv)


def test_wo1_pre_call_subscription_ordering_and_fast_prebuffered_completion(tmp_path):
    scope_unit = antigravity.neon_scope_unit_name("wo1-fast", 1)
    job_path = "/org/freedesktop/systemd1/job/4242"
    events: list[str] = []
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()
    c_sock, s_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    server = _FakeDbusServer(s_sock, events=events)
    server.start()

    def fake_busctl(argv, **kwargs):
        # Subscribe MUST already have completed before StartTransientUnit runs!
        assert server.subscribed.is_set()
        events.append("busctl:StartTransientUnit")
        pid = int(argv[argv.index("PIDs") + 3])
        _write_fake_cgroup(fake_proc, pid, f"/engine.slice/engine-room.slice/{scope_unit}")
        # Fast local scope: JobRemoved arrives on the pre-armed subscriber BEFORE busctl returns.
        server.emit_job_removed(4242, job_path, scope_unit, "done")
        return subprocess.CompletedProcess(argv, 0, stdout=f'o "{job_path}"\n', stderr="")

    r_in, w_in = os.pipe()
    out_path = tmp_path / "out.txt"
    err_path = tmp_path / "err.txt"
    out_fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    err_fd = os.open(err_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        child, attested = antigravity.spawn_in_transient_scope(
            [sys.executable, "-c", "print('fast-ok', flush=True)"],
            scope_unit=scope_unit,
            cwd=tmp_path,
            env=dict(os.environ),
            stdin=r_in,
            stdout=out_fd,
            stderr=err_fd,
            proc=fake_proc,
            busctl_runner=fake_busctl,
            job_subscriber_factory=lambda: antigravity.SystemdJobSubscriber(sock=c_sock),
        )
        assert child.wait(timeout=5) == 0
        assert attested == f"/engine.slice/engine-room.slice/{scope_unit}"
        assert out_path.read_text(encoding="utf-8").strip() == "fast-ok"
    finally:
        for fd in (r_in, w_in, out_fd, err_fd):
            os.close(fd)
        server.join()

    assert events == [
        "dbus:Hello",
        "dbus:AddMatch:JobRemoved",
        "dbus:AddMatch:Owner",
        "dbus:Subscribe",
        "busctl:StartTransientUnit",
        "dbus:Unsubscribe",
    ]
    assert server.unsubscribed.is_set()


def test_wo1_async_job_removed_via_fifo_barrier_and_late_signal(tmp_path):
    scope_unit = antigravity.neon_scope_unit_name("wo1-async", 1)
    job_path = "/org/freedesktop/systemd1/job/5151"
    events: list[str] = []
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()
    live_checked = threading.Event()
    c_sock, s_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)

    def _handle_get(srv: _FakeDbusServer, req_serial: int, path: str) -> None:
        assert path == job_path
        # Tell subscriber the job is still running, then emit JobRemoved asynchronously.
        srv.send_raw(_pack_reply(srv._next_serial(), req_serial, "v", _pack_variant_str("running")))
        live_checked.set()

    server = _FakeDbusServer(s_sock, events=events, on_properties_get=_handle_get)
    server.start()

    def _emit_late() -> None:
        assert live_checked.wait(timeout=5)
        server.emit_job_removed(5151, job_path, scope_unit, "done")

    emitter = threading.Thread(target=_emit_late, daemon=True)
    emitter.start()

    def fake_busctl(argv, **kwargs):
        events.append("busctl:StartTransientUnit")
        pid = int(argv[argv.index("PIDs") + 3])
        _write_fake_cgroup(fake_proc, pid, f"/engine.slice/engine-room.slice/{scope_unit}")
        return subprocess.CompletedProcess(argv, 0, stdout=f'o "{job_path}"\n', stderr="")

    r_in, w_in = os.pipe()
    out_path = tmp_path / "out.txt"
    err_path = tmp_path / "err.txt"
    out_fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    err_fd = os.open(err_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        child, attested = antigravity.spawn_in_transient_scope(
            [sys.executable, "-c", "print('async-ok', flush=True)"],
            scope_unit=scope_unit,
            cwd=tmp_path,
            env=dict(os.environ),
            stdin=r_in,
            stdout=out_fd,
            stderr=err_fd,
            proc=fake_proc,
            busctl_runner=fake_busctl,
            job_subscriber_factory=lambda: antigravity.SystemdJobSubscriber(sock=c_sock),
        )
        assert child.wait(timeout=5) == 0
        assert attested == f"/engine.slice/engine-room.slice/{scope_unit}"
        assert out_path.read_text(encoding="utf-8").strip() == "async-ok"
    finally:
        emitter.join(timeout=5)
        for fd in (r_in, w_in, out_fd, err_fd):
            os.close(fd)
        server.join()

    assert f"dbus:Properties.Get:{job_path}" in events
    assert events.index("dbus:Subscribe") < events.index("busctl:StartTransientUnit") < events.index(f"dbus:Properties.Get:{job_path}")


def test_wo1_fifo_barrier_captures_job_removed_ahead_of_unknown_object(tmp_path):
    scope_unit = antigravity.neon_scope_unit_name("wo1-fifo", 1)
    job_path = "/org/freedesktop/systemd1/job/6161"
    events: list[str] = []
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()
    c_sock, s_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)

    def _handle_get(srv: _FakeDbusServer, req_serial: int, path: str) -> None:
        # JobRemoved arrives in FIFO order strictly ahead of UnknownObject on the same D-Bus stream.
        srv.emit_job_removed(6161, path, scope_unit, "done")
        srv.send_raw(_pack_error(srv._next_serial(), req_serial, "org.freedesktop.DBus.Error.UnknownObject"))

    server = _FakeDbusServer(s_sock, events=events, on_properties_get=_handle_get)
    server.start()

    def fake_busctl(argv, **kwargs):
        pid = int(argv[argv.index("PIDs") + 3])
        _write_fake_cgroup(fake_proc, pid, f"/engine-room.slice/{scope_unit}")
        return subprocess.CompletedProcess(argv, 0, stdout=f'o "{job_path}"\n', stderr="")

    r_in, w_in = os.pipe()
    out_fd = os.open(tmp_path / "out.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    err_fd = os.open(tmp_path / "err.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        child, attested = antigravity.spawn_in_transient_scope(
            [sys.executable, "-c", "pass"],
            scope_unit=scope_unit,
            cwd=tmp_path,
            env=dict(os.environ),
            stdin=r_in,
            stdout=out_fd,
            stderr=err_fd,
            proc=fake_proc,
            busctl_runner=fake_busctl,
            job_subscriber_factory=lambda: antigravity.SystemdJobSubscriber(sock=c_sock),
        )
        assert child.wait(timeout=5) == 0
        assert attested == f"/engine-room.slice/{scope_unit}"
    finally:
        for fd in (r_in, w_in, out_fd, err_fd):
            os.close(fd)
        server.join()


def test_wo1_unseen_unknown_object_fails_closed_without_hang_and_reaps_child(tmp_path):
    scope_unit = antigravity.neon_scope_unit_name("wo1-unseen", 1)
    job_path = "/org/freedesktop/systemd1/job/7171"
    events: list[str] = []
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()
    c_sock, s_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    server = _FakeDbusServer(s_sock, events=events)  # Default Properties.Get returns UnknownObject with zero JobRemoved.
    server.start()

    marker = tmp_path / "must-not-exist"
    spawned: list[subprocess.Popen[Any]] = []

    def tracking_popen(argv, **kwargs):
        proc = subprocess.Popen(argv, **kwargs)
        spawned.append(proc)
        return proc

    def fake_busctl(argv, **kwargs):
        pid = int(argv[argv.index("PIDs") + 3])
        _write_fake_cgroup(fake_proc, pid, f"/engine-room.slice/{scope_unit}")
        return subprocess.CompletedProcess(argv, 0, stdout=f'o "{job_path}"\n', stderr="")

    r_in, w_in = os.pipe()
    out_fd = os.open(tmp_path / "out.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    err_fd = os.open(tmp_path / "err.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        with pytest.raises(RuntimeError, match="ended without JobRemoved") as exc_info:
            antigravity.spawn_in_transient_scope(
                [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"],
                scope_unit=scope_unit,
                cwd=tmp_path,
                env=dict(os.environ),
                stdin=r_in,
                stdout=out_fd,
                stderr=err_fd,
                proc=fake_proc,
                busctl_runner=fake_busctl,
                job_subscriber_factory=lambda: antigravity.SystemdJobSubscriber(sock=c_sock),
                popen_factory=tracking_popen,
            )
        assert getattr(exc_info.value, "before_process_ran", False) is True
        assert not marker.exists()
        assert len(spawned) == 1 and spawned[0].poll() is not None
    finally:
        for fd in (r_in, w_in, out_fd, err_fd):
            os.close(fd)
        server.join()


@pytest.mark.parametrize("bad_result", ["failed", "canceled", "timeout"])
def test_wo1_non_done_job_removed_refuses_reaps_child_and_marks_before_process_ran(tmp_path, bad_result):
    scope_unit = antigravity.neon_scope_unit_name(f"wo1-{bad_result}", 1)
    job_path = "/org/freedesktop/systemd1/job/8181"
    events: list[str] = []
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()
    c_sock, s_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    server = _FakeDbusServer(s_sock, events=events)
    server.start()

    marker = tmp_path / "must-not-run"
    spawned: list[subprocess.Popen[Any]] = []

    def tracking_popen(argv, **kwargs):
        proc = subprocess.Popen(argv, **kwargs)
        spawned.append(proc)
        return proc

    def fake_busctl(argv, **kwargs):
        pid = int(argv[argv.index("PIDs") + 3])
        _write_fake_cgroup(fake_proc, pid, f"/engine-room.slice/{scope_unit}")
        server.emit_job_removed(8181, job_path, scope_unit, bad_result)
        return subprocess.CompletedProcess(argv, 0, stdout=f'o "{job_path}"\n', stderr="")

    r_in, w_in = os.pipe()
    out_fd = os.open(tmp_path / "out.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    err_fd = os.open(tmp_path / "err.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        with pytest.raises(RuntimeError, match=bad_result) as exc_info:
            antigravity.spawn_in_transient_scope(
                [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"],
                scope_unit=scope_unit,
                cwd=tmp_path,
                env=dict(os.environ),
                stdin=r_in,
                stdout=out_fd,
                stderr=err_fd,
                proc=fake_proc,
                busctl_runner=fake_busctl,
                job_subscriber_factory=lambda: antigravity.SystemdJobSubscriber(sock=c_sock),
                popen_factory=tracking_popen,
            )
        assert getattr(exc_info.value, "before_process_ran", False) is True
        assert not marker.exists()
        assert len(spawned) == 1 and spawned[0].poll() is not None
    finally:
        for fd in (r_in, w_in, out_fd, err_fd):
            os.close(fd)
        server.join()


@pytest.mark.parametrize("bad_cgroup", [None, "/user.slice/wrong.scope"])
def test_wo1_unattested_cgroup_fails_closed_reaps_child_and_marks_before_process_ran(tmp_path, bad_cgroup):
    scope_unit = antigravity.neon_scope_unit_name("wo1-cgroup", 1)
    job_path = "/org/freedesktop/systemd1/job/9191"
    events: list[str] = []
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()
    c_sock, s_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    server = _FakeDbusServer(s_sock, events=events)
    server.start()

    marker = tmp_path / "must-not-run"
    spawned: list[subprocess.Popen[Any]] = []

    def tracking_popen(argv, **kwargs):
        proc = subprocess.Popen(argv, **kwargs)
        spawned.append(proc)
        return proc

    def fake_busctl(argv, **kwargs):
        pid = int(argv[argv.index("PIDs") + 3])
        if bad_cgroup is not None:
            _write_fake_cgroup(fake_proc, pid, bad_cgroup)
        server.emit_job_removed(9191, job_path, scope_unit, "done")
        return subprocess.CompletedProcess(argv, 0, stdout=f'o "{job_path}"\n', stderr="")

    r_in, w_in = os.pipe()
    out_fd = os.open(tmp_path / "out.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    err_fd = os.open(tmp_path / "err.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        with pytest.raises(RuntimeError, match="not attested") as exc_info:
            antigravity.spawn_in_transient_scope(
                [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"],
                scope_unit=scope_unit,
                cwd=tmp_path,
                env=dict(os.environ),
                stdin=r_in,
                stdout=out_fd,
                stderr=err_fd,
                proc=fake_proc,
                busctl_runner=fake_busctl,
                job_subscriber_factory=lambda: antigravity.SystemdJobSubscriber(sock=c_sock),
                popen_factory=tracking_popen,
            )
        assert getattr(exc_info.value, "before_process_ran", False) is True
        assert not marker.exists()
        assert len(spawned) == 1 and spawned[0].poll() is not None
    finally:
        for fd in (r_in, w_in, out_fd, err_fd):
            os.close(fd)
        server.join()


@pytest.mark.parametrize("disconnect_mode", ["name_owner_changed", "eof"])
def test_wo1_bus_disconnect_fails_closed_and_reaps_child(tmp_path, disconnect_mode):
    scope_unit = antigravity.neon_scope_unit_name(f"wo1-{disconnect_mode}", 1)
    job_path = "/org/freedesktop/systemd1/job/9292"
    events: list[str] = []
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()
    c_sock, s_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)

    def _handle_get(srv: _FakeDbusServer, req_serial: int, path: str) -> None:
        srv.send_raw(_pack_reply(srv._next_serial(), req_serial, "v", _pack_variant_str("running")))
        if disconnect_mode == "name_owner_changed":
            srv.emit_systemd_disconnect()
        else:
            srv.close_peer()

    server = _FakeDbusServer(s_sock, events=events, on_properties_get=_handle_get)
    server.start()

    spawned: list[subprocess.Popen[Any]] = []

    def tracking_popen(argv, **kwargs):
        proc = subprocess.Popen(argv, **kwargs)
        spawned.append(proc)
        return proc

    def fake_busctl(argv, **kwargs):
        pid = int(argv[argv.index("PIDs") + 3])
        _write_fake_cgroup(fake_proc, pid, f"/engine-room.slice/{scope_unit}")
        return subprocess.CompletedProcess(argv, 0, stdout=f'o "{job_path}"\n', stderr="")

    r_in, w_in = os.pipe()
    out_fd = os.open(tmp_path / "out.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    err_fd = os.open(tmp_path / "err.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        with pytest.raises(RuntimeError, match="D-Bus|disconnected|closed") as exc_info:
            antigravity.spawn_in_transient_scope(
                [sys.executable, "-c", "pass"],
                scope_unit=scope_unit,
                cwd=tmp_path,
                env=dict(os.environ),
                stdin=r_in,
                stdout=out_fd,
                stderr=err_fd,
                proc=fake_proc,
                busctl_runner=fake_busctl,
                job_subscriber_factory=lambda: antigravity.SystemdJobSubscriber(sock=c_sock),
                popen_factory=tracking_popen,
            )
        assert getattr(exc_info.value, "before_process_ran", False) is True
        assert len(spawned) == 1 and spawned[0].poll() is not None
    finally:
        for fd in (r_in, w_in, out_fd, err_fd):
            os.close(fd)
        server.join()


# ---------------------------------------------------------------------------
# WO-3 tests: oc_agy.close store modules, wait_for_no_passing, stop validation
# ---------------------------------------------------------------------------


def _seed_session(store: EngineStore, sid: str, **extra: Any) -> None:
    row = {
        "id": sid,
        "engine": "antigravity",
        "role": "worker",
        "model": "antigravity/gemini-4-neon",
        "requested_model": "antigravity/gemini-4-neon",
        "generation": 4,
        "pid": 99999999,
        "pid_start": 1,
        "boot_id": "private-test-boot",
        "holds_seat": 0,
        "covered_seq": 0,
        "close_on_done": 0,
        "live_state": "running",  # Lifecycle §2.2: seed the recorded state.
        "program_kind": "freestanding",
        **extra,
    }
    with store.write("state") as tx:
        tx.execute(
            f"INSERT INTO sessions ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
            tuple(row.values()),
        )


def _stop_reply(
    status: str,
    *,
    code: str | None = None,
    pids: list[int] | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "code": code,
        "pids": [] if pids is None else list(pids),
        "detail": detail or status,
        "unknown_proc_entries": [],
        "term_sent": [],
        "kill_sent": [],
    }


_UNSET = object()


class _FakeAgyHost:
    def __init__(self, reply: Any = _UNSET) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.reply = _stop_reply("already_absent", detail="already_absent (test)") if reply is _UNSET else reply

    def call(self, method: str, **params: Any) -> Any:
        self.calls.append((method, dict(params)))
        return self.reply


@pytest.fixture
def real_union_world(tmp_path):
    store = open_union_engine_store(tmp_path / "engine.sqlite3")
    _seed_session(
        store,
        CALLER,
        engine="opencode",
        role="manager",
        generation=None,
        pid=None,
        pid_start=None,
        boot_id=None,
        seat="role:primary",
        holds_seat=1,
    )
    try:
        yield store, Room(store)
    finally:
        store.close()


def test_wo3_oc_agy_close_composes_x22_waits_for_passing_and_passes_integer_generation(
    real_union_world,
    monkeypatch,
):
    store, room = real_union_world
    sid = oc_agy.new_execution_id()
    _seed_session(store, sid, generation=4, engine_session_id="native-conv-4")

    # Lifecycle §5.5: the real act-stop selector binds F5 X22, with no X6 or purge write.
    exts = identity.load_extension_fillers()
    assert not exts.hooks_for("X6")
    assert [piece for piece, _hook in exts.hooks_for("X22")] == ["F5"]
    mods = park_write_modules()
    assert set(mods) != {"state"}
    assert "supervision" in mods and "purge" not in mods

    mail = Mail(store)
    msg, _ = mail.send(
        kind="steer",
        to=sid,
        body="Passing work in flight.",
        key="u23-c3-a-passing",
        delivery="queue",
        wake="now",
        env=ENV,
    )
    with store.write("state") as tx:
        tx.execute(
            "UPDATE messages SET state = 'passing', passed_to = ?, generation = 4, claims = 1 WHERE id = ?",
            (sid, msg["id"]),
        )

    waiting = threading.Event()
    failures: list[BaseException] = []
    results: list[dict[str, Any]] = []
    host = _FakeAgyHost(_stop_reply("orphans_ended", pids=[77], detail="orphans_ended (test)"))

    orig_select = selectors.DefaultSelector.select

    def _signaling_select(self, timeout=None):
        waiting.set()
        return orig_select(self, timeout)

    monkeypatch.setattr(selectors.DefaultSelector, "select", _signaling_select)

    def _run_close() -> None:
        thread_store = EngineStore.open(store.path)
        try:
            results.append(oc_agy.close(sid, store=thread_store, host=host, env=ENV))
        except BaseException as exc:
            failures.append(exc)
            waiting.set()
        finally:
            thread_store.close()

    thread = threading.Thread(target=_run_close)
    thread.start()
    try:
        assert waiting.wait(timeout=5)
        assert not failures
        # Lifecycle §§4.1 and 5.5: the act stop commits before waiting and writes no purge row.
        data = room.session(sid, live=False)["data"]
        assert data["live_state"] == "stopped" and data["ended_by_act"] is True
        assert store.read("SELECT target FROM purges WHERE target = ?", (sid,)) == []
        # Host stop MUST NOT have been called while the message is still 'passing'.
        assert host.calls == []
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed' WHERE id = ?", (msg["id"],))
    finally:
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed' WHERE id = ?", (msg["id"],))
        thread.join(timeout=5)
        assert not thread.is_alive()

    assert not failures
    assert len(results) == 1
    assert results[0]["execution_id"] == sid
    assert results[0]["status"] == "stopped" and results[0]["changed"] is True  # Lifecycle §4.1.
    assert results[0]["stop_result"] == host.reply
    assert host.calls == [("antigravity", {
        "operation": "close", "session_id": sid, "generation": 4, "stop_id": results[0]["stop_id"],
    })]
    assert type(host.calls[0][1]["generation"]) is int


@pytest.mark.parametrize(
    "reply",
    [
        _stop_reply("already_absent", detail="already_absent (boot_id changed)"),
        _stop_reply("orphans_ended", pids=[88], detail="orphans_ended (cgroup emptied)"),
    ],
)
def test_wo3_oc_agy_close_accepts_already_absent_and_orphans_ended(real_union_world, reply):
    store, room = real_union_world
    sid = oc_agy.new_execution_id()
    _seed_session(store, sid, generation=2)
    host = _FakeAgyHost(reply)

    res = oc_agy.close(sid, store=store, host=host, env=ENV)
    assert res["execution_id"] == sid
    assert res["status"] == "stopped" and res["changed"] is True  # Lifecycle §4.1.
    assert res["stop_result"] == reply
    assert host.calls == [("antigravity", {
        "operation": "close", "session_id": sid, "generation": 2, "stop_id": res["stop_id"],
    })]
    row = room.session(sid, live=False)["data"]
    assert row["live_state"] == "stopped" and row["ended_by_act"] is True
    assert store.read("SELECT state FROM purges WHERE target = ?", (sid,)) == []  # Lifecycle §5.5.


@pytest.mark.parametrize(
    "reply,expected_code,expected_pids,expected_tokens",
    [
        (
            _stop_reply(
                "not_known",
                code="frontend_not_known",
                pids=[],
                detail="not known (frontend witness invalid or unreadable)",
            ),
            "frontend_not_known",
            [],
            ("not_known", "frontend_not_known", "[]", "frontend witness invalid or unreadable"),
        ),
        (
            _stop_reply(
                "not_known",
                code=None,
                pids=[],
                detail="not known (missing witness)",
            ),
            "not_known",
            [],
            ("not_known", "missing witness"),
        ),
        (
            _stop_reply(
                "close_stuck",
                code="close_stuck",
                pids=[4242, 4243],
                detail="close_stuck (2 pid(s) remaining)",
            ),
            "close_stuck",
            [4242, 4243],
            ("close_stuck", "[4242, 4243]", "2 pid(s) remaining"),
        ),
        (
            {"closed": True},
            "malformed_close_reply",
            None,
            ("status=None", "code=None", "pids=None", "detail=None"),
        ),
        (
            {"status": "unexpected", "code": None, "pids": [9], "detail": "bogus"},
            "malformed_close_reply",
            [9],
            ("unexpected", "[9]", "bogus"),
        ),
        (
            "not-a-mapping",
            "malformed_close_reply",
            [],
            ("malformed_close_reply", "not-a-mapping"),
        ),
        (
            None,
            "malformed_close_reply",
            [],
            ("malformed_close_reply", "None"),
        ),
    ],
)
def test_wo3_oc_agy_close_preserves_unsettled_and_refuses_malformed_replies(
    real_union_world,
    reply,
    expected_code,
    expected_pids,
    expected_tokens,
):
    store, room = real_union_world
    sid = oc_agy.new_execution_id()
    _seed_session(store, sid, generation=5)
    host = _FakeAgyHost(reply)

    if isinstance(reply, dict) and reply.get("status") in {"not_known", "close_stuck", "scope_stop_failed"}:
        # Lifecycle §4.1: an unsettled stop returns its unchanged receipt and one keyed Desk item.
        res = oc_agy.close(sid, store=store, host=host, env=ENV)
        assert res["status"] == "stopped" and res["stop_result"] == reply
        code = reply.get("code")
        suffix = f":{code}" if code and code != reply["status"] else ""
        key = f"lifecycle-unsettled:{sid}:5:stop_{reply['status']}{suffix}"
        assert res["desk_item"] == key
        assert [row["to"] for row in store.read('SELECT "to" FROM messages WHERE key = ?', (key,))] == ["role:desk"]
    else:
        # Malformed engine replies retain their named failure and all original detail checks.
        with pytest.raises(oc_agy.SeatError) as exc_info:
            oc_agy.close(sid, store=store, host=host, env=ENV)
        err = exc_info.value
        assert err.exit_code == oc_agy.EXIT_ERROR
        assert err.code == expected_code
        assert err.pids == expected_pids
        for token in expected_tokens:
            assert token in str(err)

    # Lifecycle §5.5: the durable act stop survives every receipt without scheduling purge.
    row = room.session(sid, live=False)["data"]
    assert row["live_state"] == "stopped" and row["ended_by_act"] is True
    assert store.read("SELECT state FROM purges WHERE target = ?", (sid,)) == []
    assert host.calls == [("antigravity", {
        "operation": "close", "session_id": sid, "generation": 5,
        "stop_id": room.stop_receipts(sid)["items"][0]["stop_id"],
    })]
