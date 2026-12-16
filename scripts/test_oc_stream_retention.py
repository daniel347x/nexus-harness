"""Design §3.9.7 first-class disk retention proofs for stream-epochs/ and stream-native/ (private tmp_path only)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT / "proxy"), str(ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import oc_payload_proxy as proxy
import stream_observation as obs


def _write_config(tmp_path: Path, data: dict) -> Path:
    cfg = tmp_path / "oc_config.json"
    cfg.write_text(json.dumps(data), encoding="utf-8")
    return cfg


def _write_supervisor(state_dir: Path, invocation_id: str, workers: list[dict]) -> None:
    proxy.write_supervisor_record(
        state_dir,
        {
            "schema": 1,
            "invocation_id": invocation_id,
            "reload_seq": 0,
            "last_reload": None,
            "reloads": {},
            "workers": workers,
        },
    )


def _write_epoch_snapshot(
    state_dir: Path,
    epoch: str,
    *,
    created_at: str | None,
    pid: int,
    pid_start: int = 1000,
    boot_id: str = "boot-a",
    final: bool = True,
    streams: list[dict] | None = None,
    native_checkpoint: dict | None = None,
) -> Path:
    epoch_dir = state_dir / "stream-epochs"
    epoch_dir.mkdir(parents=True, exist_ok=True)
    payload: dict = {
        "schema": 2,
        "persistence": 3,
        "source": "proxy",
        "proxy_epoch": epoch,
        "writer": {
            "pid": pid,
            "pid_start": pid_start,
            "boot_id": boot_id,
            "witness": {"pid": pid, "pid_start": pid_start, "boot_id": boot_id},
            "state": "retired" if final else "observing",
        },
        "final": final,
        "streams": streams or [],
        "resolutions": [],
        "acknowledgements": [],
        "native_checkpoint": native_checkpoint or {"version": 3, "files": [], "events": [], "needs": [], "generations": []},
    }
    if created_at is not None:
        payload["created_at"] = created_at
    path = epoch_dir / f"{epoch}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _write_native_folder(
    native_root: Path,
    native_epoch: str,
    *,
    owner: dict | None,
    generation: str = "gen-1",
) -> Path:
    folder = native_root / native_epoch
    folder.mkdir(parents=True, exist_ok=True)
    if owner is not None:
        (folder / "owner.json").write_text(json.dumps(owner) + "\n", encoding="utf-8")
    (folder / f"{generation}.jsonl").write_text('{"schema":2,"type":"observation.generation.started"}\n', encoding="utf-8")
    return folder


# ------------------------------------------------------------------------------------ config fail-closed


def test_keep_closed_config_fails_closed_zero_default_zero_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing or invalid keep_closed keys refuse loudly by name with zero code default or ambient env override."""
    monkeypatch.setenv("STREAM_EPOCHS_KEEP_CLOSED", "5")
    monkeypatch.setenv("STREAM_NATIVE_KEEP_CLOSED", "5")

    missing = tmp_path / "absent.json"
    for key in (obs.STREAM_EPOCHS_KEEP_CLOSED_KEY, obs.STREAM_NATIVE_KEEP_CLOSED_KEY):
        with pytest.raises(obs.RetentionConfigError) as err:
            obs.read_keep_closed_config(key, config_path=missing)
        assert err.value.code == "config_file_missing"

    cfg = _write_config(tmp_path, {})
    with pytest.raises(obs.RetentionConfigError) as err_e:
        obs.prune_closed_epochs(tmp_path / "state", config_path=cfg, current_invocation_id="inv-1")
    assert err_e.value.code == "config_key_missing"

    with pytest.raises(obs.RetentionConfigError) as err_n:
        obs.prune_closed_native_epochs(tmp_path / "state", tmp_path / "native", config_path=cfg, current_invocation_id="inv-1")
    assert err_n.value.code == "config_key_missing"

    for bad in (-1, True, False, "2", 1.5, None):
        bad_cfg = _write_config(tmp_path, {obs.STREAM_EPOCHS_KEEP_CLOSED_KEY: bad, obs.STREAM_NATIVE_KEEP_CLOSED_KEY: bad})
        for key in (obs.STREAM_EPOCHS_KEEP_CLOSED_KEY, obs.STREAM_NATIVE_KEEP_CLOSED_KEY):
            with pytest.raises(obs.RetentionConfigError) as err_inv:
                obs.read_keep_closed_config(key, config_path=bad_cfg)
            assert err_inv.value.code == "config_key_invalid"

    zero_cfg = _write_config(tmp_path, {obs.STREAM_EPOCHS_KEEP_CLOSED_KEY: 0, obs.STREAM_NATIVE_KEEP_CLOSED_KEY: 0})
    assert obs.read_keep_closed_config(obs.STREAM_EPOCHS_KEEP_CLOSED_KEY, config_path=zero_cfg) == 0
    assert obs.read_keep_closed_config(obs.STREAM_NATIVE_KEEP_CLOSED_KEY, config_path=zero_cfg) == 0


# ------------------------------------------------------------------------------------ stream-epochs/


def test_prune_closed_epochs_protects_live_and_orders_by_created_at_never_mtime(tmp_path: Path) -> None:
    """prune_closed_epochs protects active/non-gone/invalid snapshots and orders closed gone epochs strictly by created_at."""
    state_dir = tmp_path / "state"
    cfg = _write_config(tmp_path, {obs.STREAM_EPOCHS_KEEP_CLOSED_KEY: 1})

    _write_supervisor(
        state_dir,
        "inv-cur",
        workers=[{
            "epoch": "e-active",
            "witness": {"pid": 100, "pid_start": 1000, "boot_id": "boot-a"},
            "state": "accepting",
        }],
    )
    p_active = _write_epoch_snapshot(state_dir, "e-active", created_at="2026-12-10T00:00:00.000000Z", pid=100, final=False)
    p_alive = _write_epoch_snapshot(state_dir, "e-alive", created_at="2026-12-10T01:00:00.000000Z", pid=101)
    p_unknown = _write_epoch_snapshot(state_dir, "e-unknown", created_at="2026-12-10T02:00:00.000000Z", pid=102)
    p_no_ts = _write_epoch_snapshot(state_dir, "e-no-ts", created_at=None, pid=103)
    p_corrupt = state_dir / "stream-epochs" / "e-corrupt.json"
    p_corrupt.write_text("{truncated", encoding="utf-8")

    # Three closed gone epochs: deliberately invert filesystem mtime vs recorded created_at!
    p_old = _write_epoch_snapshot(state_dir, "e-closed-old", created_at="2026-12-11T00:00:00.000000Z", pid=201)
    p_mid = _write_epoch_snapshot(state_dir, "e-closed-mid", created_at="2026-12-12T00:00:00.000000Z", pid=202)
    p_new = _write_epoch_snapshot(state_dir, "e-closed-new", created_at="2026-12-13T00:00:00.000000Z", pid=203)
    os.utime(p_old, (2_000_000_000, 2_000_000_000))  # newest filesystem mtime, oldest created_at -> MUST be deleted!
    os.utime(p_new, (1_500_000_000, 1_500_000_000))  # oldest filesystem mtime, newest created_at -> MUST be kept!

    states = {100: "alive", 101: "alive", 102: "not known", 103: "gone", 201: "gone", 202: "gone", 203: "gone"}
    reader = lambda pid, _start, _boot: states[pid]

    # Wrong invocation_id holds EVERYTHING untouched.
    held = obs.prune_closed_epochs(state_dir, config_path=cfg, current_invocation_id="inv-other", process_reader=reader)
    assert held["status"] == "held_record_not_current" and held["deleted"] == []
    assert all(p.exists() for p in (p_active, p_alive, p_unknown, p_no_ts, p_corrupt, p_old, p_mid, p_new))

    # Matching invocation_id deletes only e-closed-mid and e-closed-old, keeping e-closed-new and all protected/invalid files.
    res = obs.prune_closed_epochs(state_dir, config_path=cfg, current_invocation_id="inv-cur", process_reader=reader)
    assert res["status"] == "ok"
    assert res["kept_closed"] == ["e-closed-new"]
    assert set(res["deleted"]) == {"e-closed-mid", "e-closed-old"}
    assert set(res["kept_live"]) == {"e-active", "e-alive", "e-unknown"}
    assert set(res["held_invalid"]) == {"e-corrupt", "e-no-ts"}
    assert not p_old.exists() and not p_mid.exists()
    assert all(p.exists() for p in (p_active, p_alive, p_unknown, p_no_ts, p_corrupt, p_new))


# ------------------------------------------------------------------------------------ stream-native/


def test_prune_closed_native_epochs_owner_json_missing_alert_and_created_at_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """prune_closed_native_epochs enforces owner.json I-9 witness, alerts missing owner in status/stderr (no Mail), and ignores mtime."""
    state_dir = tmp_path / "state"
    native_root = tmp_path / "stream-native"
    cfg = _write_config(tmp_path, {obs.STREAM_NATIVE_KEEP_CLOSED_KEY: 1})

    _write_supervisor(
        state_dir,
        "inv-live",
        workers=[{
            "epoch": "e-worker-live",
            "witness": {"pid": 300, "pid_start": 3000, "boot_id": "boot-a"},
            "state": "accepting",
        }],
    )
    _write_epoch_snapshot(
        state_dir,
        "e-worker-live",
        created_at="2026-12-15T00:00:00.000000Z",
        pid=300,
        pid_start=3000,
        final=False,
        streams=[{"exchange_id": "e-worker-live:1", "proxy_attempt": 1, "native_epoch": "ne-referenced", "unresolved": True}],
        native_checkpoint={
            "version": 3,
            "files": [{"path": "ne-ckpt-file/gen-1.jsonl", "identity": [1, 2], "offset": 10, "seq": 1}],
            "events": [],
            "needs": [],
            "generations": [],
        },
    )

    f_missing = _write_native_folder(native_root, "ne-missing-owner", owner=None)
    f_bad_owner = _write_native_folder(
        native_root,
        "ne-bad-owner",
        owner={"schema": 1, "native_epoch": "wrong-epoch", "pid": 401, "pid_start": 10, "boot_id": "boot-a", "created_at": "2026-12-11T00:00:00Z"},
    )
    f_ref = _write_native_folder(
        native_root,
        "ne-referenced",
        owner={"schema": 1, "native_epoch": "ne-referenced", "pid": 402, "pid_start": 10, "boot_id": "boot-a", "created_at": "2026-12-10T00:00:00Z"},
    )
    f_ckpt = _write_native_folder(
        native_root,
        "ne-ckpt-file",
        owner={"schema": 1, "native_epoch": "ne-ckpt-file", "pid": 403, "pid_start": 10, "boot_id": "boot-a", "created_at": "2026-12-10T01:00:00Z"},
    )
    f_alive = _write_native_folder(
        native_root,
        "ne-alive",
        owner={"schema": 1, "native_epoch": "ne-alive", "pid": 404, "pid_start": 10, "boot_id": "boot-a", "created_at": "2026-12-10T02:00:00Z"},
    )
    f_unknown = _write_native_folder(
        native_root,
        "ne-unknown",
        owner={"schema": 1, "native_epoch": "ne-unknown", "pid": 405, "pid_start": 10, "boot_id": "boot-a", "created_at": "2026-12-10T03:00:00Z"},
    )
    # Three closed gone native folders with inverted mtimes vs created_at!
    f_old = _write_native_folder(
        native_root,
        "ne-closed-old",
        owner={"schema": 1, "native_epoch": "ne-closed-old", "pid": 501, "pid_start": 10, "boot_id": "boot-a", "created_at": "2026-12-11T00:00:00.000Z"},
    )
    f_mid = _write_native_folder(
        native_root,
        "ne-closed-mid",
        owner={"schema": 1, "native_epoch": "ne-closed-mid", "pid": 502, "pid_start": 10, "boot_id": "boot-a", "created_at": "2026-12-12T00:00:00.000Z"},
    )
    f_new = _write_native_folder(
        native_root,
        "ne-closed-new",
        owner={"schema": 1, "native_epoch": "ne-closed-new", "pid": 503, "pid_start": 10, "boot_id": "boot-a", "created_at": "2026-12-13T00:00:00.000Z"},
    )
    os.utime(f_old, (2_000_000_000, 2_000_000_000))
    os.utime(f_new, (1_500_000_000, 1_500_000_000))

    states = {
        300: "alive",
        401: "gone",
        402: "gone",
        403: "gone",
        404: "alive",
        405: "not known",
        501: "gone",
        502: "gone",
        503: "gone",
    }
    reader = lambda pid, _start, _boot: states[pid]
    observer = obs.ObservationStore(state_dir, native_root=native_root)

    # Uncertain live worker state holds deletions while STILL surfacing held_missing_owner!
    held_uncertain = obs.prune_closed_native_epochs(
        state_dir,
        native_root,
        config_path=cfg,
        current_invocation_id="inv-wrong",
        process_reader=reader,
        observation_store=observer,
    )
    assert held_uncertain["status"] == "held_live_state_uncertain"
    assert held_uncertain["deleted"] == []
    assert held_uncertain["held_missing_owner"] == ["ne-bad-owner", "ne-missing-owner"]
    assert held_uncertain["coverage"] == ["native_owner_missing"]
    assert all(p.exists() for p in (f_missing, f_bad_owner, f_ref, f_ckpt, f_alive, f_unknown, f_old, f_mid, f_new))

    # Current invocation prunes ONLY ne-closed-mid and ne-closed-old, keeps ne-closed-new + live/referenced/missing-owner.
    res = obs.prune_closed_native_epochs(
        state_dir,
        native_root,
        config_path=cfg,
        current_invocation_id="inv-live",
        process_reader=reader,
        observation_store=observer,
    )
    assert res["status"] == "ok"
    assert res["kept_closed"] == ["ne-closed-new"]
    assert set(res["deleted"]) == {"ne-closed-mid", "ne-closed-old"}
    assert set(res["kept_referenced"]) == {"ne-ckpt-file", "ne-referenced"}
    assert set(res["kept_live"]) == {"ne-alive", "ne-unknown"}
    assert res["held_missing_owner"] == ["ne-bad-owner", "ne-missing-owner"]
    assert res["coverage"] == ["native_owner_missing"]
    assert not f_old.exists() and not f_mid.exists()
    assert all(p.exists() for p in (f_missing, f_bad_owner, f_ref, f_ckpt, f_alive, f_unknown, f_new))

    # Stderr diagnostic + /_proxy/status visibility (zero Mail).
    stderr = capsys.readouterr().err
    assert "native_owner_missing" in stderr and "ne-missing-owner" in stderr
    status = proxy.status_payload(None, observer)
    assert status["held_missing_owner"] == ["ne-bad-owner", "ne-missing-owner"]
    assert "native_owner_missing" in status["observation"]["coverage"]
    observer.finish()


def test_prune_closed_native_epochs_holds_when_live_worker_snapshot_unavailable(tmp_path: Path) -> None:
    """If an alive supervisor worker's snapshot file is missing/unavailable, native deletion holds untouched."""
    state_dir = tmp_path / "state"
    native_root = tmp_path / "stream-native"
    cfg = _write_config(tmp_path, {obs.STREAM_NATIVE_KEEP_CLOSED_KEY: 0})

    _write_supervisor(
        state_dir,
        "inv-snap-miss",
        workers=[{
            "epoch": "e-missing-snap",
            "witness": {"pid": 600, "pid_start": 6000, "boot_id": "boot-a"},
            "state": "accepting",
        }],
    )
    f_closed = _write_native_folder(
        native_root,
        "ne-closed-1",
        owner={"schema": 1, "native_epoch": "ne-closed-1", "pid": 601, "pid_start": 10, "boot_id": "boot-a", "created_at": "2026-12-10T00:00:00Z"},
    )
    reader = lambda pid, _s, _b: "alive" if pid == 600 else "gone"
    res = obs.prune_closed_native_epochs(state_dir, native_root, config_path=cfg, current_invocation_id="inv-snap-miss", process_reader=reader)
    assert res["status"] == "held_live_state_uncertain" and res["deleted"] == []
    assert f_closed.exists()
