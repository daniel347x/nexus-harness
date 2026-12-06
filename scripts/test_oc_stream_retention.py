"""Private lifecycle/native-file fixtures; never restart or inspect a live service."""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))
from stream_observation import ObservationStore
from test_oc_stream_observation import exchange, frame, native, native_file

DAY = 24 * 3600_000
NOW = 1_796_601_600_000  # 2026-12-07T00:00:00Z; evidence night is older than seven days
NIGHT = 1_793_865_600_000  # 2026-11-05T08:00:00Z


def finished_epoch(store, *, at=NOW - 20 * DAY, pid=12345, retired=True, epoch=None, generation=None):
    epoch, generation = epoch or str(uuid.uuid4()), generation or str(uuid.uuid4())
    facts = [{"type": "observation.generation.started", "pid": pid, "observed_at_ms": at, "observation_seq": 1}]
    if retired:
        facts.append({"type": "observation.generation.retired", "pid": pid, "observed_at_ms": at + 1, "observation_seq": 2})
    path, _ = native_file(store, epoch, generation, facts)
    os.utime(path, ns=(int(at * 1_000_000), int(at * 1_000_000)))
    return path


def checkpoint(store):
    store._tail_native(); store._reduce(); store._persist()
    return store.persist_path.read_bytes()


def collector(store, **kwargs):
    return ObservationStore(store.state_dir, native_root=store.native_root, clock=store.clock).collect_before_restart(**kwargs)


def test_only_old_finished_checkpointed_epochs_collected_without_losing_unresolved_facts(tmp_path):
    store = ObservationStore(tmp_path / "proxy", native_root=tmp_path / "native", clock=lambda: NOW)
    old = exchange(store, at=NOW - 25 * DAY, data=frame("response.output_item.added", item={
        "type": "function_call", "id": "fc_unresolved", "call_id": "call_unresolved"}))
    eligible = finished_epoch(store, epoch=old.base["native_epoch"], generation=old.base["plugin_generation"], retired=False)
    native_file(store, old.base["native_epoch"], old.base["plugin_generation"], [
        {**native(old, "step.started", 1), "observation_seq": 2},
        {**native(old, "tool.input.started", 2, provider_call_id="call_unresolved"), "observation_seq": 3}], append=True)
    os.utime(eligible, ns=((NOW - 20 * DAY) * 1_000_000,) * 2)
    recent = finished_epoch(store, at=NOW - DAY)
    live = finished_epoch(store, pid=12346)  # even a retired generation does not finish its process epoch
    unknown = finished_epoch(store, pid=12347)
    night = finished_epoch(store, at=NIGHT)
    mixed_old = finished_epoch(store)
    mixed_live = finished_epoch(store, pid=12346, epoch=mixed_old.parent.name)
    recent_generation = finished_epoch(store, at=NOW - DAY, epoch=mixed_old.parent.name)
    saved = checkpoint(store)
    assert store.snapshot()["streams"][0]["unresolved"] and store.snapshot()["streams"][0]["native_step"]
    before = {p: p.read_bytes() for p in (recent, live, unknown, night, mixed_old, mixed_live, recent_generation)}
    result = collector(store, process_alive=lambda pid: {12346: True, 12347: None}.get(pid, False))
    assert result["deleted_epochs"] == 1 and result["deleted_files"] == 1 and not eligible.parent.exists()
    assert result["warnings"] == ["native_retention_native_identity_unavailable"]
    assert all(path.read_bytes() == data for path, data in before.items())
    assert store.persist_path.read_bytes() == saved, "retention must never rewrite/drop unresolved relay history"
    restarted = ObservationStore(store.state_dir, native_root=store.native_root, clock=store.clock)
    restarted._load(); restarted._tail_native(); restarted._reduce(); restarted._persist()
    retained = restarted.snapshot()["streams"][0]
    assert retained["exchange_id"] == old.base["exchange_id"] and retained["unresolved"]
    assert retained["native_step"] and retained["provider_phase"] == "unknown"
    assert "native_evidence_unavailable" in retained["coverage"] and "proxy_restart" in retained["coverage"]
    # A later exact session execution end still resolves, but never donates a native phase/binding.
    restarted.native_fact({**native(old, "execution.succeeded", 9), "native_epoch": str(uuid.uuid4()), "created": NOW + 1})
    restarted._reduce(); restarted._persist()
    assert restarted.snapshot()["streams"] == []


@pytest.mark.parametrize("checkpoint_fault", ["absent", "corrupt", "legacy", "appended", "partial"])
def test_uncheckpointed_or_changed_native_bytes_are_kept(tmp_path, checkpoint_fault):
    store = ObservationStore(tmp_path / "proxy", native_root=tmp_path / "native", clock=lambda: NOW)
    path = finished_epoch(store)
    checkpoint(store)
    if checkpoint_fault == "absent":
        store.persist_path.unlink()
    elif checkpoint_fault == "corrupt":
        store.persist_path.write_text("{truncated")
    elif checkpoint_fault == "legacy":
        data = json.loads(store.persist_path.read_text())
        data["native_checkpoint"]["version"] = 1
        data["native_checkpoint"]["coverage"] = []
        store.persist_path.write_text(json.dumps(data))
    else:
        with path.open("ab") as file:
            file.write(b'{"schema":2}\n' if checkpoint_fault == "appended" else b'{"schema":2')
        os.utime(path, ns=((NOW - 19 * DAY) * 1_000_000,) * 2)
    before = path.read_bytes()
    result = collector(store, process_alive=lambda _: False)
    assert result["deleted_epochs"] == 0 and path.read_bytes() == before
    assert result["warnings"] == ["native_retention_checkpoint_incomplete"]


def test_reader_lease_and_legacy_pid_protect_old_or_draining_proxy_store(tmp_path, monkeypatch):
    store = ObservationStore(tmp_path / "proxy", native_root=tmp_path / "native", clock=lambda: NOW)
    path = finished_epoch(store)
    checkpoint(store)
    entered, release = threading.Event(), threading.Event()
    reader = ObservationStore(store.state_dir, native_root=store.native_root, clock=store.clock)
    def hold_tick():
        entered.set()
        assert release.wait(5)
    monkeypatch.setattr(reader, "_tail_native", hold_tick)
    reader.start()
    try:
        assert entered.wait(5), "the actual _run worker has acquired its shared native reader lease"
        result = collector(store, process_alive=lambda _: False)
        assert result["active_reader"] and not result["warnings"] and path.exists()
    finally:
        reader.stop(); release.set(); reader.worker.join(5)
    assert not reader.worker.is_alive()
    # U1 has no reader lease: the lifecycle's old proxy.pid remains authoritative
    # until after collection, even if warm handoff has begun.
    (store.state_dir / "proxy.pid").write_text("12346\n")
    result = collector(store, process_alive=lambda pid: pid == 12346)
    assert result["active_reader"] and path.exists() and result["warnings"] == []
    result = collector(store, process_alive=lambda _: False)
    assert result["deleted_epochs"] == 1 and not path.exists()


def test_collector_holds_exclusive_lease_and_detects_a_late_append(tmp_path):
    store = ObservationStore(tmp_path / "proxy", native_root=tmp_path / "native", clock=lambda: NOW)
    path = finished_epoch(store)
    checkpoint(store)
    checked = []
    def owner_finished(pid):
        if pid != 12345:
            return False  # separate snapshot-writer ownership census from the native writer interleaving
        checked.append(pid)
        # A second store cannot enter native reads while the collector decides.
        with (store.native_root / ".observation-readers.lock").open("a+b") as lease:
            with pytest.raises(BlockingIOError):
                fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
        with path.open("ab") as file:
            file.write(b'late-complete-scalar-line\n')
        os.utime(path, ns=((NOW - 19 * DAY) * 1_000_000,) * 2)
        return False
    result = collector(store, process_alive=owner_finished)
    assert checked == [12345] and path.exists() and not result["deleted_epochs"]
    assert result["warnings"] == ["native_retention_epoch_changed"]


def test_evidence_epoch_spanning_night_is_pinned_even_after_it_is_old_and_finished(tmp_path):
    store = ObservationStore(tmp_path / "proxy", native_root=tmp_path / "native", clock=lambda: NOW)
    first = finished_epoch(store, at=NIGHT - DAY)
    last = finished_epoch(store, at=NIGHT + 3 * DAY, epoch=first.parent.name)
    checkpoint(store)
    result = collector(store, process_alive=lambda _: False)
    assert first.exists() and last.exists() and result["deleted_epochs"] == 0 and not result["warnings"]


@pytest.mark.parametrize("route,path", [("openrouter", "/openrouter/v1/responses"), ("openai", "/openai/v1/chat/completions")])
def test_legacy_outside_route_row_is_not_a_native_collection_need(tmp_path, route, path):
    """Expected-green F2 control: reuse the reducer's native-coverage predicate.

    Legacy snapshots can contain unrelated route rows. They must not turn this
    newly added current-need check into permanent retention of all native bytes.
    """
    store = ObservationStore(tmp_path / "proxy", native_root=tmp_path / "native", clock=lambda: NOW)
    witness = exchange(store, route=route, path=path, at=NOW - 25 * DAY)
    raw = finished_epoch(store)
    checkpoint(store)
    legacy = {"schema": 2, "streams": [{**store.snapshot()["streams"][0], "unresolved": True, "resolved_by": None}]}
    store.legacy_path.write_text(json.dumps(legacy))
    before = store.legacy_path.read_bytes()
    result = collector(store, process_alive=lambda _: False)
    assert result["deleted_epochs"] == 1 and result["warnings"] == [] and not raw.exists()
    assert store.legacy_path.read_bytes() == before
    fresh = ObservationStore(store.state_dir, native_root=store.native_root, clock=store.clock)
    try:
        fresh._load()
        assert fresh.snapshot()["streams"] == []
    finally:
        fresh.finish()


@pytest.mark.parametrize("fault", ["unknown_child", "symlink", "bad_owner", "unlink_error"])
def test_uncertain_epoch_is_explicit_without_touching_unresolved_checkpoint(tmp_path, monkeypatch, fault):
    store = ObservationStore(tmp_path / "proxy", native_root=tmp_path / "native", clock=lambda: NOW)
    exchange(store, at=NOW - 25 * DAY, data=frame("response.completed"))
    path = finished_epoch(store)
    saved = checkpoint(store)
    if fault == "unknown_child":
        (path.parent / "not-a-generation").write_text("opaque fixture")
    elif fault == "symlink":
        target = tmp_path / "outside"
        target.write_bytes(path.read_bytes())
        path.unlink(); path.symlink_to(target)
    elif fault == "bad_owner":
        path.write_text('{"message":"SENTINEL_SECRET"}\n')
        os.utime(path, ns=((NOW - 20 * DAY) * 1_000_000,) * 2)
    else:
        original = Path.unlink
        def fail_unlink(path_, *args, **kwargs):
            if path_ == path:
                raise PermissionError("SENTINEL_SECRET")
            return original(path_, *args, **kwargs)
        monkeypatch.setattr(Path, "unlink", fail_unlink)
    result = collector(store, process_alive=lambda _: False)
    assert path.exists() and not result["deleted_epochs"]
    assert result["warnings"] == ["native_retention_epoch_unavailable"]
    assert "SENTINEL_SECRET" not in json.dumps(result) and store.persist_path.read_bytes() == saved


def test_lifecycle_collects_only_at_restart_boundary_and_normal_success_is_quiet(tmp_path):
    root = Path(__file__).resolve().parents[1]
    state = tmp_path / "state"
    store = ObservationStore(state / "opencode-payload-proxy", native_root=state / "opencode-companion/stream-native",
                             clock=lambda: NOW)
    # Exact owned throwaway identity, already reaped; never signal any process.
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=5)
    at = NOW - 20 * DAY  # Fixed outside the evidence night, unlike 20 days before the real clock.
    path = finished_epoch(store, at=at, pid=child.pid)
    checkpoint(store)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    order = tmp_path / "order"
    (bin_dir / "python3").write_text(
        '#!/bin/sh\n'
        'case "$*" in *stream_observation.py*) printf "collect\\n" >> "$U2_ORDER" ;; esac\n'
        'exec "$U2_PY" "$@"\n'
    )
    (bin_dir / "ss").write_text('#!/bin/sh\nexit 0\n')
    for file in bin_dir.iterdir():
        file.chmod(0o755)
    (bin_dir / "sitecustomize.py").write_text(f"import time\ntime.time = lambda: {NOW / 1000!r}\n")
    env = {"HOME": str(tmp_path / "home"), "XDG_STATE_HOME": str(state), "PYTHONPATH": str(bin_dir),
           "PYTHONDONTWRITEBYTECODE": "1",
           "OC_STREAM_NATIVE_ROOT": str(store.native_root), "OC_PROXY_URL": "http://127.0.0.1:1",
           "OC_PROXY_PORT": "29991",
           "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"], "U2_ORDER": str(order), "U2_PY": sys.executable}
    # Inject the clock and process launch; execute the actual lifecycle/retention owner in a bound layout.
    # No real listener/proxy, PID signal or live-port census can occur here.
    from test_published_source_fixture import write_bound_snapshot_manifest

    snap = tmp_path / "snap"
    code = snap / "proxy"
    code.mkdir(parents=True)
    write_bound_snapshot_manifest(snap)
    for name in ("stream_observation.py", "raw_argument_recorder.py"):
        (code / name).write_bytes((root / "proxy" / name).read_bytes())
    source = (root / "proxy/oc_payload_proxy.sh").read_text()
    source, count = re.subn(r"(?ms)^launch\(\) \{.*?^\}", lambda _: 'launch() {\n  printf "start\\n" >> "$U2_ORDER"\n  NEW=$$\n  return 0\n}', source)
    assert count == 1
    source, verify_count = re.subn(
        r"(?ms)^verify_restart_source\(\) \{.*?^\}",
        lambda _: 'verify_restart_source() {\n  printf "%s\\n" "${2:-}"\n  return 0\n}',
        source,
    )
    assert verify_count == 1
    shell = code / "oc_payload_proxy.sh"
    shell.write_text(source)
    status = subprocess.run(["/bin/bash", str(shell), "status"], env=env, capture_output=True, text=True, timeout=5)
    assert not order.exists() and path.exists() and "retention" not in status.stderr
    restarted = subprocess.run(["/bin/bash", str(shell), "restart"], env=env, capture_output=True, text=True, timeout=10)
    assert restarted.returncode == 0 and not path.exists(), restarted.stderr
    assert order.read_text().splitlines() == ["collect", "start"]
    assert restarted.stderr == "" and "native retention" not in restarted.stdout, "only the lifecycle's one path line, no collection success line"
    # Genuine eligibility uncertainty is one fixed-code line, never a refusal or
    # a leaked header/error/body, and still reaches the same lifecycle start.
    bad = finished_epoch(store, at=at, pid=child.pid)
    bad.write_text('{"message":"SENTINEL_SECRET"}\n')
    os.utime(bad, ns=(at * 1_000_000,) * 2)
    warned = subprocess.run(["/bin/bash", str(shell), "restart"], env=env, capture_output=True, text=True, timeout=10)
    assert warned.returncode == 0 and bad.exists() and order.read_text().splitlines() == ["collect", "start"] * 2
    assert "native_retention_epoch_unavailable" in warned.stderr and "observation only" in warned.stderr
    assert "SENTINEL_SECRET" not in warned.stderr
