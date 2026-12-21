"""W7-P1 acceptance tests: UnitSpec [ap:9JU2FQ] rev 4, §§4.1–4.2 and §9.1.

Process-field observations follow census Spec (B) [ap:AN1GGG] rev 1.

Imports of new production modules happen inside tests, so the pre-implementation
baseline is an ordinary assertion failure, never a collection error.
"""
from __future__ import annotations

import copy
import importlib
import importlib.util
import inspect
import json
import os
from pathlib import Path

import pytest


SCRIPTS = Path(__file__).resolve().parent
ACCOUNT = "a" * 32
GUARD_PATHS = {
    "protected_abs": ["/"],
    "protected_home_rel": ["", ".config", ".local", ".claude"],
    "dangerous_abs": ["/home", "/mnt", "/mnt/wsl", "/mnt/wslg"],
    "drive_root_pattern": "^/mnt/[^/]+$",
    "managed_home_rel": [".gemini/antigravity-cli", ".local/state/opencode-companion/claude-headless"],
}


def production(name):
    assert importlib.util.find_spec(name) is not None, f"W7 requires production module {name}"
    return importlib.import_module(name)


def snapshot(*, epoch=7, nodes=None):
    return {
        "snapshot_schema_version": 1, "epoch_number": epoch, "epoch_id": f"epoch-{epoch}",
        "snapshot_timestamp": "2026-12-11T12:00:00Z", "publication_kind": "base",
        "inventory_complete": True,
        "nodes_export": {"nodes": nodes if nodes is not None else [
            {"id": "root", "name": "Root", "parent_id": None},
        ]},
    }


def runtime_fixture(tmp_path, *, account=ACCOUNT, epoch=7):
    runtime = tmp_path / "runtime"
    folder = runtime / "cartographer_jobs" / ".coherence" / account
    folder.mkdir(parents=True)
    source = tmp_path / "snapshot.json"
    source.write_text(json.dumps(snapshot(epoch=epoch)), encoding="utf-8")
    manifest = folder / "manifest.json"
    manifest.write_text(json.dumps({
        "schema_version": 1, "base_snapshot_path": str(source), "epoch_number": epoch,
        "epoch_id": f"epoch-{epoch}", "updated_at": "2026-12-11T12:00:00Z",
    }), encoding="utf-8")
    return runtime, manifest, source


def assert_code(adapter, code, call):
    with pytest.raises(adapter.NexusAdapterError) as caught:
        call()
    assert caught.value.code == code


def test_manifest_v1_snapshot_v1_and_exact_public_values(tmp_path):
    adapter = production("nexus_adapter")
    runtime, manifest_path, source = runtime_fixture(tmp_path)
    manifest, snap = adapter.read_manifest_snapshot(runtime, require_single_account=True)
    assert manifest.schema_version == snap.snapshot_schema_version == 1
    assert manifest.manifest_path == manifest_path
    assert manifest.snapshot_path == source
    assert manifest.account_id == ACCOUNT
    assert manifest.epoch_number == snap.epoch_number == 7
    assert snap.nodes == snapshot()["nodes_export"]["nodes"]
    assert snap.node_count == 1 and snap.source_path == source
    assert snap.file_bytes == source.stat().st_size


@pytest.mark.parametrize("version", [None, True, "1", 2])
def test_manifest_schema_is_strictly_integer_one(tmp_path, version):
    adapter = production("nexus_adapter")
    runtime, path, _ = runtime_fixture(tmp_path)
    value = json.loads(path.read_text())
    if version is None:
        value.pop("schema_version")
    else:
        value["schema_version"] = version
    path.write_text(json.dumps(value))
    assert_code(adapter, "unsupported_manifest_schema", lambda: adapter.find_coherence_manifest(runtime))


@pytest.mark.parametrize("version", [None, True, "1", 2])
def test_live_snapshot_never_accepts_unversioned_or_coerced_version(version):
    adapter = production("nexus_adapter")
    value = snapshot()
    if version is None:
        value.pop("snapshot_schema_version")
    else:
        value["snapshot_schema_version"] = version
    assert_code(adapter, "unsupported_snapshot_schema", lambda: adapter.parse_snapshot_v1(value))


@pytest.mark.parametrize("export", [None, {}, {"nodes": None}, {"nodes": {}}])
def test_live_snapshot_requires_nodes_export_nodes_list(export):
    adapter = production("nexus_adapter")
    value = snapshot()
    value["nodes_export"] = export
    assert_code(adapter, "invalid_snapshot_envelope", lambda: adapter.parse_snapshot_v1(value))


def test_live_snapshot_envelope_check_does_not_walk_nodes():
    adapter = production("nexus_adapter")

    class OnePassOwnedByCaller(list):
        def __iter__(self):
            raise AssertionError("parse_snapshot_v1 must not walk the caller's node list")

    nodes = OnePassOwnedByCaller([{"id": "root", "name": "Root", "parent_id": None}])
    parsed = adapter.parse_snapshot_v1(snapshot(nodes=nodes))
    assert parsed.nodes is nodes and parsed.node_count == 1


def test_manifest_selection_and_single_account_contract(tmp_path):
    adapter = production("nexus_adapter")
    runtime, first, _ = runtime_fixture(tmp_path)
    second = first.parent.parent / ("b" * 32) / "manifest.json"
    second.parent.mkdir()
    value = json.loads(first.read_text())
    value["updated_at"] = "2026-12-11T13:00:00Z"
    second.write_text(json.dumps(value))
    assert adapter.find_coherence_manifest(runtime).manifest_path == second
    assert_code(adapter, "malformed", lambda: adapter.find_coherence_manifest(
        runtime, require_single_account=True))


def test_manifest_single_account_rejects_noncanonical_folder_name(tmp_path):
    adapter = production("nexus_adapter")
    runtime, _, _ = runtime_fixture(tmp_path, account="not-an-account-id")
    assert_code(adapter, "malformed", lambda: adapter.find_coherence_manifest(
        runtime, require_single_account=True))


def test_adapter_has_no_live_fallback_flags_or_unregistered_error_codes():
    adapter = production("nexus_adapter")
    for name in ("parse_snapshot_v1", "read_snapshot_v1", "read_manifest_snapshot", "parse_archive_export"):
        parameters = inspect.signature(getattr(adapter, name)).parameters
        assert not {"validate_records", "check_epoch", "require_archive_header", "allow_legacy_unversioned"}.intersection(parameters)
    expected = {"missing", "unreadable", "malformed", "unsupported_manifest_schema", "unsupported_snapshot_schema",
                "invalid_snapshot_envelope", "duplicate_node_ids", "epoch_mismatch", "manifest_advanced",
                "invalid_archive_export"}
    assert adapter.NEXUS_ERROR_CODES == frozenset(expected)
    with pytest.raises(ValueError):
        adapter.NexusAdapterError("an unregistered error", "No extra refusal is authorized")


def test_manifest_epoch_mismatch_is_unconditional(tmp_path):
    adapter = production("nexus_adapter")
    runtime, _, source = runtime_fixture(tmp_path)
    source.write_text(json.dumps(snapshot(epoch=8)))
    assert_code(adapter, "epoch_mismatch", lambda: adapter.read_manifest_snapshot(runtime))


def test_vanished_snapshot_with_advanced_manifest(tmp_path, monkeypatch):
    adapter = production("nexus_adapter")
    runtime, manifest, source = runtime_fixture(tmp_path)
    original = adapter.read_snapshot_v1

    def vanish(path, **kwargs):
        value = json.loads(manifest.read_text())
        value["base_snapshot_path"] = str(tmp_path / "new-snapshot.json")
        manifest.write_text(json.dumps(value))
        source.unlink()
        return original(path, **kwargs)

    monkeypatch.setattr(adapter, "read_snapshot_v1", vanish)
    assert_code(adapter, "manifest_advanced", lambda: adapter.read_manifest_snapshot(runtime))


def test_read_manifest_snapshot_cache_hit_and_release_before_parse(tmp_path, monkeypatch):
    adapter = production("nexus_adapter")
    runtime, _, source = runtime_fixture(tmp_path)
    cache, decodes = {}, []
    loads = json.loads
    modify_during_parse = [False]

    def counted(data, *args, **kwargs):
        # Tiny manifest JSON is allowed on every call. Count only the large snapshot.
        text = data.decode("utf-8-sig") if isinstance(data, bytes) else data
        if '"nodes_export"' in text:
            assert cache == {}, "the old snapshot must be released before JSON decoding"
            decodes.append(text)
            if modify_during_parse[0]:
                source.write_text(json.dumps(snapshot(nodes=[
                    {"id": "changed", "name": "Changed during read", "parent_id": None},
                ])))
        return loads(data, *args, **kwargs)

    monkeypatch.setattr(json, "loads", counted)
    first = adapter.read_manifest_snapshot(runtime, cache=cache)[1]
    second = adapter.read_manifest_snapshot(runtime, cache=cache)[1]
    assert first is second and len(decodes) == 1
    source.write_text(json.dumps(snapshot(nodes=[
        {"id": "replacement", "name": "A larger replacement snapshot", "parent_id": None},
    ])))
    stamp = source.stat()
    os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000))
    third = adapter.read_manifest_snapshot(runtime, cache=cache)[1]
    assert third is not first and len(decodes) == 2
    assert third.nodes[0]["id"] == "replacement"
    source.write_text(json.dumps(snapshot(nodes=[
        {"id": "read", "name": "Read before concurrent replacement", "parent_id": None},
    ])))
    modify_during_parse[0] = True
    concurrent = adapter.read_manifest_snapshot(runtime, cache=cache)[1]
    assert concurrent.nodes[0]["id"] == "read"
    assert len(decodes) == 3 and cache == {}, "a changed post-read witness cannot be cached"


def test_snapshot_identity_raw_bytes_bom_and_no_follow(tmp_path):
    adapter = production("nexus_adapter")
    _, _, source = runtime_fixture(tmp_path)
    source.write_bytes(b"\xef\xbb\xbf" + json.dumps(snapshot()).encode())
    info = source.stat()
    assert adapter.snapshot_identity(source) == (
        source.absolute(), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    raw = []
    assert adapter.read_snapshot_v1(source, raw_bytes_out=raw).node_count == 1
    assert raw == [source.read_bytes()]
    link = tmp_path / "link.json"
    link.symlink_to(source)
    with pytest.raises(adapter.NexusAdapterError):
        adapter.read_snapshot_v1(link)


def test_inventory_is_the_only_legacy_unversioned_boundary():
    adapter = production("nexus_adapter")
    for path in sorted((SCRIPTS / "fixtures" / "safe_archiving").glob("demo*.snapshot.json")):
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        assert adapter.parse_inventory_snapshot(value).node_count == len(value["nodes_export"]["nodes"])
    legacy = snapshot()
    legacy.pop("snapshot_schema_version")
    assert adapter.parse_inventory_snapshot(legacy).snapshot_schema_version is None
    assert adapter.parse_inventory_snapshot(snapshot()).snapshot_schema_version == 1
    assert_code(adapter, "unsupported_snapshot_schema", lambda: adapter.parse_snapshot_v1(legacy))
    assert_code(adapter, "unsupported_snapshot_schema", lambda: adapter.parse_inventory_snapshot(
        {**legacy, "snapshot_schema_version": 2}))
    duplicate = snapshot(nodes=[{"id": "x"}, {"id": "x"}])
    assert_code(adapter, "duplicate_node_ids", lambda: adapter.parse_inventory_snapshot(duplicate))


@pytest.mark.parametrize("value", [
    {"nodes": []}, {"archive": [], "nodes": []}, {"archive": {}, "nodes": {}},
    {"archive": {}, "nodes": [{"id": "x"}, {"id": "x"}]},
    {"archive": {}, "nodes": [{"id": 1}]},
])
def test_archive_export_strict_envelope_and_unique_string_ids(value):
    adapter = production("nexus_adapter")
    assert_code(adapter, "invalid_archive_export", lambda: adapter.parse_archive_export(value))


def test_archive_export_accepts_bom_and_preserves_archive(tmp_path):
    adapter = production("nexus_adapter")
    value = {"archive": {"exported_at": "2026-12-11T12:00:00Z", "root_ids": ["r"]},
             "nodes": [{"id": "r", "name": "Root", "parent_id": None}]}
    path = tmp_path / "archive.json"
    path.write_text("\ufeff" + json.dumps(value), encoding="utf-8")
    parsed = adapter.read_archive_export(path)
    assert parsed.archive == value["archive"] and parsed.nodes == value["nodes"]
    assert parsed.node_count == 1 and parsed.source_path == path


def test_path_translation_and_runtime_discovery_never_read_token(tmp_path, monkeypatch):
    adapter = production("nexus_adapter")
    workflowy_endpoint = production("workflowy_endpoint")
    assert adapter.windows_to_wsl(r"C:\tmp\w7\snapshot.json") == Path("/mnt/c/tmp/w7/snapshot.json")
    assert adapter.windows_to_wsl(tmp_path / "snapshot.json") == tmp_path / "snapshot.json"
    token = tmp_path / "daemon" / "bearer_token"
    token.parent.mkdir()
    token.write_text("This token must never be read.", encoding="utf-8")
    pointers = tmp_path / "workflowy_pointers.toml"
    pointers.write_text(f"[nexus]\nstate_dir = {json.dumps(str(token.parent))}\n", encoding="utf-8")
    orig_read_text = Path.read_text
    orig_read_bytes = Path.read_bytes

    def no_token_read_text(path, *args, **kwargs):
        assert path != token, "runtime discovery reads declared pointers, never credentials"
        return orig_read_text(path, *args, **kwargs)

    def no_token_read_bytes(path, *args, **kwargs):
        assert path != token, "runtime discovery reads declared pointers, never credentials"
        return orig_read_bytes(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", no_token_read_text)
    monkeypatch.setattr(Path, "read_bytes", no_token_read_bytes)

    assert "candidates" not in inspect.signature(adapter.runtime_path).parameters
    with pytest.raises(TypeError):
        adapter.runtime_path(candidates=[tmp_path / "absent", token])
    assert adapter.runtime_path(pointers_path=pointers) == token.parent

    with pytest.raises(workflowy_endpoint.WorkflowyEndpointError) as missing_exc:
        adapter.runtime_path(pointers_path=tmp_path / "absent.toml")
    assert missing_exc.value.code == "workflowy_pointers_unreadable"

    undeclared = tmp_path / "undeclared.toml"
    undeclared.write_text("[standing_agents]\n", encoding="utf-8")
    with pytest.raises(workflowy_endpoint.WorkflowyEndpointError) as undeclared_exc:
        adapter.runtime_path(pointers_path=undeclared)
    assert undeclared_exc.value.code == "workflowy_state_dir_not_declared"


def test_pid_liveness_reexports_and_real_witness_zombie_rule(tmp_path, monkeypatch):
    probes = production("adapters.os_probes")
    from engine.state import process as state_process
    import proc_witness
    assert probes.capture_witness is state_process.capture_witness
    monkeypatch.setattr(proc_witness, "PROC", tmp_path)
    monkeypatch.setattr(state_process, "PROC", tmp_path, raising=False)
    folder = tmp_path / "4242"
    folder.mkdir()
    for state, expected in (("S", True), ("Z", False), ("X", False)):
        fields = [state] + ["0"] * 18 + ["123"] + ["0"] * 5
        (folder / "stat").write_text("4242 (worker (with spaces)) " + " ".join(fields))
        assert probes.pid_is_alive(4242) is expected
    assert probes.pid_is_alive(4243) is False


def test_fd_scan_exact_descendant_and_permission_coverage(tmp_path, monkeypatch):
    probes = production("adapters.os_probes")
    proc = tmp_path / "proc"
    root = tmp_path / "data"
    root.mkdir()
    for pid, target in ((11, root), (12, root / "child"), (13, tmp_path / "data-other")):
        folder = proc / str(pid)
        (folder / "fd").mkdir(parents=True)
        (folder / "comm").write_text(f"worker {pid}\n")
        (folder / "fd" / "3").symlink_to(target)
    hidden = proc / "14" / "fd"
    hidden.mkdir(parents=True)
    scandir, iterdir = os.scandir, Path.iterdir

    def denied_scandir(path):
        if Path(path) == hidden:
            raise PermissionError("synthetic hidden fd directory")
        return scandir(path)

    def denied_iterdir(path):
        if path == hidden:
            raise PermissionError("synthetic hidden fd directory")
        return iterdir(path)

    monkeypatch.setattr(os, "scandir", denied_scandir)
    monkeypatch.setattr(Path, "iterdir", denied_iterdir)
    exact = probes.scan_proc_fds([root], proc_root=proc, include_comm=True)
    assert exact.pids == (11,) and exact.hidden_count == 1
    assert exact.holders[0].pid == 11 and exact.holders[0].comm == "worker 11"
    descendants = probes.scan_proc_fds([root], proc_root=proc, match_descendants=True, exclude_pid=11)
    assert descendants.pids == (12,) and descendants.hidden_count == 1


def test_singleton_locks_live_stale_foreign_and_socket(tmp_path, monkeypatch):
    probes = production("adapters.os_probes")
    monkeypatch.setattr(probes, "pid_is_alive", lambda pid: pid == 11)
    for name, target in (("live", "test-host-11"), ("stale", "test-host-12"), ("foreign", "other-host-11")):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "SingletonLock").symlink_to(target)
    (tmp_path / "live" / "SingletonSocket").symlink_to(tmp_path / "absent-socket")
    rows = probes.find_singleton_locks(str(tmp_path), hostname="test-host")
    mapped = {row.name: row.to_dict() for row in rows}
    assert len(mapped) == 3
    assert mapped["live/SingletonLock"]["pid_alive"] is True
    assert mapped["live/SingletonLock"]["socket_present"] is True
    assert mapped["stale/SingletonLock"]["pid_alive"] is False
    assert mapped["foreign/SingletonLock"]["host_match"] is False
    assert mapped["foreign/SingletonLock"]["pid_alive"] is False


def test_inode_locks_and_process_rss_use_supplied_os_fixture(tmp_path):
    probes = production("adapters.os_probes")
    target = tmp_path / "locked.db"
    target.write_bytes(b"db")
    st = target.stat()
    locks = tmp_path / "locks"
    locks.write_text(f"1: POSIX ADVISORY WRITE 42 {os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino} 0 EOF\n")
    assert probes.lock_held(target, proc_locks_path=locks) is True
    locks.write_text("")
    assert probes.lock_held(target, proc_locks_path=locks) is False
    proc = tmp_path / "proc" / "42"
    proc.mkdir(parents=True)
    (proc / "exe").symlink_to("/usr/bin/python3")
    (proc / "cmdline").write_bytes(b"python3\0fixture.py\0")
    (proc / "statm").write_text("100 7 0 0 0 0 0\n")
    (proc / "comm").write_text("fixture worker\n")
    [sample] = probes.list_processes(proc_root=proc.parent)
    assert (sample.pid, sample.exe, sample.argv, sample.comm) == (
        42, "/usr/bin/python3", ("python3", "fixture.py"), "fixture worker")
    assert sample.rss == 7 * os.sysconf("SC_PAGE_SIZE")


def _stat_with_uid(st: os.stat_result, uid: int) -> os.stat_result:
    values = list(st)
    values[4] = uid
    return os.stat_result(values)


def _write_proc_entry(
    proc_root: Path,
    pid: int,
    *,
    exe: str = "/usr/bin/python3",
    cmdline: bytes = b"python3\0fixture.py\0",
    statm: str = "100 7 0 0 0 0 0\n",
    comm: str = "fixture worker\n",
) -> Path:
    entry = proc_root / str(pid)
    entry.mkdir(parents=True)
    (entry / "exe").symlink_to(exe)
    (entry / "cmdline").write_bytes(cmdline)
    (entry / "statm").write_text(statm, encoding="utf-8")
    (entry / "comm").write_text(comm, encoding="utf-8")
    return entry


def test_list_processes_skips_other_uid_permission_denied_and_samples_own_user(tmp_path, monkeypatch):
    probes = production("adapters.os_probes")
    proc = tmp_path / "proc"
    other = proc / "1"
    other.mkdir(parents=True)
    (other / "exe").symlink_to("/sbin/init")
    _write_proc_entry(proc, 42)
    other_uid = 0 if os.geteuid() != 0 else os.geteuid() + 1
    real_lstat = os.lstat

    def fake_lstat(path, *args, **kwargs):
        st = real_lstat(path, *args, **kwargs)
        if Path(path) == other:
            return _stat_with_uid(st, other_uid)
        return st

    monkeypatch.setattr(os, "lstat", fake_lstat)
    other.chmod(0o000)
    try:
        if os.geteuid() != 0:
            with pytest.raises(PermissionError):
                os.readlink(other / "exe")
        [sample] = probes.list_processes(proc_root=proc)
    finally:
        other.chmod(0o700)
    assert (sample.pid, sample.exe, sample.argv, sample.comm) == (
        42, "/usr/bin/python3", ("python3", "fixture.py"), "fixture worker")
    assert sample.rss == 7 * os.sysconf("SC_PAGE_SIZE")


@pytest.mark.parametrize("field, filename", [
    ("exe", "exe"), ("argv", "cmdline"), ("rss", "statm"), ("comm", "comm"),
])
@pytest.mark.parametrize("error_number", [13, 1], ids=["EACCES", "EPERM"])
def test_list_processes_keeps_denied_own_user_field_local(
    tmp_path, monkeypatch, field, filename, error_number
):
    """EACCES and EPERM preserve the other observations and the next process."""
    probes = production("adapters.os_probes")
    proc = tmp_path / "proc"
    unreadable = _write_proc_entry(proc, 2)
    _write_proc_entry(proc, 42)
    denied = unreadable / filename
    error = PermissionError(error_number, "fixture field denied", str(denied))
    real_readlink, real_read_bytes, real_read_text = os.readlink, Path.read_bytes, Path.read_text

    def readlink(path, *args, **kwargs):
        if Path(path) == denied:
            raise error
        return real_readlink(path, *args, **kwargs)

    def read_bytes(path, *args, **kwargs):
        if path == denied:
            raise error
        return real_read_bytes(path, *args, **kwargs)

    def read_text(path, *args, **kwargs):
        if path == denied:
            raise error
        return real_read_text(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", readlink)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(Path, "read_text", read_text)
    samples = {sample.pid: sample for sample in probes.list_processes(proc_root=proc)}
    assert set(samples) == {2, 42}
    expected = {"exe": "/usr/bin/python3", "argv": ("python3", "fixture.py"),
                "rss": 7 * os.sysconf("SC_PAGE_SIZE"), "comm": "fixture worker"}
    assert {name: getattr(samples[42], name) for name in expected} == expected
    assert samples[42].field_errors == {}
    expected[field] = None
    assert {name: getattr(samples[2], name) for name in expected} == expected
    assert set(samples[2].field_errors) == {field}
    assert str(error) in samples[2].field_errors[field]


def test_list_processes_missing_comm_stays_unknown_without_executable_basename(tmp_path):
    probes = production("adapters.os_probes")
    proc = tmp_path / "proc"
    entry = _write_proc_entry(proc, 42)
    (entry / "comm").unlink()
    [sample] = probes.list_processes(proc_root=proc)
    assert sample.pid == 42 and sample.exe == "/usr/bin/python3"
    assert sample.argv == ("python3", "fixture.py") and sample.rss == 7 * os.sysconf("SC_PAGE_SIZE")
    assert sample.comm is None
    assert set(sample.field_errors) == {"comm"}
    assert "FileNotFoundError" in sample.field_errors["comm"]
    assert str(entry / "comm") in sample.field_errors["comm"]


def test_list_processes_preserves_observed_empty_fields_and_zero_rss(tmp_path):
    probes = production("adapters.os_probes")
    proc = tmp_path / "proc"
    _write_proc_entry(proc, 42, cmdline=b"", statm="100 0 0 0 0 0 0\n", comm="")
    [sample] = probes.list_processes(proc_root=proc)
    assert sample.argv == () and sample.comm == "" and sample.rss == 0
    assert sample.field_errors == {}


def test_list_processes_fails_closed_on_unreadable_proc_root(tmp_path, monkeypatch):
    probes = production("adapters.os_probes")
    proc = tmp_path / "proc"
    real_iterdir = Path.iterdir

    def iterdir(path):
        if path == proc:
            raise PermissionError(13, "fixture proc root denied", str(path))
        return real_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    with pytest.raises(probes.OsProbeUnknown, match="cannot list"):
        probes.list_processes(proc_root=proc)


@pytest.mark.parametrize("filename", ["exe", "cmdline", "statm", "comm"])
def test_list_processes_unexpected_field_os_error_still_fails_closed(tmp_path, monkeypatch, filename):
    probes = production("adapters.os_probes")
    proc = tmp_path / "proc"
    entry = _write_proc_entry(proc, 42)
    failed = entry / filename
    real_readlink, real_read_bytes, real_read_text = os.readlink, Path.read_bytes, Path.read_text

    def readlink(path, *args, **kwargs):
        if Path(path) == failed:
            raise OSError(5, "fixture I/O error", str(path))
        return real_readlink(path, *args, **kwargs)

    def read_bytes(path, *args, **kwargs):
        if path == failed:
            raise OSError(5, "fixture I/O error", str(path))
        return real_read_bytes(path, *args, **kwargs)

    def read_text(path, *args, **kwargs):
        if path == failed:
            raise OSError(5, "fixture I/O error", str(path))
        return real_read_text(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", readlink)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(Path, "read_text", read_text)
    with pytest.raises(probes.OsProbeUnknown, match="fixture I/O error"):
        probes.list_processes(proc_root=proc)


def test_list_processes_fails_closed_on_malformed_own_user_statm(tmp_path, monkeypatch):
    probes = production("adapters.os_probes")
    for label, bad_statm in (("empty", ""), ("nonint", "100 nope 0 0 0 0 0\n")):
        proc_bad = tmp_path / f"proc_{label}"
        _write_proc_entry(proc_bad, 3, statm=bad_statm)
        _write_proc_entry(proc_bad, 42)
        with pytest.raises(probes.OsProbeUnknown, match="not known"):
            probes.list_processes(proc_root=proc_bad)

    proc_other = tmp_path / "proc_other"
    other = _write_proc_entry(proc_other, 4, statm="not-a-number")
    _write_proc_entry(proc_other, 42, statm="100 9 0 0 0 0 0\n", comm="ok\n")
    other_uid = 0 if os.geteuid() != 0 else os.geteuid() + 1
    real_lstat = os.lstat

    def fake_lstat(path, *args, **kwargs):
        st = real_lstat(path, *args, **kwargs)
        if Path(path) == other:
            return _stat_with_uid(st, other_uid)
        return st

    monkeypatch.setattr(os, "lstat", fake_lstat)
    [sample] = probes.list_processes(proc_root=proc_other)
    assert sample.pid == 42 and sample.rss == 9 * os.sysconf("SC_PAGE_SIZE")


def test_list_processes_fails_closed_on_unreadable_entry_lstat_and_skips_exited(tmp_path, monkeypatch):
    probes = production("adapters.os_probes")
    proc_denied = tmp_path / "proc_denied"
    denied = _write_proc_entry(proc_denied, 5)
    _write_proc_entry(proc_denied, 42)
    real_lstat = os.lstat

    def deny_lstat(path, *args, **kwargs):
        if Path(path) == denied:
            raise PermissionError(13, "lstat denied", str(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", deny_lstat)
    with pytest.raises(probes.OsProbeUnknown, match="not known"):
        probes.list_processes(proc_root=proc_denied)

    proc_exited = tmp_path / "proc_exited"
    gone_enoent = _write_proc_entry(proc_exited, 6)
    gone_esrch = _write_proc_entry(proc_exited, 7)
    zombie = proc_exited / "8"
    zombie.mkdir(parents=True)  # own-user directory with no exe symlink -> ENOENT on readlink(exe)
    _write_proc_entry(proc_exited, 42, statm="100 11 0 0 0 0 0\n", comm="alive\n")

    def race_lstat(path, *args, **kwargs):
        target = Path(path)
        if target == gone_enoent:
            raise FileNotFoundError(2, "gone", str(path))
        if target == gone_esrch:
            raise ProcessLookupError(3, "exited", str(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", race_lstat)
    [sample] = probes.list_processes(proc_root=proc_exited)
    assert sample.pid == 42 and sample.rss == 11 * os.sysconf("SC_PAGE_SIZE") and sample.comm == "alive"


def test_delete_guard_declarations_preserve_prior_config_and_drive_policy(tmp_path, monkeypatch):
    from claude_headless import delete_guard
    current = json.loads((SCRIPTS.parent / "config" / "delete-guard.json").read_text())
    for key, value in GUARD_PATHS.items():
        assert current.get(key) == value
    # Live mode lives in engine.sqlite3 operations.delete_guard_mode (config/delete-guard.json holds static paths only).
    for retired_key in ("mode", "reviewer", "log_max_bytes", "review_timeout_seconds"):
        assert retired_key not in current
    custom = copy.deepcopy(current)
    custom.update(GUARD_PATHS)
    custom["protected_home_rel"] = ["", ".custom-protected"]
    custom["dangerous_abs"] = ["/custom-system"]
    path = tmp_path / "delete-guard.json"
    path.write_text(json.dumps(custom))
    module = importlib.reload(delete_guard)
    monkeypatch.setattr(module, "CONFIG_PATH", path)
    env = module.Env(home=str(tmp_path / "home"))
    assert module.danger_hit(env.home + "/.custom-protected", env)
    assert module.danger_hit("/custom-system", env)
    assert not module.danger_hit(env.home + "/.config", env), "there must not be a second hardcoded path list"
    assert not module.danger_hit(env.home + "/.custom-protected/child", env)


@pytest.mark.parametrize("fault", ["missing", "unreadable", "missing required lists"])
def test_delete_guard_fails_closed_on_missing_or_unreadable_path_declarations(tmp_path, monkeypatch, fault):
    from claude_headless import delete_guard
    module = importlib.reload(delete_guard)
    path = tmp_path / "delete-guard.json"
    if fault == "unreadable":
        path.mkdir()  # Existing, but unreadable as a file through either open or read_text.
    elif fault == "missing required lists":
        path.write_text(json.dumps({"mode": "enforce"}))
    monkeypatch.setattr(module, "CONFIG_PATH", path)
    env = module.Env(home=str(tmp_path / "home"))
    try:
        refusal = module.judge("rm -rf /tmp/w7-config-proof", "/tmp", env)
    except (ValueError, OSError, RuntimeError):
        return
    assert refusal is not None, "bad shared declarations must never admit an otherwise allowed delete"
