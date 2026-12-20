"""Boot-pinned cgroup namespace acceptance (WSL 3.x non-initial namespace) stays fail-closed."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from engine import identity
from engine.identity import INIT_CGROUP_NS, IdentityRefused, pinned_init_cgroup_ns, require_system_cgroup_ns

UID = os.getuid()
WSL_NS = "cgroup:[4026532210]"


def _pin(tmp_path: Path, value: str = WSL_NS, *, dir_mode: int = 0o755, file_mode: int = 0o644) -> Path:
    d = tmp_path / "pin"
    d.mkdir()
    p = d / "init-cgroup-ns"
    p.write_text(value + "\n", encoding="ascii")
    p.chmod(file_mode)
    d.chmod(dir_mode)
    return p


def test_initial_namespace_needs_no_pin(tmp_path):
    require_system_cgroup_ns(INIT_CGROUP_NS, "x", pin_path=tmp_path / "missing" / "pin", owner_uid=UID)


def test_pinned_namespace_accepted(tmp_path):
    pin = _pin(tmp_path)
    assert pinned_init_cgroup_ns(pin, owner_uid=UID) == WSL_NS
    require_system_cgroup_ns(WSL_NS, "x", pin_path=pin, owner_uid=UID)


def test_other_namespace_refused(tmp_path):
    pin = _pin(tmp_path)
    with pytest.raises(IdentityRefused, match="non-system cgroup namespace"):
        require_system_cgroup_ns("cgroup:[4026532999]", "x", pin_path=pin, owner_uid=UID)


def test_missing_pin_refused(tmp_path):
    with pytest.raises(IdentityRefused, match="pin directory"):
        require_system_cgroup_ns(WSL_NS, "x", pin_path=tmp_path / "missing" / "pin", owner_uid=UID)
    (tmp_path / "d").mkdir()
    with pytest.raises(IdentityRefused, match="cannot open"):
        require_system_cgroup_ns(WSL_NS, "x", pin_path=tmp_path / "d" / "pin", owner_uid=UID)


def test_wrong_owner_refused(tmp_path):
    pin = _pin(tmp_path)
    with pytest.raises(IdentityRefused, match="uid-"):
        require_system_cgroup_ns(WSL_NS, "x", pin_path=pin, owner_uid=UID + 1)


@pytest.mark.parametrize("dir_mode,file_mode", [(0o775, 0o644), (0o757, 0o644), (0o755, 0o664), (0o755, 0o646)])
def test_group_or_other_writable_refused(tmp_path, dir_mode, file_mode):
    pin = _pin(tmp_path, dir_mode=dir_mode, file_mode=file_mode)
    with pytest.raises(IdentityRefused, match="without group/other write"):
        require_system_cgroup_ns(WSL_NS, "x", pin_path=pin, owner_uid=UID)


def test_symlink_pin_refused(tmp_path):
    real = _pin(tmp_path)
    d = tmp_path / "lnk"
    d.mkdir()
    (d / "init-cgroup-ns").symlink_to(real)
    with pytest.raises(IdentityRefused, match="cannot open"):
        require_system_cgroup_ns(WSL_NS, "x", pin_path=d / "init-cgroup-ns", owner_uid=UID)


@pytest.mark.parametrize("value", ["", "cgroup:[abc]", "cgroup:[1]\ncgroup:[2]", "4026532210"])
def test_malformed_pin_refused(tmp_path, value):
    pin = _pin(tmp_path, value=value)
    with pytest.raises(IdentityRefused, match="holds no cgroup"):
        pinned_init_cgroup_ns(pin, owner_uid=UID)


def test_attested_unit_uses_pin(tmp_path, monkeypatch):
    pin = _pin(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_NS_PIN", pin)
    real = identity.pinned_init_cgroup_ns
    monkeypatch.setattr(identity, "pinned_init_cgroup_ns", lambda p=None, *, owner_uid=0: real(p, owner_uid=UID))
    ns = tmp_path / "ns"
    ns.symlink_to(WSL_NS)
    cg = tmp_path / "cgroup"
    cg.write_text("0::/system.slice/oc-standing-recover.service\n", encoding="utf-8")
    kind, unit = identity.attested_unit(cg, ns_link=ns, environ={})
    assert unit == "oc-standing-recover"
    ns2 = tmp_path / "ns2"
    ns2.symlink_to("cgroup:[4026532999]")
    with pytest.raises(IdentityRefused):
        identity.attested_unit(cg, ns_link=ns2, environ={})


def _use_pin(tmp_path: Path, monkeypatch) -> Path:
    pin = _pin(tmp_path)
    monkeypatch.setattr(identity, "DEFAULT_NS_PIN", pin)
    real = identity.pinned_init_cgroup_ns
    monkeypatch.setattr(identity, "pinned_init_cgroup_ns", lambda p=None, *, owner_uid=0: real(p, owner_uid=UID))
    return pin


def _peer_proc(tmp_path: Path, monkeypatch, ns_value: str, unit: str = "oc-standing-recover.service") -> None:
    """Fake /proc for this process: real kernel fdinfo for the pidfd, chosen cgroup namespace, system unit cgroup."""
    fake = tmp_path / f"proc-{ns_value.strip('cgroup:[]')}"
    (fake / "self").mkdir(parents=True)
    (fake / "self" / "fdinfo").symlink_to("/proc/self/fdinfo")
    pid_dir = fake / str(os.getpid())
    (pid_dir / "ns").mkdir(parents=True)
    (pid_dir / "ns" / "cgroup").symlink_to(ns_value)
    (pid_dir / "cgroup").write_text(f"0::/system.slice/{unit}\n", encoding="utf-8")
    (pid_dir / "environ").write_bytes(b"PATH=/usr/bin\x00HOME=/tmp\x00")
    monkeypatch.setattr(identity, "_PROC_ROOT", fake)


def test_attested_peer_unit_uses_pin(tmp_path, monkeypatch):
    """Real SO_PEERPIDFD peer in PID 1's pinned namespace is attested; a peer in another namespace is refused."""
    import socket

    _use_pin(tmp_path, monkeypatch)
    _peer_proc(tmp_path, monkeypatch, WSL_NS)
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        assert identity.attested_peer_unit(b) == ("job", "oc-standing-recover")
    finally:
        a.close()
        b.close()

    _peer_proc(tmp_path, monkeypatch, "cgroup:[4026532999]")
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        with pytest.raises(IdentityRefused, match="non-system cgroup namespace"):
            identity.attested_peer_unit(b)
    finally:
        a.close()
        b.close()


def test_attest_stopped_unit_uses_pin(tmp_path, monkeypatch):
    """The engine stop hook's attestation accepts PID 1's pinned namespace and refuses another."""
    import oc_engine

    _use_pin(tmp_path, monkeypatch)
    cg = tmp_path / "cgroup"
    cg.write_text("0::/system.slice/oc-engine.service\n", encoding="utf-8")
    ns = tmp_path / "ns"
    ns.symlink_to(WSL_NS)
    assert oc_engine._attest_stopped_unit(cgroup_file=cg, ns_link=ns, environ={}) == ("engine", "oc-engine.service")
    ns2 = tmp_path / "ns2"
    ns2.symlink_to("cgroup:[4026532999]")
    with pytest.raises(IdentityRefused, match="non-system cgroup namespace"):
        oc_engine._attest_stopped_unit(cgroup_file=cg, ns_link=ns2, environ={})


def test_unit_template_is_root_and_early():
    text = (Path(__file__).resolve().parent / "systemd" / "oc-cgroup-ns-pin.service").read_text(encoding="utf-8")
    assert "User=" not in text
    assert "Before=sysinit.target" in text and "WantedBy=sysinit.target" in text
    assert "DefaultDependencies=no" in text
    assert str(identity.DEFAULT_NS_PIN.parent) in text and identity.DEFAULT_NS_PIN.name in text
    assert "oc.sh engine install)" in text and "install-ns-pin" not in text
