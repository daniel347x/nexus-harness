"""Leg-2 newness-plus-byte-identity ownership, with no live reads or writes."""
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_archive_cut as A
from test_oc_archive_gc import Files, ReadAborted, prepare, invoke
from test_oc_archive_narrow import Fake, IDS


@pytest.fixture(autouse=True)
def isolated_roots(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "SCRY_DIR", tmp_path / "runs")
    monkeypatch.delenv("OC_ARCHIVE_CUT_SCRY_DIR", raising=False)
    monkeypatch.setenv("OC_ARCHIVE_CUT_KEYSTONE_DIR", str(tmp_path / "nexus_backups"))


class MissingKey(Files):
    def __init__(self, directory, mode="one"):
        super().__init__(directory)
        self.mode, self.other_files = mode, []

    async def call(self, family, verb, params):
        reply = await super().call(family, verb, params)
        if verb != "scry":
            return reply
        ack = json.loads(reply)
        own = self.backup_files[-1]
        if self.mode in ("different", "zero", "two"):
            other = self.backups / f"other-{len(self.outputs)}.json"
            other.write_bytes(own.read_bytes() if self.mode == "two" else b"another caller's different bytes")
            self.other_files.append(other)
        if self.mode == "zero":
            own.unlink()
        if self.mode == "error":
            raise RuntimeError("reply lost after the copy was written")
        if self.mode == "aborted":
            raise ReadAborted("interrupted after the copy was written")
        ack.pop("keystone_backup_path")
        return json.dumps(ack)


def identical_before_call(wf, tmp_path):
    """Create the exact fake terrain as an older neighbour before taking names."""
    seed = tmp_path / "seed.json"
    asyncio.run(Fake.call(wf, "node", "scry", {"root_handle": IDS["root"], "allow_anchor_dock": True,
        "size_limit": 2**63 - 1, "output_file": str(seed)}))
    prior = wf.backups / "old-identical.json"
    prior.write_bytes(seed.read_bytes())
    seed.unlink()
    return prior


def keystone_warnings(capsys):
    return [line for line in capsys.readouterr().out.splitlines() if line.startswith("WARN:") and "keystone" in line]


@pytest.mark.parametrize("mode", ["main", "narrow", "legacy"])
def test_new_identical_keystones_are_removed_by_the_one_owner_in_every_reader(mode, tmp_path):
    wf = MissingKey(tmp_path)
    async def run():
        await invoke(wf, mode, await prepare(wf, mode))
    asyncio.run(run())
    assert wf.backup_files and all(not p.exists() for p in wf.backup_files)
    assert not list(A.SCRY_DIR.iterdir())


def test_preexisting_identical_keystone_is_never_a_candidate(tmp_path, capsys):
    wf = MissingKey(tmp_path)
    prior = identical_before_call(wf, tmp_path)
    expected = prior.read_bytes()
    asyncio.run(A.read_program(wf, IDS["root"]))
    assert prior.read_bytes() == expected
    assert not wf.backup_files[-1].exists()
    assert not keystone_warnings(capsys)


def test_new_nonidentical_file_is_kept_while_the_unique_own_copy_is_removed(tmp_path, capsys):
    wf = MissingKey(tmp_path, "different")
    asyncio.run(A.read_program(wf, IDS["root"]))
    assert not wf.backup_files[-1].exists()
    assert wf.other_files[-1].read_bytes() == b"another caller's different bytes"
    assert not keystone_warnings(capsys)


@pytest.mark.parametrize("mode,count", [("zero", 0), ("two", 2)])
def test_zero_or_several_new_identical_matches_warn_once_and_delete_none(mode, count, tmp_path, capsys):
    wf = MissingKey(tmp_path, mode)
    asyncio.run(A.read_program(wf, IDS["root"]))
    warnings = keystone_warnings(capsys)
    assert len(warnings) == 1 and f"{count} new byte-identical matches" in warnings[0]
    assert all(p.exists() for p in wf.other_files)
    if count:
        assert all(p.exists() for p in wf.backup_files)


@pytest.mark.parametrize("where", ["missing", "unreadable"])
def test_unavailable_backup_directory_warns_once_and_the_cli_still_succeeds(where, tmp_path, monkeypatch, capsys):
    wf = MissingKey(tmp_path)
    if where == "missing":
        monkeypatch.setenv("OC_ARCHIVE_CUT_KEYSTONE_DIR", str(tmp_path / "absent"))
    else:
        real = os.listdir
        def denied(path):
            if Path(path) == wf.backups:
                raise PermissionError("injected names listing failure")
            return real(path)
        monkeypatch.setattr(os, "listdir", denied)
    monkeypatch.setattr(A, "Workflowy", lambda: wf)
    assert A.main([IDS["root"]]) == 0
    warnings = keystone_warnings(capsys)
    assert len(warnings) == 1 and "identification unavailable" in warnings[0]
    assert wf.backup_files[-1].exists()
    assert not list(A.SCRY_DIR.iterdir())


def test_returned_path_has_priority_without_a_usable_listing_or_fallback_hash(tmp_path, monkeypatch, capsys):
    # The fallback control makes the ownership change mutation-sensitive too.
    fallback = MissingKey(tmp_path)
    asyncio.run(A.read_program(fallback, IDS["root"]))
    assert not fallback.backup_files[-1].exists()
    capsys.readouterr()
    exact_root = tmp_path / "exact"
    exact_root.mkdir()
    wf = Files(exact_root)
    monkeypatch.setenv("OC_ARCHIVE_CUT_KEYSTONE_DIR", str(tmp_path / "unavailable"))
    monkeypatch.setattr(A.ScryArtifacts, "fingerprint", lambda *args: pytest.fail("reply path must not need a fallback hash"))
    asyncio.run(A.read_program(wf, IDS["root"]))
    assert not wf.backup_files[-1].exists()
    assert not keystone_warnings(capsys)


def test_keep_scry_retains_the_identified_copy_and_prints_its_proof(tmp_path, monkeypatch, capsys):
    wf = MissingKey(tmp_path)
    monkeypatch.setattr(A, "Workflowy", lambda: wf)
    assert A.main([IDS["root"], "--keep-scry"]) == 0
    assert wf.backup_files[-1].exists()
    assert len(list(wf.outputs[-1].parent.iterdir())) == 4
    out = capsys.readouterr().out
    assert "(identified: new," in out and "sha256 " in out


@pytest.mark.parametrize("mode,error", [("error", RuntimeError), ("aborted", ReadAborted)])
def test_fallback_cleanup_preserves_a_lost_reply_or_baseexception(mode, error, tmp_path):
    wf = MissingKey(tmp_path, mode)
    with pytest.raises(error):
        asyncio.run(A.read_program(wf, IDS["root"]))
    assert not wf.backup_files[-1].exists()
    assert not list(A.SCRY_DIR.iterdir())


@pytest.mark.parametrize("env,expected", [
    ({"runtime": r"R:\private-runtime", "local": r"L:\Local", "home": r"H:\user"}, "/mnt/r/private-runtime/nexus_backups"),
    ({"local": r"L:\Local", "roaming": r"R:\Roaming", "home": r"H:\user"}, "/mnt/l/Local/workflowy-mcp/nexus_backups"),
    ({"roaming": r"R:\Roaming", "home": r"H:\user"}, "/mnt/r/Roaming/workflowy-mcp/nexus_backups"),
    ({"home": r"H:\user"}, "/mnt/h/user/AppData/Local/workflowy-mcp/nexus_backups"),
])
def test_daemon_runtime_resolution_matches_nexus_windows_precedence(env, expected, monkeypatch):
    monkeypatch.delenv("OC_ARCHIVE_CUT_KEYSTONE_DIR")
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        assert command[:4] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
        assert "WORKFLOWY_MCP_TEST_RUNTIME_DIR" in command[-1]
        assert "timeout" not in kwargs
        return SimpleNamespace(stdout=json.dumps(env))
    monkeypatch.setattr(A.subprocess, "run", run)
    owner = A.ScryArtifacts()
    assert str(owner.keystone_directory()) == expected
    assert str(owner.keystone_directory()) == expected and len(calls) == 1


def test_windows_path_override_bypasses_environment_query(monkeypatch):
    monkeypatch.setenv("OC_ARCHIVE_CUT_KEYSTONE_DIR", r"Q:\daemon\nexus_backups")
    monkeypatch.setattr(A.subprocess, "run", lambda *args, **kwargs: pytest.fail("explicit override needs no query"))
    assert str(A.ScryArtifacts().keystone_directory()) == "/mnt/q/daemon/nexus_backups"


@pytest.mark.parametrize("returned_key", [False, True])
def test_default_successful_cleanup_emits_no_warning(returned_key, tmp_path, monkeypatch, capsys):
    wf = Files(tmp_path) if returned_key else MissingKey(tmp_path)
    monkeypatch.setattr(A, "Workflowy", lambda: wf)
    assert A.main([IDS["root"]]) == 0
    assert "WARN:" not in capsys.readouterr().out
    assert not list(A.SCRY_DIR.iterdir())
    assert not wf.backup_files[-1].exists()


def test_expected_disappearance_is_silent_but_real_listing_failure_still_warns(tmp_path, monkeypatch, capsys):
    owner = A.ScryArtifacts()
    assert owner.directory_bytes(tmp_path / "already-removed") == 0
    assert capsys.readouterr().out == ""
    def denied(directory, onerror):
        onerror(PermissionError("injected real listing failure"))
        return iter(())
    monkeypatch.setattr(os, "walk", denied)
    assert owner.directory_bytes(tmp_path) == 0
    assert "WARN: cleanup listing unavailable" in capsys.readouterr().out
