"""Fixture tests for oc.sh net_sysctl. A fake sudo writes into a temporary /etc and /proc/sys; nothing real runs."""
from pathlib import Path

import pytest

import oc_net_sysctl as ns


class FakeSudo:
    """The installer's `run`: tee writes the file, sysctl -p / -w set the fake /proc/sys, rm deletes; all recorded."""

    def __init__(self, proc_sys, ignore_apply=False):
        self.proc_sys, self.calls, self.ignore_apply = proc_sys, [], ignore_apply

    def set(self, key, value):
        if not self.ignore_apply:
            (self.proc_sys / key.replace(".", "/")).write_text(value + "\n")

    def __call__(self, *command, input_text=None):
        self.calls.append(command)
        if command[0] == "tee":
            Path(command[1]).write_text(input_text)
        elif command[0] == "rm":
            Path(command[-1]).unlink(missing_ok=True)
        elif command[:2] == ("sysctl", "-p"):
            lines = [l for l in Path(command[2]).read_text().splitlines() if l and not l.startswith("#")]
            for line in lines:
                key, value = (part.strip() for part in line.split("="))
                self.set(key, value)
            return "\n".join(lines) + "\n"
        elif command[:2] == ("sysctl", "-w"):
            key, value = command[2].split("=")
            self.set(key, value)
        return ""


@pytest.fixture
def box(tmp_path):
    proc_sys = tmp_path / "proc_sys"
    (proc_sys / "net/ipv4").mkdir(parents=True)
    (proc_sys / "net/ipv4/tcp_retries2").write_text("15\n")
    return tmp_path / "90-opencode-companion-net.conf", proc_sys


def test_fresh_install_writes_applies_and_verifies(box):
    dropin, proc_sys = box
    sudo, out = FakeSudo(proc_sys), []
    assert ns.install(dropin, proc_sys, run=sudo, out=out.append) == 0
    assert dropin.read_text() == ns.render()
    assert "net.ipv4.tcp_retries2 = 8\n" in dropin.read_text()
    assert ns.live("net.ipv4.tcp_retries2", proc_sys) == "8"
    assert [c[:2] for c in sudo.calls] == [("tee", str(dropin)), ("chmod", "0644"), ("sysctl", "-p")]
    assert out[-1] == "live: net.ipv4.tcp_retries2 = 8"


def test_second_install_is_unchanged_and_runs_no_sudo(box):
    dropin, proc_sys = box
    ns.install(dropin, proc_sys, run=FakeSudo(proc_sys), out=lambda _: None)
    again, out = FakeSudo(proc_sys), []
    assert ns.install(dropin, proc_sys, run=again, out=out.append) == 0
    assert again.calls == [] and out[0].startswith("unchanged:")


def test_live_value_reset_by_hand_is_reapplied_without_rewriting_the_file(box):
    dropin, proc_sys = box
    ns.install(dropin, proc_sys, run=FakeSudo(proc_sys), out=lambda _: None)
    (proc_sys / "net/ipv4/tcp_retries2").write_text("15\n")
    sudo = FakeSudo(proc_sys)
    ns.install(dropin, proc_sys, run=sudo, out=lambda _: None)
    assert [c[:2] for c in sudo.calls] == [("sysctl", "-p")]
    assert ns.live("net.ipv4.tcp_retries2", proc_sys) == "8"


def test_a_value_that_does_not_take_fails_loudly(box):
    dropin, proc_sys = box
    with pytest.raises(RuntimeError, match="did not take"):
        ns.install(dropin, proc_sys, run=FakeSudo(proc_sys, ignore_apply=True), out=lambda _: None)


def test_status_says_what_is_missing(box):
    dropin, proc_sys = box
    out = []
    assert ns.status(dropin, proc_sys, out=out.append) == 1
    assert "MISSING" in out[0] and "wanted 8" in out[1]
    ns.install(dropin, proc_sys, run=FakeSudo(proc_sys), out=lambda _: None)
    out = []
    assert ns.status(dropin, proc_sys, out=out.append) == 0
    assert out == [f"drop-in {dropin}: in place", "net.ipv4.tcp_retries2 = 8"]


def test_uninstall_removes_the_file_and_restores_the_kernel_default(box):
    dropin, proc_sys = box
    ns.install(dropin, proc_sys, run=FakeSudo(proc_sys), out=lambda _: None)
    ns.uninstall(dropin, proc_sys, run=FakeSudo(proc_sys), out=lambda _: None)
    assert not dropin.exists()
    assert ns.live("net.ipv4.tcp_retries2", proc_sys) == "15"


def test_render_names_the_reason_and_the_record():
    text = ns.render()
    assert "[ap:OKUCEJ]" in text and "oc.sh net_sysctl --install" in text
    assert ns.SETTINGS == {"net.ipv4.tcp_retries2": "8"}
