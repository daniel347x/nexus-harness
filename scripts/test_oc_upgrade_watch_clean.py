"""Targeted tests for L3: oc_upgrade_watch, claude_version, agy_version, opencode_parts, and Claude upgrade checks."""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

import agy_version
import claude_version
from engine.room import Room
from engine.state import sessions as state_sessions
from engine.store import Store
import oc_receipt
import oc_upgrade_checks
import oc_upgrade_watch
import opencode_parts


def test_alert_from_own_check_only_no_installed_verdict_no_swallows(tmp_path: Path) -> None:
    src = Path(oc_upgrade_watch.__file__).read_text(encoding="utf-8")
    assert "installed_verdict" not in src
    assert "notify_manager" not in src
    assert "CHECK_TIMEOUT" not in src
    assert "TimeoutStartSec" not in src

    calls: list[list[str]] = []

    def fake_runner(cmd, **kwargs):
        assert "timeout" not in kwargs, f"zero timeouts allowed in 3l: {cmd}"
        calls.append(list(cmd))
        if cmd[0].endswith("/opencode") or cmd[0] == "opencode":
            return SimpleNamespace(returncode=0, stdout="opencode v2.5.1\n", stderr="")
        if cmd[:2] == ["gh", "api"]:
            releases = [
                {
                    "tag_name": "v2.5.2",
                    "draft": False,
                    "prerelease": False,
                    "assets": [{"name": oc_upgrade_watch.ASSET}],
                }
            ]
            return SimpleNamespace(returncode=0, stdout=json.dumps(releases), stderr="")
        if cmd[:2] == ["claude", "--version"]:
            return SimpleNamespace(returncode=0, stdout="2.1.346 (Claude Code)\n", stderr="")
        if cmd[:2] == ["npm", "view"]:
            return SimpleNamespace(returncode=0, stdout="2.1.346\n", stderr="")
        if "--receipt-file" in cmd:
            idx = cmd.index("--receipt-file") + 1
            oc_receipt.write_receipt_file(
                Path(cmd[idx]),
                oc_receipt.build_receipt("failed", checks_failed=2),
            )
            return SimpleNamespace(returncode=4, stdout="check failed\n", stderr="")
        raise AssertionError(f"unexpected command: {cmd}")

    sent: list[dict] = []

    def fake_mail(**kwargs):
        sent.append(kwargs)
        return {"ok": True, "id": 1}

    rc = oc_upgrade_watch.check(
        notify=True,
        state_dir=tmp_path / "watch",
        runner=fake_runner,
        pocock_fn=lambda: {"status": "current", "problems": [], "notices": []},
        mail_sender=fake_mail,
        now=1_700_000_000.0,
    )
    assert rc == 0
    assert len(sent) == 1
    assert sent[0]["to"] == "role:inbox"
    assert sent[0]["kind"] == "notice"
    assert sent[0]["sender"] == "job:oc-upgrade-watch"
    assert "2 contract check(s) fail" in sent[0]["body"]

    # Unread command error is recorded visibly and triggers attention (never swallowed as clean).
    def failing_runner(cmd, **kwargs):
        if cmd[:2] == ["npm", "view"]:
            raise OSError("network down")
        return fake_runner(cmd, **kwargs)

    found = oc_upgrade_watch.gather(runner=failing_runner)
    assert "claude_newest" in found["errors"]
    assert "OSError" in found["errors"]["claude_newest"]
    assert oc_upgrade_watch.needs_attention(found) is True


def test_unit_and_check_carry_no_timeout(tmp_path: Path) -> None:
    svc = oc_upgrade_watch.unit_text(
        "oc-upgrade-watch.service",
        user="dan",
        home="/home/dan",
        base_posix_path=("/usr/bin", "/bin"),
    )
    tmr = oc_upgrade_watch.unit_text(
        "oc-upgrade-watch.timer",
        user="dan",
        home="/home/dan",
        base_posix_path=("/usr/bin", "/bin"),
    )
    assert "User=dan" in svc
    assert "Group=dan" in svc
    assert "Environment=HOME=/home/dan" in svc
    assert "Environment=PATH=/home/dan/.local/bin:/home/dan/.opencode/bin:/usr/bin:/bin" in svc
    for forbidden in ("TimeoutStartSec", "RuntimeMaxSec", "WatchdogSec"):
        assert forbidden not in svc
        assert forbidden not in tmr

    recorded: list[list[str]] = []

    def fake_install_runner(cmd, **kwargs):
        recorded.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    rc = oc_upgrade_watch.install(
        runner=fake_install_runner,
        unit_dir=tmp_path / "systemd",
        user="dan",
        home="/home/dan",
        base_posix_path=("/usr/bin", "/bin"),
    )
    assert rc == 0
    assert recorded[0][:3] == ["sudo", "-n", "tee"]
    assert any(c == ["sudo", "-n", "systemctl", "daemon-reload"] for c in recorded)


def test_claude_version_live_mark_good_and_no_fallbacks(tmp_path: Path) -> None:
    paths = claude_version.Paths(home=tmp_path)
    paths.versions.mkdir(parents=True)
    paths.launcher.parent.mkdir(parents=True)
    b1 = paths.versions / "2.1.300"
    b2 = paths.versions / "2.1.346"
    b1.write_bytes(b"binary-300")
    b2.write_bytes(b"binary-346")
    paths.launcher.symlink_to(b2)

    # choose_target refuses when no known-good is recorded (NO unmarked on-disk fallback).
    with pytest.raises(claude_version.Refused, match="no known-good version"):
        claude_version.choose_target(paths, None)

    # mark-good refuses visibly on failed or unknown Author note 33 or stdio_probe check.
    with pytest.raises(claude_version.Refused, match="author_note_33_check_failed"):
        claude_version.cmd_mark_good(
            paths,
            "2.1.346",
            None,
            out=lambda _m: None,
            author_note_33_checker=lambda _b: {"ok": False, "reason": "missing withheld field"},
            stdio_checker=lambda _b: {"ok": True},
        )
    with pytest.raises(claude_version.Refused, match="stdio_probe_failed"):
        claude_version.cmd_mark_good(
            paths,
            "2.1.346",
            None,
            out=lambda _m: None,
            author_note_33_checker=lambda _b: {"ok": True},
            stdio_checker=lambda _b: {"ok": None, "reason": "unknown"},
        )
    assert not paths.record.exists()

    # mark-good succeeds when both live checks pass, keeping a SHA-256-indexed copy.
    lines: list[str] = []
    rc = claude_version.cmd_mark_good(
        paths,
        "2.1.300",
        "verified",
        out=lines.append,
        state_root=str(tmp_path / "verdicts"),
        author_note_33_checker=lambda _b: {"ok": True},
        stdio_checker=lambda _b: {"ok": True},
    )
    assert rc == 0
    assert claude_version.choose_target(paths, None) == "2.1.300"

    # Corrupt kept copy refuses visibly with corrupt_kept_copy (no fallthrough).
    b1.unlink()
    kept_copy = paths.copies / "2.1.300"
    kept_copy.write_bytes(b"tampered-bytes")
    with pytest.raises(claude_version.Refused, match="corrupt_kept_copy"):
        claude_version.restore_binary(paths, "2.1.300", dry_run=False, out=lambda _m: None)

    # running_versions reads Room.open_sessions(engine="claude") + I-9 + /proc/<pid>/exe.
    store = Store.memory()
    try:
        from engine.state import schema as state_schema

        state_schema.ensure(store)
        proc = tmp_path / "proc"
        boot_id_file = tmp_path / "boot_id"
        boot_id_file.write_text("boot-test-1\n", encoding="utf-8")
        (proc / "4242").mkdir(parents=True)
        # Field 22 (1-based) in /proc/<pid>/stat after "(comm)" is start ticks = 9999.
        stat_fields = "S " + " ".join(["0"] * 18) + " 9999 0 0"
        (proc / "4242" / "stat").write_text(f"4242 (claude) {stat_fields}\n", encoding="utf-8")
        (proc / "4242" / "exe").symlink_to(b2)

        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, requested_model, generation, pid, pid_start, "
                "boot_id, binding_sha256, spool, read_offset, started_at, run_dir, "
                "holds_seat, covered_seq, close_on_done) "
                "VALUES (?, 'claude', 'worker', 'anthropic/claude-opus-5-5', 1, 4242, 9999, "
                "'boot-test-1', ?, ?, 0, 1700000000.0, ?, 0, 0, 0)",
                (
                    "cc-11111111-1111-1111-1111-111111111111",
                    "a" * 64,
                    str(tmp_path / "run1" / "stdout.bin"),
                    str(tmp_path / "run1"),
                ),
            )

        info = claude_version.running_versions(
            paths, room=Room(store), proc_root=proc, boot_id_path=boot_id_file
        )
        assert info["by_version"] == {"2.1.346": [4242]}
        assert info["unknown"] == []
    finally:
        store.close()


def test_agy_version_indexed_copies_no_env_or_host_socket(tmp_path: Path) -> None:
    src = Path(agy_version.__file__).read_text(encoding="utf-8")
    assert "OC_AGY_BIN" not in src
    assert "XDG_STATE_HOME" not in src
    assert "OC_CLAUDE_HOST_SOCKET" not in src
    assert "host_version" not in src
    assert "st_mtime_ns" not in src

    binary = tmp_path / "bin" / "agy"
    binary.parent.mkdir(parents=True)
    copies = tmp_path / "copies"
    state_root = tmp_path / "verdicts"

    binary.write_bytes(b"agy-v1")
    h1 = hashlib.sha256(b"agy-v1").hexdigest()
    assert agy_version.cmd_mark_good(binary, copies, state_root, out=lambda _m: None) == 0

    binary.write_bytes(b"agy-v2")
    h2 = hashlib.sha256(b"agy-v2").hexdigest()
    assert agy_version.cmd_mark_good(binary, copies, state_root, out=lambda _m: None) == 0

    binary.write_bytes(b"agy-broken")
    # Rollback selects newest indexed copy (v2) by default.
    assert agy_version.cmd_rollback(binary, copies, out=lambda _m: None) == 0
    assert binary.read_bytes() == b"agy-v2"

    # Rollback --copy selects explicit indexed copy (v1).
    assert agy_version.cmd_rollback(binary, copies, copy_sha=h1[:12], out=lambda _m: None) == 0
    assert binary.read_bytes() == b"agy-v1"

    # Corrupt indexed copy refuses visibly.
    (copies / h2[:12]).write_bytes(b"corrupt")
    with pytest.raises(agy_version.AgyVersionError, match="corrupt_kept_copy"):
        agy_version.cmd_rollback(binary, copies, copy_sha=h2[:12], out=lambda _m: None)


def test_opencode_parts_no_sqlite_master_and_propagates_error() -> None:
    src = Path(opencode_parts.__file__).read_text(encoding="utf-8")
    assert "sqlite_master" not in src

    con = sqlite3.connect(":memory:")
    try:
        with pytest.raises(sqlite3.Error):
            opencode_parts.has_parts(con)

        con.execute(
            "CREATE TABLE session_part (message_id TEXT, session_id TEXT, ordinal INTEGER, "
            "type TEXT, call_id TEXT, time_created REAL, time_updated REAL, data TEXT)"
        )
        assert opencode_parts.has_parts(con) is True
    finally:
        con.close()


def test_oc_upgrade_checks_claude_contracts() -> None:
    # Author note 33 check on launch/controls/settings contract.
    an33 = oc_upgrade_checks.check_claude_author_note_33()
    assert an33["ok"] is True

    # §3.7:36 initialize check blocks upgrade on mismatch or missing keys.
    expected_email_hash = hashlib.sha256(b"dan@example.com").hexdigest()
    ok_init = oc_upgrade_checks.check_claude_initialize_scope(
        {
            "account": {"email": "Dan@Example.com"},
            "stored_login_organization_uuid": "11111111-2222-3333-4444-555555555555",
        },
        expected_email_identity=expected_email_hash,
        expected_org_uuid="11111111-2222-3333-4444-555555555555",
    )
    assert ok_init["ok"] is True
    assert ok_init["blocks_upgrade"] is False

    bad_init = oc_upgrade_checks.check_claude_initialize_scope(
        {"account": {"email": "dan@example.com"}},
        expected_email_identity=expected_email_hash,
        expected_org_uuid="11111111-2222-3333-4444-555555555555",
    )
    assert bad_init["ok"] is False
    assert bad_init["blocks_upgrade"] is True

    # §3.8:69 loginExpiresAt pin reports not_known without blocking upgrade.
    ok_exp = oc_upgrade_checks.check_claude_auth_status_login_expires_at(
        {"loginExpiresAt": "2026-12-20T00:00:00Z"}
    )
    assert ok_exp["status"] == "ok"
    assert ok_exp["blocks_upgrade"] is False

    missing_exp = oc_upgrade_checks.check_claude_auth_status_login_expires_at({"loggedIn": True})
    assert missing_exp["status"] == "not_known"
    assert missing_exp["blocks_upgrade"] is False
