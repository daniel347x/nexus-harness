"""P2 rev 2.5 / rev 2.6 (§4.8.2 (b), (c), (d)): account-bound Neon generations, the start gate, drain, quota_read,
upgrade check (A4) and N10 single-authority spawn section."""
from __future__ import annotations

import ast
import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import uuid

import pytest

import oc_neon_switch
import session_card as sc
from claude_headless import antigravity, card_writer, census, channels, errors
from claude_headless.antigravity import QUICK_SOURCE, Native, Runtime
from claude_headless.client import Client, HostError
from claude_headless.host import Host
from test_agy_lifecycle import LIFECYCLE_PEER, LifecycleHarness
from test_agy_runtime import until


EMAIL_A = "alpha-fixture@example.com"
EMAIL_B = "beta-fixture@example.org"
TOKEN_A = "SECRET_ACCESS_TOKEN_ALPHA_9981"
REFRESH_A = "SECRET_REFRESH_TOKEN_ALPHA_7712"
TOKEN_B = "SECRET_ACCESS_TOKEN_BETA_4420"
REFRESH_B = "SECRET_REFRESH_TOKEN_BETA_3319"

VALID_QUOTA_PAYLOAD = {
    "command": {
        "data": {
            "email": "should-never-leak@example.com",
            "plan_tier": "ultra",
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {"window": "5h", "remaining_fraction": 0.91, "reset_time": "2026-12-07T18:00:00Z"},
                        {"window": "weekly", "remaining_fraction": 0.74, "reset_time": "2026-12-12T21:53:00Z"},
                    ],
                }
            ],
        }
    }
}


def sha_id(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:16]


def write_registry(path: Path, entries: dict[str, str]) -> Path:
    accounts = [
        {"provider": "neon", "label": label, "credentials": [{"kind": "local", "id": email}]}
        for label, email in entries.items()
    ]
    path.write_text(json.dumps({"schemaVersion": 1, "accounts": accounts}), encoding="utf-8")
    return path


def write_login(path: Path, email: str | None, *, token: str = TOKEN_A, refresh: str = REFRESH_A,
                key_name: str = "id_token_email") -> Path:
    payload = {
        "token": {"access_token": token, "refresh_token": refresh, "token_type": "Bearer"},
        "auth_method": "consumer",
    }
    if email is not None:
        payload[key_name] = email
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def make_fake_elf_agy(folder: Path, name: str = "agy", *, elf: bool = True) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    p.write_bytes(b"\x7fELF\x02\x01\x01\x00" if elf else b"#!/bin/sh\nexec /usr/bin/antigravity\n")
    p.chmod(0o755)
    return p


def make_quiet_proc(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "mounts").write_text("proc /proc proc rw,nosuid,nodev,noexec,relatime 0 0\n", encoding="utf-8")
    pid_dir = root / "100"
    (pid_dir / "fd").mkdir(parents=True, exist_ok=True)
    (pid_dir / "comm").write_text("python3\n", encoding="utf-8")
    (pid_dir / "status").write_text(f"Uid:\t{os.geteuid()}\t{os.geteuid()}\t{os.geteuid()}\t{os.geteuid()}\n",
                                    encoding="utf-8")
    return root


class FakeQuotaProc:
    def __init__(self, *, returncode=0, stdout="", stderr="", log_text=None, log_path=None, timeout=False):
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self._log_text = log_text
        self._log_path = log_path
        self._timeout = timeout
        self.killed = False

    def communicate(self, timeout=None):
        if self._timeout and not self.killed:
            raise subprocess.TimeoutExpired(["agy", "usage"], timeout)
        if self._log_text is not None and self._log_path is not None:
            Path(self._log_path).write_text(self._log_text, encoding="utf-8")
        return self._stdout, self._stderr

    def kill(self):
        self.killed = True


def fake_quota_popen(*, returncode=0, payload=None, stderr="", log_text=None, timeout=False, calls=None):
    def _popen(argv, **kwargs):
        if calls is not None:
            calls.append(list(argv))
        log_path = None
        if "--log-file" in argv:
            log_path = argv[argv.index("--log-file") + 1]
        stdout = json.dumps(VALID_QUOTA_PAYLOAD if payload is None else payload) if returncode == 0 else ""
        return FakeQuotaProc(returncode=returncode, stdout=stdout, stderr=stderr,
                             log_text=log_text, log_path=log_path, timeout=timeout)
    return _popen


class AccountHarness(LifecycleHarness):
    """LifecycleHarness wired with private login file, subscription registry, quiet /proc and fake quota_popen."""

    def __init__(self, tmp_path: Path, monkeypatch, *, accounts=None, initial_email=EMAIL_A, extra_env=None):
        self.login_file = tmp_path / "neon-login.json"
        self.registry_file = tmp_path / "subscriptions.json"
        self.proc_dir = make_quiet_proc(tmp_path / "fake-proc")
        self.fake_agy = make_fake_elf_agy(tmp_path / "bin", "agy")
        monkeypatch.setenv("OC_NEON_LOGIN_PATH", str(self.login_file))
        monkeypatch.setenv("OC_SUBSCRIPTIONS", str(self.registry_file))
        write_registry(self.registry_file, accounts or {"personal": EMAIL_A, "second": EMAIL_B})
        if initial_email is not None:
            write_login(self.login_file, initial_email)
        super().__init__(tmp_path, extra_env=extra_env, seed_open_gate=False)
        self.quota_calls: list[list[str]] = []
        self.saved_quotas: list = []
        self.opened_quotas: list = []
        rt = self.host.antigravity
        rt.proc_root = self.proc_dir
        rt.login_path = self.login_file
        rt.binary_path = self.fake_agy
        rt.quota_popen = fake_quota_popen(calls=self.quota_calls)
        rt.quota_save_hook = lambda acct: (self.saved_quotas.append(acct) or {"saved": True, "account": acct})
        rt.quota_open_hook = lambda acct, payload, at, **kw: self.opened_quotas.append((acct, payload, at, kw))

    async def open_gate(self, label="neon:personal", *, decider=None):
        return await self.client.acall(
            "antigravity", operation="neon_gate", action="open", account=label,
            decider=decider or sc.decider("dan", "test"),
        )


# ------------------------------------------------------------------ login_account & upgrade check (b, A4)


def test_login_account_reads_id_token_email_and_never_leaks_token_or_email(tmp_path, monkeypatch):
    reg = write_registry(tmp_path / "subscriptions.json", {"personal": EMAIL_A, "second": EMAIL_B})
    login = write_login(tmp_path / "login.json", "  ALPHA-FIXTURE@Example.COM  ", token=TOKEN_A, refresh=REFRESH_A)
    monkeypatch.setenv("OC_NEON_LOGIN_PATH", str(login))
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(reg))

    acct = antigravity.login_account(retry_delay=0)
    assert acct == {"identity": sha_id(EMAIL_A), "label": "neon:personal"}
    blob = json.dumps(acct)
    assert TOKEN_A not in blob and REFRESH_A not in blob and "alpha-fixture" not in blob.lower()


def test_login_account_retries_mid_write_and_fails_closed_on_missing_renamed_unenrolled(tmp_path, monkeypatch):
    reg = write_registry(tmp_path / "subscriptions.json", {"personal": EMAIL_A})
    login = tmp_path / "login.json"
    monkeypatch.setenv("OC_NEON_LOGIN_PATH", str(login))
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(reg))

    # Missing file -> neon:unknown
    missing = antigravity.login_account(retry_delay=0)
    assert missing["identity"] is None and missing["label"] == "neon:unknown"
    assert missing["reason"] == "login_file_missing"

    # File caught mid-write -> retried once and succeeds
    calls = {"n": 0}
    real_read_text = Path.read_text

    def flaky_read(self, *a, **kw):
        if self == login:
            calls["n"] += 1
            if calls["n"] == 1:
                return '{"token": {"access_token": "partial'
        return real_read_text(self, *a, **kw)

    write_login(login, EMAIL_A)
    monkeypatch.setattr(Path, "read_text", flaky_read)
    retried = antigravity.login_account(retry_delay=0.001)
    monkeypatch.setattr(Path, "read_text", real_read_text)
    assert calls["n"] == 2
    assert retried == {"identity": sha_id(EMAIL_A), "label": "neon:personal"}

    # Unenrolled email -> neon:unknown
    write_login(login, "stranger@example.net")
    unenrolled = antigravity.login_account(retry_delay=0)
    assert unenrolled["identity"] is None and unenrolled["label"] == "neon:unknown"
    assert unenrolled["reason"] == "unenrolled_account"
    assert "subscriptions enroll" in unenrolled["fix"]

    # Renamed JSON key -> neon:unknown AND oc.sh neon_switch check fails naming id_token_email, keys only
    write_login(login, EMAIL_A, key_name="email")
    renamed = antigravity.login_account(retry_delay=0)
    assert renamed["identity"] is None and renamed["label"] == "neon:unknown"
    good_agy = make_fake_elf_agy(tmp_path / "bin", "agy")
    chk = antigravity.check_login_structure(login_path=login, registry_path=reg, binary_path=good_agy)
    assert chk["ok"] is False
    assert chk["has_expected_key"] is False
    assert "id_token_email" in chk["reason"]
    assert chk["structure"] == {"auth_method": "str", "email": "str", "token": "dict"}
    chk_blob = json.dumps(chk)
    assert TOKEN_A not in chk_blob and EMAIL_A not in chk_blob

    # A4: binary program name check catches renamed binary and non-ELF wrapper script
    write_login(login, EMAIL_A)
    ok_chk = antigravity.check_login_structure(login_path=login, registry_path=reg,
                                               agy_version="1.5.25", binary_path=good_agy)
    assert ok_chk["ok"] is True and ok_chk["binary"]["program_name"] == "agy" and ok_chk["binary"]["is_elf"] is True

    renamed_bin = make_fake_elf_agy(tmp_path / "bin2", "antigravity-cli")
    bad_name = antigravity.check_login_structure(login_path=login, registry_path=reg, binary_path=renamed_bin)
    assert bad_name["ok"] is False and "binary_program_name_changed" in bad_name["reason"]

    wrapper_bin = make_fake_elf_agy(tmp_path / "bin3", "agy", elf=False)
    bad_elf = antigravity.check_login_structure(login_path=login, registry_path=reg, binary_path=wrapper_bin)
    assert bad_elf["ok"] is False and bad_elf["reason"] == "binary_not_elf_wrapper"


def test_cli_neon_switch_check_reports_renamed_key_and_binary_rename(tmp_path, monkeypatch, capsys):
    reg = write_registry(tmp_path / "subscriptions.json", {"personal": EMAIL_A})
    login = write_login(tmp_path / "login.json", EMAIL_A, key_name="renamed_email")
    good_agy = make_fake_elf_agy(tmp_path / "bin", "agy")
    monkeypatch.setenv("OC_NEON_LOGIN_PATH", str(login))
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(reg))

    rc = oc_neon_switch.main(["check", "--json", "--agy-version", "1.6.0", "--binary-path", str(good_agy)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["ok"] is False and "id_token_email" in out["reason"]
    assert TOKEN_A not in json.dumps(out) and EMAIL_A not in json.dumps(out)

    write_login(login, EMAIL_A)
    rc2 = oc_neon_switch.main(["check", "--json", "--agy-version", "1.6.0", "--binary-path", str(good_agy)])
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0 and out2["ok"] is True and out2["account"]["label"] == "neon:personal"

    # A4 (§4.8.2 (b)): oc.sh neon_switch check fails naming a renamed Neon binary.
    renamed_agy = make_fake_elf_agy(tmp_path / "renamed-bin", "antigravity-cli")
    rc3 = oc_neon_switch.main(["check", "--json", "--agy-version", "1.6.0", "--binary-path", str(renamed_agy)])
    out3 = json.loads(capsys.readouterr().out)
    assert rc3 == 1 and out3["ok"] is False
    assert "antigravity-cli" in out3["reason"] and out3["binary"]["program_name"] == "antigravity-cli"


# ------------------------------------------------------------------ R2-3 initial gate & N4 no latch


def test_first_start_creates_gate_closed_activation_and_unreadable_login_never_latches(tmp_path, monkeypatch):
    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        try:
            # R2-3: first start creates gate closed with reason='activation', decider=collector, epoch=1
            status = await rig.client.acall("antigravity", operation="neon_gate", action="status")
            assert status["gate"]["state"] == "closed"
            assert status["gate"]["reason"] == "activation"
            assert status["gate"]["decider"]["kind"] == "collector"
            assert status["gate"]["epoch"] == 1
            assert status["gate"]["account"] is None

            health = await rig.client.acall("health")
            assert health["lifecycle"]["neon"]["host_closed"] is True
            assert health["lifecycle"]["neon"]["gate"]["reason"] == "activation"

            # Refused launch writes nothing (no folder, no record, no Native.setup)
            before_count = len(rig.host.store.agy_records("execution", ""))
            with pytest.raises(HostError) as exc:
                await rig.launch()
            assert exc.value.code == errors.NEON_GATE_CLOSED
            assert list((tmp_path / "host" / "antigravity").glob("*")) == []
            assert rig.host.antigravity.sessions == {}

            # First open (switch-style bootstrap: quiet + login + fresh quota_read)
            opened = await rig.open_gate("neon:personal")
            assert opened["gate"]["state"] == "open"
            assert opened["gate"]["account"] == {"identity": sha_id(EMAIL_A), "label": "neon:personal"}
            assert len(rig.quota_calls) == 1

            # N4: unreadable login refuses that one start with account_unknown and NEVER latches the open gate
            rig.login_file.unlink()
            with pytest.raises(HostError) as exc2:
                await rig.launch()
            assert exc2.value.code == errors.ACCOUNT_UNKNOWN
            after = await rig.client.acall("antigravity", operation="neon_gate", action="status")
            assert after["gate"]["state"] == "open"

            # Restoring readable login admits again immediately
            write_login(rig.login_file, EMAIL_A)
            _, session = await rig.launch()
            assert session.record["account"]["identity"] == sha_id(EMAIL_A)
            assert session.record["account"]["label"] == "neon:personal"
            assert isinstance(session.record["account"]["read_at"], float)
        finally:
            await rig.finish()

    asyncio.run(scenario())


# ------------------------------------------------------------------ mismatch, unknown, duplicate send, fork/resume/load


def test_account_refusals_across_launch_send_fork_resume_load_and_duplicate_send(tmp_path, monkeypatch):
    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        try:
            await rig.open_gate("neon:personal")
            _, s1 = await rig.launch()
            eid = s1.record["execution_id"]
            assert s1.record["account"]["identity"] == sha_id(EMAIL_A)

            # Card carries account; inherited input rule checked later on resume
            card = card_writer.neon_card(s1.record, source=s1.transcript.source())
            assert card["account"] == {"identity": sha_id(EMAIL_A), "label": "neon:personal"}

            # Exact input M1 admitted under account A
            m1 = str(uuid.uuid4())
            rig.turn_gate.write_text("go")
            rec1 = await rig.client.acall("antigravity", operation="send", execution_id=eid, generation=1,
                                          message_uuid=m1, original="hello A", submitted="hello A")
            await until(lambda: rig.host.store.agy_get("receipt", s1.sid, m1).get("completed"))
            await until(lambda: s1.record.get("own_turn") == "idle")

            # Change login to account B (without closing s1): send with new UUID refuses account_mismatch
            write_login(rig.login_file, EMAIL_B, token=TOKEN_B, refresh=REFRESH_B)
            m2 = str(uuid.uuid4())
            with pytest.raises(HostError) as exc_send:
                await rig.client.acall("antigravity", operation="send", execution_id=eid, generation=1,
                                       message_uuid=m2, original="hello B", submitted="hello B")
            assert exc_send.value.code == errors.ACCOUNT_MISMATCH
            assert rig.host.store.agy_get("receipt", s1.sid, m2) is None  # nothing written
            assert s1.sid in rig.host.antigravity.sessions  # live session left untouched

            # Exact duplicate Send of m1 STILL returns stored receipt (a read, not a Send)
            dup = await rig.client.acall("antigravity", operation="send", execution_id=eid, generation=1,
                                         message_uuid=m1, original="hello A", submitted="hello A")
            assert dup["message_uuid"] == m1

            # Open gate on B (after closing gate) and test fork/resume/load refusals
            await rig.client.acall("antigravity", operation="neon_gate", action="close",
                                   decider=sc.decider("dan", "switch"))
            # Open on B while quiet (fake proc has no agy)
            await rig.open_gate("neon:second")

            # Fork of live s1 (stamped A) under active account B -> account_mismatch, nothing written
            child_uuid = str(uuid.uuid4())
            before_dirs = set((tmp_path / "host" / "antigravity").iterdir())
            with pytest.raises(HostError) as exc_fork:
                await rig.client.acall("antigravity", operation="fork", execution_id=eid,
                                       host_uuid=child_uuid, model="gemini-4-neon", effort="xhigh",
                                       system_prompt="fork", doctrine_source=str(QUICK_SOURCE),
                                       agent="quick-neon-xhigh", program="[ap:PROG01]", socket="[ap:SOCK02]",
                                       parent=None, labels={"kind": "seat", "quick": True})
            assert exc_fork.value.code == errors.ACCOUNT_MISMATCH
            assert set((tmp_path / "host" / "antigravity").iterdir()) == before_dirs
            assert rig.host.store.agy_get("execution", child_uuid) is None

            # Close s1 cleanly; resume & load under account B -> account_mismatch, generation stays 1
            await rig.client.acall("antigravity", operation="close", execution_id=eid, timeout=10.0)
            await until(lambda: s1.sid not in rig.host.antigravity.sessions)
            for op in ("resume", "load"):
                with pytest.raises(HostError) as exc_att:
                    await rig.client.acall("antigravity", operation=op, execution_id=eid)
                assert exc_att.value.code == errors.ACCOUNT_MISMATCH
                stored = rig.host.store.agy_get("execution", s1.sid)
                assert stored["generation"] == 1
                assert not (Path(stored["run_dir"]).parent / "generation-2").exists()

            # Switch back to A and resume -> succeeds, generation 2 stamped A, generation_history has gen 1's account,
            # and inherited last_input_uuid gives episode.outcome == 'unknown' on neon_card!
            await rig.client.acall("antigravity", operation="neon_gate", action="close",
                                   decider=sc.decider("dan", "back"))
            write_login(rig.login_file, EMAIL_A)
            await rig.open_gate("neon:personal")
            await rig.client.acall("antigravity", operation="resume", execution_id=eid)
            s1_gen2 = rig.host.antigravity.sessions[s1.sid]
            await s1_gen2.ready.wait()
            assert s1_gen2.record["generation"] == 2
            assert s1_gen2.record["account"]["identity"] == sha_id(EMAIL_A)
            assert s1_gen2.record["generation_history"][-1]["account"]["identity"] == sha_id(EMAIL_A)
            assert s1_gen2.record["last_input_uuid"] == m1
            gen2_card = card_writer.neon_card(s1_gen2.record, source=s1_gen2.transcript.source())
            assert gen2_card["episode"]["outcome"] == "unknown"
            assert "outcome" in gen2_card["unknown"]

            # Unstamped legacy session -> send, fork, resume, load all refuse account_unknown
            s1_gen2.record.pop("account", None)
            s1_gen2.record["generation_history"] = []
            s1_gen2.save()
            with pytest.raises(HostError) as exc_unk_send:
                await rig.client.acall("antigravity", operation="send", execution_id=eid, generation=2,
                                       message_uuid=str(uuid.uuid4()), original="x", submitted="x")
            assert exc_unk_send.value.code == errors.ACCOUNT_UNKNOWN
            with pytest.raises(HostError) as exc_unk_fork:
                await rig.client.acall("antigravity", operation="fork", execution_id=eid,
                                       host_uuid=str(uuid.uuid4()), model="gemini-4-neon", effort="xhigh",
                                       system_prompt="fork", doctrine_source=str(QUICK_SOURCE),
                                       agent="quick-neon-xhigh", program="[ap:PROG01]", socket="[ap:SOCK03]",
                                       parent=None, labels={"kind": "seat", "quick": True})
            assert exc_unk_fork.value.code == errors.ACCOUNT_UNKNOWN
            await rig.client.acall("antigravity", operation="close", execution_id=eid,
                                   only_if_idle=False, force=True, decider=sc.decider("dan", "test"), timeout=10.0)
            await until(lambda: s1.sid not in rig.host.antigravity.sessions)
            with pytest.raises(HostError) as exc_unk_res:
                await rig.client.acall("antigravity", operation="resume", execution_id=eid)
            assert exc_unk_res.value.code == errors.ACCOUNT_UNKNOWN
        finally:
            await rig.finish()

    asyncio.run(scenario())


# ------------------------------------------------------------------ R2-1: re-enrolled label + zero secret leakage


def test_reenrolled_label_refuses_account_mismatch_and_zero_secret_leakage(tmp_path, monkeypatch):
    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch, accounts={"personal": EMAIL_A})
        await rig.start()
        answers = []
        try:
            answers.append(await rig.open_gate("neon:personal"))
            _, s1 = await rig.launch()
            eid = s1.record["execution_id"]
            assert s1.record["account"]["label"] == "neon:personal"
            assert s1.record["account"]["identity"] == sha_id(EMAIL_A)

            # Re-enroll the SAME label `neon:personal` to account B, and sign in as B!
            write_registry(rig.registry_file, {"personal": EMAIL_B})
            write_login(rig.login_file, EMAIL_B, token=TOKEN_B, refresh=REFRESH_B)

            # Live send refused account_mismatch even though both labels read 'neon:personal'
            with pytest.raises(HostError) as exc_send:
                await rig.client.acall("antigravity", operation="send", execution_id=eid, generation=1,
                                       message_uuid=str(uuid.uuid4()), original="hi", submitted="hi")
            assert exc_send.value.code == errors.ACCOUNT_MISMATCH
            assert exc_send.value.extra["expected"]["label"] == "neon:personal"
            assert exc_send.value.extra["actual"]["label"] == "neon:personal"
            assert exc_send.value.extra["expected"]["identity"] != exc_send.value.extra["actual"]["identity"]
            answers.append(exc_send.value.error)

            # Close gate, close s1, open gate on `neon:personal` (now B's identity!)
            answers.append(await rig.client.acall("antigravity", operation="neon_gate", action="close",
                                                  decider=sc.decider("dan", "reenroll")))
            await rig.client.acall("antigravity", operation="close", execution_id=eid,
                                   only_if_idle=False, force=True, decider=sc.decider("dan", "test"), timeout=10.0)
            await until(lambda: s1.sid not in rig.host.antigravity.sessions)
            answers.append(await rig.open_gate("neon:personal"))
            assert answers[-1]["gate"]["account"] == {"identity": sha_id(EMAIL_B), "label": "neon:personal"}

            # Resume and fork of s1 still refuse account_mismatch though both labels read 'neon:personal'
            with pytest.raises(HostError) as exc_res:
                await rig.client.acall("antigravity", operation="resume", execution_id=eid)
            assert exc_res.value.code == errors.ACCOUNT_MISMATCH
            answers.append(exc_res.value.error)

            with pytest.raises(HostError) as exc_fork:
                await rig.client.acall("antigravity", operation="fork", execution_id=eid,
                                       host_uuid=str(uuid.uuid4()), model="gemini-4-neon", effort="xhigh",
                                       system_prompt="f", doctrine_source=str(QUICK_SOURCE),
                                       agent="quick-neon-xhigh", program="[ap:PROG01]", socket="[ap:SOCK02]",
                                       parent=None, labels={"kind": "seat", "quick": True})
            assert exc_fork.value.code == errors.ACCOUNT_MISMATCH
            answers.append(exc_fork.value.error)

            answers.append(await rig.client.acall("health", neon_quiet=True))
            answers.append(card_writer.neon_card(s1.record, source=s1.transcript.source()))

            # Zero token or email bytes anywhere in answers, sqlite DB, or host state files
            secrets_to_forbid = [TOKEN_A, REFRESH_A, TOKEN_B, REFRESH_B, EMAIL_A, EMAIL_B,
                                 "should-never-leak@example.com"]
            answer_blob = json.dumps(answers)
            for secret in secrets_to_forbid:
                assert secret not in answer_blob, f"leaked {secret!r} in IPC answers/cards"
            db_bytes = (tmp_path / "host" / "host.sqlite3").read_bytes()
            for secret in secrets_to_forbid:
                assert secret.encode("utf-8") not in db_bytes, f"leaked {secret!r} in host.sqlite3"
            for path in (tmp_path / "host").rglob("*"):
                if path.is_file():
                    raw = path.read_bytes()
                    for secret in secrets_to_forbid:
                        assert secret.encode("utf-8") not in raw, f"leaked {secret!r} in {path}"
        finally:
            await rig.finish()

    asyncio.run(scenario())


# ------------------------------------------------------------------ Delayed setup on production path + ready re-read


def test_delayed_setup_refused_in_spawn_section_and_at_ready_on_production_path(tmp_path, monkeypatch):
    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        try:
            await rig.open_gate("neon:personal")

            # --- Case A: launch held at Native.durable(), drain closes gate -> no spawn, no_process, setup_refused:neon_gate_closed
            entered = asyncio.Event()
            release = asyncio.Event()
            real_durable = Native.durable
            paused_sid = {"sid": None}

            async def holding_durable(self):
                await real_durable(self)
                if self.sid == paused_sid["sid"] and not entered.is_set():
                    entered.set()
                    await release.wait()

            monkeypatch.setattr(Native, "durable", holding_durable)
            spawn_calls = []
            real_spawn = channels.spawn
            real_spawn_pipes = channels.spawn_pipes

            def spy_spawn(*a, **kw):
                spawn_calls.append("channels")
                return real_spawn(*a, **kw)

            async def spy_spawn_pipes(*a, **kw):
                spawn_calls.append("pipes")
                return await real_spawn_pipes(*a, **kw)

            monkeypatch.setattr(channels, "spawn", spy_spawn)
            monkeypatch.setattr(channels, "spawn_pipes", spy_spawn_pipes)

            uid_a = str(uuid.uuid4())
            paused_sid["sid"] = uid_a
            rec_a = await rig.client.acall(
                "antigravity", operation="launch", host_uuid=uid_a, model="gemini-4-neon", effort="xhigh",
                system_prompt="delayed A", doctrine_source=str(QUICK_SOURCE), agent="quick-neon-xhigh",
                program="[ap:PROG01]", socket="[ap:SOCK01]", parent=None, labels={"kind": "seat", "quick": True},
            )
            await entered.wait()
            assert spawn_calls == []
            # Drain closes the start gate durably while setup is paused before spawn_lock!
            await rig.client.acall("drain", runtime="neon", decider=sc.decider("dan", "drain-race"))
            release.set()
            await until(lambda: (rig.host.store.agy_get("execution", uid_a).get("close") or {}).get("state") == "closed")
            stored_a = rig.host.store.agy_get("execution", uid_a)
            assert spawn_calls == []  # ZERO spawn calls followed!
            assert stored_a["close"]["finished_by"] == "no_process"
            assert stored_a["close"]["decider"]["kind"] == "collector"
            assert stored_a["close"]["decider"]["ref"] == "setup_refused:neon_gate_closed"
            assert stored_a["start_failure"]["never_written"] is True
            assert uid_a not in rig.host.antigravity.sessions

            # --- Case B: login changed while setup waits at durable() -> no spawn, setup_refused:account_mismatch
            await rig.open_gate("neon:personal")
            entered.clear()
            release.clear()
            uid_b = str(uuid.uuid4())
            paused_sid["sid"] = uid_b
            await rig.client.acall(
                "antigravity", operation="launch", host_uuid=uid_b, model="gemini-4-neon", effort="xhigh",
                system_prompt="delayed B", doctrine_source=str(QUICK_SOURCE), agent="quick-neon-xhigh",
                program="[ap:PROG01]", socket="[ap:SOCK02]", parent=None, labels={"kind": "seat", "quick": True},
            )
            await entered.wait()
            write_login(rig.login_file, EMAIL_B, token=TOKEN_B, refresh=REFRESH_B)
            release.set()
            await until(lambda: (rig.host.store.agy_get("execution", uid_b).get("close") or {}).get("state") == "closed")
            stored_b = rig.host.store.agy_get("execution", uid_b)
            assert spawn_calls == []
            assert stored_b["close"]["finished_by"] == "no_process"
            assert stored_b["close"]["decider"]["ref"] == "setup_refused:account_mismatch"
            assert uid_b not in rig.host.antigravity.sessions
            # Unannounced login change also latched the gate closed!
            gate_after_b = (await rig.client.acall("antigravity", operation="neon_gate", action="status"))["gate"]
            assert gate_after_b["state"] == "closed"
            assert gate_after_b["reason"].startswith("login_changed")

            # --- Case C: login changed BETWEEN spawn and ready -> generation ended before any input is written!
            monkeypatch.setattr(Native, "durable", real_durable)
            write_login(rig.login_file, EMAIL_A)
            await rig.open_gate("neon:personal")
            real_ensure = Native.ensure_choices

            async def flip_before_ready(self, options):
                await real_ensure(self, options)
                write_login(rig.login_file, EMAIL_B, token=TOKEN_B, refresh=REFRESH_B)

            monkeypatch.setattr(Native, "ensure_choices", flip_before_ready)
            uid_c = str(uuid.uuid4())
            await rig.client.acall(
                "antigravity", operation="launch", host_uuid=uid_c, model="gemini-4-neon", effort="xhigh",
                system_prompt="ready race", doctrine_source=str(QUICK_SOURCE), agent="quick-neon-xhigh",
                program="[ap:PROG01]", socket="[ap:SOCK03]", parent=None, labels={"kind": "seat", "quick": True},
            )
            await until(lambda: (rig.host.store.agy_get("execution", uid_c).get("close") or {}).get("state") == "closed")
            stored_c = rig.host.store.agy_get("execution", uid_c)
            assert len(spawn_calls) == 1  # spawned, then caught at ready re-read before any input
            assert not stored_c.get("setup_complete")
            assert stored_c["close"]["decider"]["ref"] == "setup_refused:account_mismatch"
            assert stored_c["start_failure"]["never_written"] is True
            assert uid_c not in rig.host.antigravity.sessions
        finally:
            await rig.finish()

    asyncio.run(scenario())


# ------------------------------------------------------------------ login_changed, gate open checks, A1/A2/A5


def test_login_changed_gate_open_checks_and_validation_required_url(tmp_path, monkeypatch):
    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        try:
            await rig.open_gate("neon:personal")
            assert len(rig.quota_calls) == 1

            # Unannounced login change -> login_changed refusal & host closes gate
            write_login(rig.login_file, EMAIL_B, token=TOKEN_B, refresh=REFRESH_B)
            with pytest.raises(HostError) as exc_lc:
                await rig.launch()
            assert exc_lc.value.code == errors.LOGIN_CHANGED
            status = await rig.client.acall("antigravity", operation="neon_gate", action="status")
            assert status["gate"]["state"] == "closed"
            assert status["gate"]["decider"]["kind"] == "collector"
            assert status["gate"]["decider"]["ref"] == "gate:login_changed"
            assert "neon:personal" in status["gate"]["reason"] and "neon:second" in status["gate"]["reason"]

            # Subsequent start refuses neon_gate_closed
            with pytest.raises(HostError) as exc_closed:
                await rig.launch()
            assert exc_closed.value.code == errors.NEON_GATE_CLOSED

            # Even reopening on the SAME account A after login_changed MUST check quiet (not unchanged shortcut!)
            write_login(rig.login_file, EMAIL_A)
            agy_dir = rig.proc_dir / "999"
            (agy_dir / "fd").mkdir(parents=True, exist_ok=True)
            (agy_dir / "comm").write_text("agy\n", encoding="utf-8")
            (agy_dir / "stat").write_text("999 (agy) S 1 999 999 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 42 0 0\n",
                                          encoding="utf-8")
            (agy_dir / "status").write_text(f"Uid:\t{os.geteuid()}\t{os.geteuid()}\t{os.geteuid()}\t{os.geteuid()}\n",
                                            encoding="utf-8")
            with pytest.raises(HostError) as exc_nq_same:
                await rig.open_gate("neon:personal")
            assert exc_nq_same.value.code == errors.NOT_QUIET

            # Switch to B while agy runs -> not_quiet first (before login or quota)
            write_login(rig.login_file, EMAIL_B, token=TOKEN_B, refresh=REFRESH_B)
            with pytest.raises(HostError) as exc_nq:
                await rig.open_gate("neon:second")
            assert exc_nq.value.code == errors.NOT_QUIET
            assert len(exc_nq.value.extra["quiet"]["processes"]) == 1

            # Remove agy process -> quiet now yes
            for p in sorted(agy_dir.rglob("*"), reverse=True):
                p.unlink() if p.is_file() else p.rmdir()
            agy_dir.rmdir()

            # Wrong expected label -> account_not_expected
            with pytest.raises(HostError) as exc_ane:
                await rig.open_gate("neon:personal")
            assert exc_ane.value.code == errors.ACCOUNT_NOT_EXPECTED

            # 403 VALIDATION_REQUIRED with typed google.rpc.ErrorInfo -> validation_required carrying validation_url (A1, A5)
            vurl = "https://accounts.google.com/verify-fixture-account-2"
            error_log = (
                'E1207 04:29:00 client.go:42] HTTP 403 {"error": {"code": 403, "details": ['
                '{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "VALIDATION_REQUIRED", '
                f'"domain": "cloudcode-pa.googleapis.com", "metadata": {{"validation_url": "{vurl}"}}}}]}}\n'
            )
            rig.host.antigravity.quota_popen = fake_quota_popen(
                returncode=1, stderr="Eligibility check failed", log_text=error_log, calls=rig.quota_calls)
            with pytest.raises(HostError) as exc_val:
                await rig.open_gate("neon:second")
            assert exc_val.value.code == errors.VALIDATION_REQUIRED
            assert exc_val.value.extra["invocation_owned"] is True
            assert exc_val.value.extra["error_info"]["@type"] == "type.googleapis.com/google.rpc.ErrorInfo"
            assert exc_val.value.extra["error_info"]["reason"] == "VALIDATION_REQUIRED"
            assert exc_val.value.extra["error_info"]["domain"] == "cloudcode-pa.googleapis.com"
            assert exc_val.value.extra["error_info"]["metadata"]["validation_url"] == vurl
            assert exc_val.value.extra["error_info"]["validation_url"] == vurl
            assert exc_val.value.extra["validation_url"] == vurl
            # Pin root flag placement: --log-file MUST precede `usage` (agy exits 2 if placed after `usage`).
            last_argv = rig.quota_calls[-1]
            assert last_argv.index("--log-file") < last_argv.index("usage") < last_argv.index("--json")
            # A5: health.lifecycle.neon exposes local validation_required state while gate stays closed
            hl = (await rig.client.acall("health"))["lifecycle"]["neon"]
            assert hl["gate"]["state"] == "closed"
            assert hl["validation_required"]["validation_url"] == vurl

            # Plain stderr text WITHOUT google.rpc.ErrorInfo -> quota_unread, NOT validation_required (d2)
            rig.host.antigravity.quota_popen = fake_quota_popen(
                returncode=1, stderr="VALIDATION_REQUIRED please verify", log_text="plain text only",
                calls=rig.quota_calls)
            with pytest.raises(HostError) as exc_plain:
                await rig.open_gate("neon:second")
            assert exc_plain.value.code == errors.QUOTA_UNREAD

            # A2: exit 0 JSON missing reset_time on 5h or weekly -> quota_unread!
            missing_reset = copy.deepcopy(VALID_QUOTA_PAYLOAD)
            del missing_reset["command"]["data"]["groups"][0]["buckets"][1]["reset_time"]
            rig.host.antigravity.quota_popen = fake_quota_popen(
                returncode=0, payload=missing_reset, calls=rig.quota_calls)
            with pytest.raises(HostError) as exc_a2:
                await rig.open_gate("neon:second")
            assert exc_a2.value.code == errors.QUOTA_UNREAD

            # Valid quota_read succeeds -> opens gate and clears local validation_required!
            rig.host.antigravity.quota_popen = fake_quota_popen(returncode=0, calls=rig.quota_calls)
            opened_b = await rig.open_gate("neon:second")
            assert opened_b["gate"]["state"] == "open"
            assert opened_b["gate"]["account"] == {"identity": sha_id(EMAIL_B), "label": "neon:second"}
            hl_open = (await rig.client.acall("health"))["lifecycle"]["neon"]
            assert hl_open["validation_required"] is None

            # Operator close + reopen on UNCHANGED account B -> NO quiet check and NO quota_read!
            calls_before = len(rig.quota_calls)
            await rig.client.acall("antigravity", operation="neon_gate", action="close",
                                   decider=sc.decider("dan", "pause"))
            # Add an agy process to prove unchanged reopen does NOT check quiet
            (agy_dir / "fd").mkdir(parents=True, exist_ok=True)
            (agy_dir / "comm").write_text("agy\n", encoding="utf-8")
            (agy_dir / "stat").write_text("999 (agy) S 1 999 999 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 42 0 0\n",
                                          encoding="utf-8")
            (agy_dir / "status").write_text(f"Uid:\t{os.geteuid()}\t{os.geteuid()}\t{os.geteuid()}\t{os.geteuid()}\n",
                                            encoding="utf-8")
            reopened = await rig.open_gate("neon:second")
            assert reopened["gate"]["state"] == "open"
            assert len(rig.quota_calls) == calls_before  # zero extra quota reads!

            # Operator gate verbs refuse unknown/collector/keeper deciders
            for bad_kind in ("unknown", "collector", "keeper"):
                with pytest.raises(HostError):
                    await rig.client.acall("antigravity", operation="neon_gate", action="close",
                                           decider=sc.decider(bad_kind, "bad"))
        finally:
            await rig.finish()

    asyncio.run(scenario())


# ------------------------------------------------------------------ d5 quota_read + R3-1 + drain


def test_quota_read_d5_gate_epoch_token_and_r3_1_negative_control(tmp_path, monkeypatch):
    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        try:
            rt = rig.host.antigravity
            # Closed at start: external quota_read refuses neon_gate_closed, zero Popen
            with pytest.raises(HostError) as exc_closed:
                await rig.client.acall("antigravity", operation="quota_read")
            assert exc_closed.value.code == errors.NEON_GATE_CLOSED
            assert rig.quota_calls == []

            # External IPC rejects unknown params and refuses forged/stale tokens
            with pytest.raises(HostError):
                await rig.client.acall("antigravity", operation="quota_read", _open_token={"open": "x", "epoch": 1})
            with pytest.raises(HostError) as exc_forged:
                await rig.client.acall("antigravity", operation="quota_read", token="forged-token")
            assert exc_forged.value.code == errors.NEON_GATE_CLOSED
            assert rig.quota_calls == []

            # Open gate, then test R3-1: paused ordinary quota_read meets completed drain -> zero Popen
            await rig.open_gate("neon:personal")
            calls_after_open = len(rig.quota_calls)
            paused = asyncio.Event()
            resume = asyncio.Event()

            async def pause_once():
                if not paused.is_set():
                    paused.set()
                    await resume.wait()

            rt._before_quota_spawn = pause_once
            pending_read = asyncio.create_task(rig.client.acall("antigravity", operation="quota_read"))
            await paused.wait()
            await rig.client.acall("drain", runtime="neon", decider=sc.decider("dan", "r3-1"))
            resume.set()
            with pytest.raises(HostError) as exc_r3:
                await pending_read
            assert exc_r3.value.code == errors.NEON_GATE_CLOSED
            assert len(rig.quota_calls) == calls_after_open  # zero Popen!
            rt._before_quota_spawn = None

            # One-use epoch-bound token: older open's token held back past a later drain starts NOTHING
            gate = rt._get_gate()
            token = {"open": "stale-open", "epoch": gate["epoch"], "used": False}
            rt._pending_open = {"open": "stale-open", "epoch": gate["epoch"], "token": token}
            await rig.client.acall("drain", runtime="neon", decider=sc.decider("dan", "bump-epoch"))
            with pytest.raises(RuntimeError) as exc_stale_tok:
                await rt.quota_read(_open_token=token)
            assert errors.error_code(exc_stale_tok.value) == errors.NEON_GATE_CLOSED
            assert len(rig.quota_calls) == calls_after_open

            # Valid one-use token succeeds once (also via IPC token= seam for H2.6), and its second use is refused!
            gate2 = rt._get_gate()
            tok2 = {"open": "live-open", "epoch": gate2["epoch"], "used": False}
            rt._pending_open = {"open": "live-open", "epoch": gate2["epoch"], "token": tok2}
            projected = await rig.client.acall("antigravity", operation="quota_read",
                                               token={"open": "live-open", "epoch": gate2["epoch"]})
            assert "command" in projected and "should-never-leak@example.com" not in json.dumps(projected)
            assert len(rig.quota_calls) == calls_after_open + 1
            last_argv = rig.quota_calls[-1]
            assert last_argv.index("--log-file") < last_argv.index("usage") < last_argv.index("--json")
            with pytest.raises(HostError) as exc_reuse:
                await rig.client.acall("antigravity", operation="quota_read",
                                       token={"open": "live-open", "epoch": gate2["epoch"]})
            assert exc_reuse.value.code == errors.NEON_GATE_CLOSED
            assert len(rig.quota_calls) == calls_after_open + 1
            rt._pending_open = None
        finally:
            await rig.finish()

    asyncio.run(scenario())


def test_drain_closes_gate_saves_quota_and_closes_only_settled_neon_sessions(tmp_path, monkeypatch):
    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        try:
            await rig.open_gate("neon:personal")
            _, s_settled = await rig.launch()
            _, s_busy = await rig.launch()

            # Complete one turn on s_settled so it is settled; start an open turn on s_busy (held by turn_gate)
            rig.turn_gate.write_text("go")
            m1 = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="send", execution_id=s_settled.record["execution_id"],
                                   generation=1, message_uuid=m1, original="quick", submitted="quick")
            await until(lambda: rig.host.store.agy_get("receipt", s_settled.sid, m1).get("completed"))
            await until(lambda: sc.settled(card_writer.neon_card(s_settled.record, source=s_settled.transcript.source())))

            rig.turn_gate.unlink()
            m2 = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="send", execution_id=s_busy.record["execution_id"],
                                   generation=1, message_uuid=m2, original="busy", submitted="busy")
            await until(lambda: s_busy.record.get("own_turn") == "running")

            # Drain: closes gate first, saves outgoing quota, closes s_settled, leaves s_busy alive!
            ans = await rig.client.acall("drain", runtime="neon", decider=sc.decider("dan", "switch-drain"))
            assert ans["gate"]["state"] == "closed"
            assert ans["gate"]["reason"] == "drain"
            assert ans["gate"]["decider"]["kind"] == "dan"
            assert len(rig.saved_quotas) == 1
            assert rig.saved_quotas[0] == {"identity": sha_id(EMAIL_A), "label": "neon:personal"}
            assert [row["execution_id"] for row in ans["closed"]] == [s_settled.record["execution_id"]]
            assert ans["closed"][0]["closed"] is True
            assert [row["execution_id"] for row in ans["not_settled"]] == [s_busy.record["execution_id"]]
            assert s_settled.sid not in rig.host.antigravity.sessions
            assert s_busy.sid in rig.host.antigravity.sessions
            stored_settled = rig.host.store.agy_get("execution", s_settled.sid)
            assert stored_settled["close"]["decider"]["kind"] == "dan"
            assert stored_settled["close"]["decider"]["ref"] == "switch-drain"
        finally:
            await rig.finish()

    asyncio.run(scenario())


# ------------------------------------------------------------------ card/1 may_send rule 3


def test_may_send_rule_3_absent_neon_requires_account_while_claude_and_opencode_unchanged():
    base_neon = sc.card(
        runtime="neon", id="agy-00000000-0000-4000-8000-000000000001", generation=1,
        lifetime_class="job",
        process={"state": "absent", "ready": False, "absence_proved": True},
        turn={"state": "idle"}, episode={"state": "closed", "input": "m1", "outcome": "succeeded"},
        work={"pending_inputs": 0, "wake": "none", "retry": False, "running": 0, "tasks": [],
              "coverage": "complete", "native_idle": True},
        schedule={"coverage": "complete", "calls": [], "denied": 0},
        store={"kind": "host_neon", "identity": "fixture"},
    )
    assert "account_unknown" in sc.SEND_CODES
    assert base_neon["account"] is None
    assert sc.may_send(base_neon) == {"ok": False, "code": "account_unknown", "resume": False}

    stamped_neon = sc.card(
        runtime="neon", id="agy-00000000-0000-4000-8000-000000000001", generation=1,
        lifetime_class="job",
        process={"state": "absent", "ready": False, "absence_proved": True},
        turn={"state": "idle"}, episode={"state": "closed", "input": "m1", "outcome": "succeeded"},
        work={"pending_inputs": 0, "wake": "none", "retry": False, "running": 0, "tasks": [],
              "coverage": "complete", "native_idle": True},
        schedule={"coverage": "complete", "calls": [], "denied": 0},
        store={"kind": "host_neon", "identity": "fixture"},
        account={"identity": sha_id(EMAIL_A), "label": "neon:personal"},
    )
    assert sc.may_send(stamped_neon) == {"ok": True, "code": None, "resume": True}

    # Claude and OpenCode absent cards without account are unchanged
    for runtime, sid, skind in (
        ("claude", "cc-00000000-0000-4000-8000-000000000001", "host_claude"),
        ("opencode", "ses_fixture_1", "engine"),
    ):
        other = sc.card(
            runtime=runtime, id=sid, generation=1, lifetime_class="job",
            process={"state": "absent", "ready": False, "absence_proved": True},
            turn={"state": "idle"}, episode={"state": "closed", "input": "m1", "outcome": "succeeded"},
            work={"pending_inputs": 0, "wake": "none", "retry": False, "running": 0, "tasks": [],
                  "coverage": "complete", "native_idle": True},
            schedule={"coverage": "complete", "calls": [], "denied": 0},
            store={"kind": skind, "identity": "fixture"},
        )
        assert other["account"] is None
        assert sc.may_send(other) == {"ok": True, "code": None, "resume": True}


# ------------------------------------------------------------------ N10 source scan & refused-admission spy


def test_n10_single_spawn_authority_and_no_script_execs_agy():
    scripts_dir = Path(__file__).resolve().parent
    agy_src = (scripts_dir / "claude_headless" / "antigravity.py").read_text(encoding="utf-8")
    tree = ast.parse(agy_src)

    # channels.spawn and channels.spawn_pipes are called ONLY inside Native.setup
    spawn_callers = []
    native_ctors = []

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.stack = []

        def visit_ClassDef(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_FunctionDef(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            func = node.func
            if (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                    and func.value.id == "channels" and func.attr in ("spawn", "spawn_pipes")):
                spawn_callers.append((".".join(self.stack), func.attr))
            if isinstance(func, ast.Name) and func.id == "Native":
                # Native(self, record, binding, lock_fd) — binding is arg index 2
                has_binding = len(node.args) >= 3 and not (
                    isinstance(node.args[2], ast.Constant) and node.args[2].value is None)
                if has_binding:
                    native_ctors.append(".".join(self.stack))
            self.generic_visit(node)

    Visitor().visit(tree)
    assert spawn_callers == [("Native.setup", "spawn"), ("Native.setup", "spawn_pipes")]
    assert set(native_ctors) == {"Runtime.launch", "Runtime.fork", "Runtime._attach"}

    # oc_neon_switch.py NEVER imports or calls subprocess or executes agy
    switch_src = (scripts_dir / "oc_neon_switch.py").read_text(encoding="utf-8")
    switch_tree = ast.parse(switch_src)
    for node in ast.walk(switch_tree):
        if isinstance(node, ast.Import):
            assert all(alias.name != "subprocess" for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "subprocess"


def test_n10_refused_admission_spy_never_calls_native_setup(tmp_path, monkeypatch):
    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        setup_called = []
        real_setup = Native.setup

        async def spy_setup(self):
            setup_called.append(self.sid)
            return await real_setup(self)

        monkeypatch.setattr(Native, "setup", spy_setup)
        try:
            # Gate is closed on startup -> launch refused before Native.setup
            with pytest.raises(HostError) as exc:
                await rig.launch()
            assert exc.value.code == errors.NEON_GATE_CLOSED
            assert setup_called == []
            assert rig.host.antigravity.sessions == {}
        finally:
            await rig.finish()

    asyncio.run(scenario())


def test_h2_6_seam_hooks_save_for_drain_and_first_read_for_open(tmp_path, monkeypatch):
    """When H2.6 exports save_for_drain and first_read_for_open on oc_usage_neon, Runtime calls them with exact kwargs."""
    import oc_usage_neon

    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        try:
            rt = rig.host.antigravity
            rt.quota_save_hook = None
            rt.quota_open_hook = None
            seen_drain = []
            seen_open = []

            def fake_save_for_drain(*, now=None, cache_dir=None, login_account=None):
                seen_drain.append(login_account() if callable(login_account) else login_account)
                return {"ok": True, "saved": True, "identity": sha_id(EMAIL_A), "label": "neon:personal"}

            def fake_first_read_for_open(*, expected_account, token=None, now=None, cache_dir=None,
                                         run=None, login_account=None, host=None):
                payload = run()
                seen_open.append((expected_account, login_account(), "command" in payload))
                return {"ok": True, "code": None}

            monkeypatch.setattr(oc_usage_neon, "save_for_drain", fake_save_for_drain, raising=False)
            monkeypatch.setattr(oc_usage_neon, "first_read_for_open", fake_first_read_for_open, raising=False)

            await rig.open_gate("neon:personal")
            assert seen_open == [("neon:personal", {"identity": sha_id(EMAIL_A), "label": "neon:personal"}, True)]

            await rig.client.acall("drain", runtime="neon", decider=sc.decider("dan", "seam-test"))
            assert seen_drain == [{"identity": sha_id(EMAIL_A), "label": "neon:personal"}]
        finally:
            await rig.finish()

    asyncio.run(scenario())
