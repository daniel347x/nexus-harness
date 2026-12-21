"""Unit 4 4g tests for rebuilt scripts/oc_runon_alert.py (11-s11:20,83,108,180).

All tests run strictly offline against Store.open(tmp_path / ...), tmp_path receipt dirs,
real engine.identity attestation fixtures, and stubbed WorkflowyHTTP clients.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
from pathlib import Path
import re
import sys
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import oc_common  # noqa: E402
import oc_runon_alert as mod  # noqa: E402
from engine import identity  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "runon_alert.sqlite3", create=True)
    state_schema.ensure(store)
    # [ap:40QKKD] rev 5 §2.2: Room.session reads purges.
    purge_schema.ensure(store)
    return store


def _seed_session(store: Store, sid: str) -> dict[str, str]:
    secret = f"secret-{sid}"
    bhash = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    with store.write("state") as tx:
        # [ap:40QKKD] rev 5 §2.1: live_state='running' replaces retired close_requested_at IS NULL.
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                generation, boot_id, binding_sha256, run_dir,
                seat, seat_number, holds_seat, covered_seq,
                started_at, live_state, program_kind, close_on_done
            ) VALUES (?, 'claude', NULL, NULL, NULL, 'worker', 1, 'boot-1', ?, '/tmp/r',
                      NULL, NULL, 0, 0, 1000.0, 'running', 'freestanding', 0)""",
            (sid, bhash),
        )
    return {
        "CC_CONTEXT_EXECUTION_ID": sid,
        "CC_CONTEXT_GENERATION": "1",
        "CC_CONTEXT_BINDING": secret,
    }


def _seed_opencode_session(
    store: Store,
    sid: str,
    *,
    live_state: str = "running",
) -> dict[str, str]:
    with store.write("state") as tx:
        # [ap:MTAN2E] rev 2: OpenCode ended_by_act reads stop_act_generation == 0.
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                seat, seat_number, holds_seat, covered_seq,
                started_at, live_state, stop_act_generation, program_kind, close_on_done
            ) VALUES (?, 'opencode', NULL, NULL, NULL, 'worker',
                      NULL, NULL, 0, 0, 1000.0, ?, ?, 'freestanding', 0)""",
            (sid, live_state, 0 if live_state == "stopped" else None),
        )
    return {"OPENCODE_SESSION_ID": sid}


def _patch_attested_unit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    unit: str,
    extra_actor_toml: str | None = None,
) -> None:
    if extra_actor_toml is not None:
        base_cfg = (SCRIPTS_DIR.parent / "config" / "field_ownership.toml").read_text(encoding="utf-8")
        cfg = tmp_path / f"ownership_{unit}.toml"
        cfg.write_text(base_cfg + "\n" + extra_actor_toml, encoding="utf-8")
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    cg_file = tmp_path / f"cgroup_{unit}"
    cg_file.write_text(f"0::/system.slice/{unit}\n", encoding="utf-8")
    ns_link = tmp_path / f"ns_cgroup_{unit}"
    if ns_link.exists() or ns_link.is_symlink():
        ns_link.unlink()
    ns_link.symlink_to(identity.INIT_CGROUP_NS)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg_file)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)


def _patch_no_attested_unit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cg_file = tmp_path / "cgroup_plain"
    cg_file.write_text("0::/user.slice/user-1000.slice/session-1.scope\n", encoding="utf-8")
    ns_link = tmp_path / "ns_cgroup_plain"
    if ns_link.exists() or ns_link.is_symlink():
        ns_link.unlink()
    ns_link.symlink_to(identity.INIT_CGROUP_NS)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg_file)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)


def _payload(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "label": "DETECTION",
        "repair_status": "repaired",
        "session": "ses_worker_1",
        "model": {"providerID": "openai", "id": "gpt-6.1-sol"},
        "tool": "workflowy_node",
        "verb": "append_note",
        "target": "[ap:TARGET]",
        "call": "call_1",
        "message": "msg_1",
        "hits": [{"field": "text", "glue": True, "excerpt": "Dense glued prose excerpt."}],
    }
    base.update(overrides)
    return base


class FakeWorkflowyHTTP:
    def __init__(self, *, reply: dict[str, Any] | None = None, error: BaseException | None = None) -> None:
        self.reply = reply or {"success": True, "detail": {"ap_id": "[ap:CAP001]", "uuid": "uuid-cap-1"}}
        self.error = error
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def __aenter__(self) -> "FakeWorkflowyHTTP":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def call(self, family: str, verb: str, params: dict[str, Any] | None = None, **kwargs: Any) -> str:
        self.calls.append((family, verb, dict(params or {})))
        if self.error is not None:
            raise self.error
        return json.dumps(self.reply)


def test_notify_admits_only_declared_writers_i3_session_and_attested_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        # 1. I-3 calling session admitted
        sess_env = _seed_session(store, "cc-worker-42")
        row_s, created_s = mod.notify_manager("Alert from session", key="k-sess", store=store, env=sess_env)
        assert created_s is True
        assert row_s["sender"] == "cc-worker-42"
        assert row_s["to"] == "role:primary"
        assert row_s["kind"] == "notice"
        assert row_s["key"] == "emergency:cc-worker-42:runon:cc-worker-42:k-sess"

        # 2. Attested job:oc-upgrade-watch admitted (verified against real config/field_ownership.toml)
        _patch_attested_unit(monkeypatch, tmp_path, unit="oc-upgrade-watch.service")
        row_j, created_j = mod.notify_manager("Alert from upgrade watch", key="k-job", store=store, env={})
        assert created_j is True
        assert row_j["sender"] == "job:oc-upgrade-watch"
        assert row_j["to"] == "role:primary"
        assert row_j["kind"] == "notice"
        assert row_j["key"] == "emergency:job:oc-upgrade-watch:runon:job:oc-upgrade-watch:k-job"

        # 3. Any other attested unit (e.g. job:oc-tripwire or opencode.service) is REFUSED
        _patch_attested_unit(monkeypatch, tmp_path, unit="oc-tripwire.service")
        with pytest.raises(mod.AlertRefused, match="writer_not_admitted"):
            mod.notify_manager("Unauthorized unit", key="k-bad-unit", store=store, env={})

        _patch_attested_unit(
            monkeypatch,
            tmp_path,
            unit="opencode.service",
            extra_actor_toml=(
                '[[non_session_actors]]\nid = "job:opencode"\nkind = "job"\n'
                'unit = "opencode.service"\nacts = ["notice"]\n'
            ),
        )
        with pytest.raises(mod.AlertRefused, match="writer_not_admitted"):
            mod.notify_manager("Unauthorized opencode", key="k-bad-oc", store=store, env={})
    finally:
        store.close()


def test_no_credential_socket_or_env_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        _patch_no_attested_unit(monkeypatch, tmp_path)
        spoofed_env = {
            "OC_CLAUDE_HOST_SOCKET": str(tmp_path / "fake.sock"),
            "OPENCODE_SERVER_PASSWORD": "secret",
            "OC_CALLER": "job:opencode",
            "USER": "daniel347x",
        }
        with pytest.raises(mod.AlertRefused, match="writer_not_admitted"):
            mod.notify_manager("Spoofed alert", key="k-spoof", store=store, env=spoofed_env)
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
    finally:
        store.close()


def test_missing_writer_refuses_loudly_unless_no_notify(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        _patch_no_attested_unit(monkeypatch, tmp_path)
        captures: list[tuple[str, str, str]] = []

        async def fake_capture(parent: str, text: str, label: str) -> str:
            captures.append((parent, text, label))
            return "[ap:CAP999]"

        # Without --no-notify: refuses loudly BEFORE any capture or receipt write.
        rc_refused = mod.main(
            ["--parent", "[ap:PAR001]"],
            stdin=io.StringIO(json.dumps(_payload())),
            store=store,
            env={},
            root=tmp_path / "receipts",
            capture_fn=fake_capture,
        )
        err = capsys.readouterr().err
        assert rc_refused != 0
        assert "writer_not_admitted" in err
        assert captures == []
        assert list((tmp_path / "receipts").glob("*.json")) == []

        # With --no-notify: local operator escape captures and writes receipt without Mail.send
        # once the subject session is positively known open in Room.
        _seed_opencode_session(store, "ses_worker_1")
        rc_ok = mod.main(
            ["--parent", "[ap:PAR001]", "--no-notify"],
            stdin=io.StringIO(json.dumps(_payload())),
            store=store,
            env={},
            root=tmp_path / "receipts",
            capture_fn=fake_capture,
        )
        assert rc_ok == 0
        assert len(captures) == 1
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
        receipt_files = list((tmp_path / "receipts").glob("*.json"))
        assert len(receipt_files) == 1
        receipt = json.loads(receipt_files[0].read_text(encoding="utf-8"))
        assert receipt["message_id"] is None
        assert receipt["anchor"] == "[ap:CAP999]"
    finally:
        store.close()


@pytest.mark.parametrize("status_val", ["repaired", "refused", "failed", "none"])
def test_repair_status_recorded_verbatim_never_claims_repaired_on_failed(
    tmp_path: Path,
    status_val: str,
) -> None:
    store = _open_store(tmp_path)
    try:
        sess_env = _seed_session(store, "cc-worker-rs")
        _seed_opencode_session(store, "ses_worker_1")
        captured_texts: list[str] = []

        async def fake_capture(parent: str, text: str, label: str) -> str:
            captured_texts.append(text)
            return "[ap:CAPRS1]"

        res = asyncio.run(
            mod.publish_alert(
                _payload(repair_status=status_val),
                "[ap:PARRS1]",
                tmp_path / "receipts",
                key=f"rs-{status_val}",
                store=store,
                env=sess_env,
                capture_fn=fake_capture,
            )
        )
        assert res["repair_status"] == status_val
        receipt = json.loads(Path(res["receipt_path"]).read_text(encoding="utf-8"))
        assert receipt["repair_status"] == status_val
        assert f"Repair status: {status_val}" in captured_texts[0]
        if status_val != "repaired":
            assert "Repair status: repaired" not in captured_texts[0]

        row = Room.over(store).message_by_key(f"emergency:cc-worker-rs:runon:cc-worker-rs:rs-{status_val}")["data"]
        assert f"Repair status: {status_val}" in (row["body"] or "")
        if status_val != "repaired":
            assert "Repair status: repaired" not in (row["body"] or "")

        # Missing or unrecognized repair_status refuses loudly.
        with pytest.raises(mod.AlertRefused, match="invalid_repair_status"):
            asyncio.run(
                mod.publish_alert(
                    _payload(repair_status="bogus"),
                    "[ap:PARRS1]",
                    tmp_path / "receipts",
                    store=store,
                    env=sess_env,
                    capture_fn=fake_capture,
                )
            )
        missing_payload = _payload()
        del missing_payload["repair_status"]
        with pytest.raises(mod.AlertRefused, match="invalid_repair_status"):
            asyncio.run(
                mod.publish_alert(
                    missing_payload,
                    "[ap:PARRS1]",
                    tmp_path / "receipts",
                    store=store,
                    env=sess_env,
                    capture_fn=fake_capture,
                )
            )
    finally:
        store.close()


def test_key_precheck_skips_window_b_capture(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        sess_env = _seed_session(store, "cc-worker-wb")
        _seed_opencode_session(store, "ses_worker_1")
        captures: list[str] = []

        async def fake_capture(parent: str, text: str, label: str) -> str:
            captures.append(parent)
            return "[ap:CAPWB1]"

        first = asyncio.run(
            mod.publish_alert(
                _payload(repair_status="repaired"),
                "[ap:PARWB1]",
                tmp_path / "receipts",
                key="dup-key-1",
                store=store,
                env=sess_env,
                capture_fn=fake_capture,
            )
        )
        assert len(captures) == 1
        assert isinstance(first["message_id"], int)

        second = asyncio.run(
            mod.publish_alert(
                _payload(repair_status="repaired"),
                "[ap:PARWB1]",
                tmp_path / "receipts",
                key="dup-key-1",
                store=store,
                env=sess_env,
                capture_fn=fake_capture,
            )
        )
        assert len(captures) == 1  # Window B skipped second Workflowy capture
        assert second["deduplicated"] is True
        assert second["message_id"] == first["message_id"]
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 1
    finally:
        store.close()


def test_capture_failure_exits_nonzero_no_swallow(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        sess_env = _seed_session(store, "cc-worker-cf")
        _seed_opencode_session(store, "ses_worker_1")

        async def failing_capture(parent: str, text: str, label: str) -> str:
            raise RuntimeError("daemon unreachable on point.capture")

        rc = mod.main(
            ["--parent", "[ap:PARCF1]", "--key", "cf-1"],
            stdin=io.StringIO(json.dumps(_payload(repair_status="failed"))),
            store=store,
            env=sess_env,
            root=tmp_path / "receipts",
            capture_fn=failing_capture,
        )
        err = capsys.readouterr().err
        assert rc != 0
        assert "daemon unreachable on point.capture" in err
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
        assert list((tmp_path / "receipts").glob("*.json")) == []
    finally:
        store.close()


def test_receipt_has_no_delivery_status_or_xdg_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "poisoned-xdg"))
    expected_default = Path.home() / ".local" / "state" / "opencode-companion" / "runon-alerts"
    assert mod.default_receipt_root() == expected_default

    store = _open_store(tmp_path)
    try:
        sess_env = _seed_session(store, "cc-worker-rcpt")
        _seed_opencode_session(store, "ses_worker_1")

        async def fake_capture(parent: str, text: str, label: str) -> str:
            return "[ap:CAPRC1]"

        res = asyncio.run(
            mod.publish_alert(
                _payload(repair_status="refused"),
                "[ap:PARRC1]",
                tmp_path / "receipts",
                key="rcpt-1",
                store=store,
                env=sess_env,
                capture_fn=fake_capture,
            )
        )
        receipt = json.loads(Path(res["receipt_path"]).read_text(encoding="utf-8"))
        assert set(receipt.keys()) == {
            "alert_id",
            "detected_at",
            "source",
            "repair_status",
            "parent",
            "anchor",
            "message_id",
        }
        assert "status" not in receipt
        assert "notice" not in receipt
    finally:
        store.close()


def test_capture_sends_zero_record_kind_via_workflowy_http(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_wf = FakeWorkflowyHTTP()
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: fake_wf)
    handle = asyncio.run(mod.capture("[ap:PARHTTP]", "Body text", "TEST"))
    assert handle == "[ap:CAP001]"
    assert len(fake_wf.calls) == 1
    family, verb, params = fake_wf.calls[0]
    assert (family, verb) == ("anchor", "point.capture")
    assert params["parent_handle"] == "[ap:PARHTTP]"
    assert params["ap_id"] == "auto"
    assert "record_kind" not in params
    assert "refs" not in params


def test_short_joins_only_non_test_skips_notice_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        _patch_no_attested_unit(monkeypatch, tmp_path)
        _seed_opencode_session(store, "ses_worker_1")
        captures: list[str] = []

        async def fake_capture(parent: str, text: str, label: str) -> str:
            captures.append(label)
            return "[ap:CAPSJ1]"

        short_payload = _payload(
            label="DETECTION",
            repair_status="none",
            hits=[{"field": "text", "glue": False, "excerpt": "at20"}],
        )
        assert mod.short_joins_only(short_payload) is True
        res = asyncio.run(
            mod.publish_alert(
                short_payload,
                "[ap:PARSJ1]",
                tmp_path / "receipts",
                store=store,
                env={},
                capture_fn=fake_capture,
            )
        )
        assert captures == ["detection"]
        assert res["message_id"] is None
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
    finally:
        store.close()


def test_o21_opencode_session_env_admitted_and_conflicting_identities_refused(
    tmp_path: Path,
) -> None:
    """Locked O21 route: clean OPENCODE_SESSION_ID passes existing I-3; mixed identity vars refuse several_identities."""
    store = _open_store(tmp_path)
    try:
        oc_env = _seed_opencode_session(store, "ses_oc_hook_1")
        cc_env = _seed_session(store, "cc-other-1")
        captures: list[str] = []

        async def fake_capture(parent: str, text: str, label: str) -> str:
            captures.append(label)
            return "[ap:CAPOC1]"

        res = asyncio.run(
            mod.publish_alert(
                _payload(session="ses_oc_hook_1", call="call_oc_1", repair_status="repaired"),
                "[ap:ELHX6D]",
                tmp_path / "receipts",
                key="call_oc_1",
                store=store,
                env=oc_env,
                capture_fn=fake_capture,
            )
        )
        assert captures == ["detection"]
        assert isinstance(res["message_id"], int)
        row = Room.over(store).message_by_key("emergency:ses_oc_hook_1:runon:ses_oc_hook_1:call_oc_1")["data"]
        assert row["sender"] == "ses_oc_hook_1"
        assert row["to"] == "role:primary"
        assert row["kind"] == "notice"
        assert "Repair status: repaired" in (row["body"] or "")

        # Conflicting Claude + OpenCode identity vars in env must refuse loudly before capture.
        mixed_env = {**cc_env, **oc_env}
        with pytest.raises(mod.AlertRefused, match="several_identities"):
            asyncio.run(
                mod.publish_alert(
                    _payload(session="ses_oc_hook_1", call="call_oc_2", repair_status="repaired"),
                    "[ap:ELHX6D]",
                    tmp_path / "receipts",
                    key="call_oc_2",
                    store=store,
                    env=mixed_env,
                    capture_fn=fake_capture,
                )
            )
        assert len(captures) == 1
    finally:
        store.close()


def test_subject_close_fence_before_capture_and_between_capture_and_mail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Subject Room.session(subject, live=False) ended_by_act/purged fence runs before capture AND before Mail ([ap:40QKKD] rev 5 §5.3)."""
    store = _open_store(tmp_path)
    try:
        # 1. Distinct open writer (job:oc-upgrade-watch) reporting on an ended subject -> fenced BEFORE capture.
        _patch_attested_unit(monkeypatch, tmp_path, unit="oc-upgrade-watch.service")
        # [ap:40QKKD] rev 5 §2.1/§5.3: live_state='stopped' sets OpenCode ended_by_act=True.
        _seed_opencode_session(store, "ses_closed_before", live_state="stopped")
        captures: list[str] = []

        async def fake_capture(parent: str, text: str, label: str) -> str:
            captures.append(label)
            return "[ap:CAPFENCE1]"

        rc_before = mod.main(
            ["--parent", "[ap:ELHX6D]", "--key", "call_closed_before"],
            stdin=io.StringIO(json.dumps(_payload(session="ses_closed_before", repair_status="failed"))),
            store=store,
            env={},
            root=tmp_path / "receipts",
            capture_fn=fake_capture,
        )
        out_before = json.loads(capsys.readouterr().out)
        assert rc_before == 0
        assert out_before["skipped"] is True
        # [ap:40QKKD] rev 5 §5.3: skip_reason is 'subject_ended' (replaces retired 'subject_close_requested').
        assert out_before["skip_reason"] == "subject_ended"
        assert out_before["stage"] == "before_capture"
        assert out_before["anchor"] is None
        assert out_before["message_id"] is None
        assert captures == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
        assert list((tmp_path / "receipts").glob("*.json")) == []

        # 2. Short-joins-only (needs_notice=False) on an ended subject -> STILL fenced before capture.
        res_short_closed = asyncio.run(
            mod.publish_alert(
                _payload(
                    session="ses_closed_before",
                    repair_status="none",
                    hits=[{"field": "text", "glue": False, "excerpt": "at20"}],
                ),
                "[ap:ELHX6D]",
                tmp_path / "receipts",
                store=store,
                env={},
                capture_fn=fake_capture,
            )
        )
        assert res_short_closed["skipped"] is True
        assert res_short_closed["stage"] == "before_capture"
        assert captures == []

        # 3. Subject stops BETWEEN capture and Mail.send -> capture landed, Mail.send skipped!
        oc_env = _seed_opencode_session(store, "ses_close_mid", live_state="running")

        async def closing_capture(parent: str, text: str, label: str) -> str:
            captures.append(label)
            with store.write("state") as tx:
                # [ap:MTAN2E] rev 2: OpenCode ended_by_act reads stop_act_generation == 0.
                tx.execute(
                    "UPDATE sessions SET live_state = 'stopped', stop_act_generation = 0 WHERE id = ?",
                    ("ses_close_mid",),
                )
            return "[ap:CAPMID1]"

        rc_mid = mod.main(
            ["--parent", "[ap:ELHX6D]", "--key", "call_close_mid"],
            stdin=io.StringIO(json.dumps(_payload(session="ses_close_mid", repair_status="repaired"))),
            store=store,
            env=oc_env,
            root=tmp_path / "receipts",
            capture_fn=closing_capture,
        )
        out_mid = json.loads(capsys.readouterr().out)
        assert rc_mid == 0
        assert out_mid["skipped"] is True
        # [ap:40QKKD] rev 5 §5.3: skip_reason is 'subject_ended' (replaces retired 'subject_close_requested').
        assert out_mid["skip_reason"] == "subject_ended"
        assert out_mid["stage"] == "before_mail"
        assert out_mid["anchor"] == "[ap:CAPMID1]"
        assert out_mid["message_id"] is None
        assert captures == ["detection"]
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
        assert list((tmp_path / "receipts").glob("*.json")) == []
    finally:
        store.close()


def test_subject_unknown_never_decided_as_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing, blank, or unrowed subject sessions refuse loudly instead of treating unknown as open."""
    store = _open_store(tmp_path)
    try:
        _patch_attested_unit(monkeypatch, tmp_path, unit="oc-upgrade-watch.service")
        captures: list[str] = []

        async def fake_capture(parent: str, text: str, label: str) -> str:
            captures.append(label)
            return "[ap:CAPUNK]"

        # Unrowed subject session -> subject_not_found (even with --no-notify or attested writer).
        with pytest.raises(mod.AlertRefused, match="subject_not_found"):
            asyncio.run(
                mod.publish_alert(
                    _payload(session="ses_does_not_exist"),
                    "[ap:ELHX6D]",
                    tmp_path / "receipts",
                    no_notify=True,
                    store=store,
                    env={},
                    capture_fn=fake_capture,
                )
            )

        # Missing or blank payload.session -> subject_session_unknown.
        for bad_session in (None, "", "   "):
            with pytest.raises(mod.AlertRefused, match="subject_session_unknown"):
                asyncio.run(
                    mod.publish_alert(
                        _payload(session=bad_session),
                        "[ap:ELHX6D]",
                        tmp_path / "receipts",
                        store=store,
                        env={},
                        capture_fn=fake_capture,
                    )
                )

        assert captures == []
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0
    finally:
        store.close()


def test_no_forbidden_patterns_in_source() -> None:
    source = (SCRIPTS_DIR / "oc_runon_alert.py").read_text(encoding="utf-8")
    forbidden = re.compile(
        r"claude_headless|oc_claude_view|quota_wake|XDG_STATE_HOME|opencode-server|job:opencode|record_kind"
    )
    assert forbidden.search(source) is None
