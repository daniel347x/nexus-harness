"""Locked F1 rev 4 cases 33-39: real Room reads and the real resume owners."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from claude_headless import accounts, host as host_mod, launch
from engine import room as room_mod
from engine.room import Room
from engine.state import messages
import oc_backend
import oc_login_watch as watch
import oc_seat
from test_oc_login_watch import (
    EMAIL_A, EMAIL_B, ID_A, ID_B, SCOPE_A, SCOPE_B, NOW, _setup_env, _auth,
    _bound_ok, _bound_401, _seed_session, _select, _attest_login_job,
)


def seed_active(store, cfg, sid, *, role="worker", stop="waiting", process="alive", **fields):
    _seed_session(store, cfg, sid, role="worker" if role == "manager_fork" else role,
                  login_id=ID_A, login_dir="default", login_scope=SCOPE_A)
    if role == "manager_fork":
        fields["role"] = role
    fields = {"pid": 99001 if process == "gone" else 1001, "pid_start": 1, "stop_kind": stop,
              "model": "anthropic/claude-opus-5-5", **fields}
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET " + ", ".join(f"{k} = ?" for k in fields) + " WHERE id = ?",
                   (*fields.values(), sid))


def run(store, reg, cfg, folder_b, **kwargs):
    return watch.run_once(
        store=store, now=NOW, registry_file=reg, config_path=cfg,
        auth_reader=lambda d: _auth(EMAIL_A if d is None else EMAIL_B),
        bound_reader=lambda d, **kw: _bound_401() if d is None else _bound_ok(SCOPE_B),
        **kwargs,
    )


@pytest.mark.parametrize("tier", ["soft", "hard", "refused", "grant_expired"])
def test_rev4_c35_tiers_and_first_class_eligibility(tmp_path, monkeypatch, tier):
    store, reg, cfg, folder_b = _setup_env(tmp_path)
    monkeypatch.setattr(room_mod, "read_process", lambda pid, *a: "gone" if pid == 99001 else "alive")
    moved, notices = [], []
    with store:
        _select(store, label="work", config_dir=folder_b, ident=ID_B, scope=SCOPE_B)
        for sid, kw in [
            ("waiting", {}), ("halted", {"stop": "halted"}),
            ("owed", {"stop": "done"}), ("due", {"stop": "done"}),
            ("standing", {"role": "standing", "stop": "done", "seat": "role:inbox", "holds_seat": 1}),
            ("manager", {"role": "manager"}), ("manager-sub", {"role": "manager_sub"}),
            ("superseded", {"seat": "role:desk", "holds_seat": 0}),
            ("finished-fork", {"role": "manager_fork", "stop": "done"}),
            ("idle-base", {"role": "base", "stop": "done"}),
            ("gone", {"process": "gone"}), ("sealed", {}),
        ]:
            seed_active(store, cfg, "cc-" + sid, **kw)
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:SEALED]', 'full', 'sealed')")
            tx.execute("UPDATE sessions SET program = '[ap:SEALED]' WHERE id = 'cc-sealed'")
            owed, _ = messages.insert_message(
                tx, kind="steer", sender="cc-manager", to="cc-owed", body="Continue the owed task.",
                delivery="queue", record=None, reply_to=None, supersedes=None, carry_of=None,
                wake="now", door=None, key="test:owed",
            )
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'cc-owed', generation = 1, passed_seq = 1 WHERE id = ?",
                       (owed["id"],))
            messages.insert_message(
                tx, kind="steer", sender="cc-manager", to="cc-due", body="The waiting task is due.",
                delivery="queue", record=None, reply_to=None, supersedes=None, carry_of=None,
                wake="now", door=None, key="test:due",
            )
        def bound(d, **kw):
            if d is not None:
                return _bound_ok(SCOPE_B)
            if tier == "refused":
                return _bound_401()
            if tier == "grant_expired":
                return {**_bound_401(), "auth_refused": False, "access": "grant_expired"}
            return _bound_ok(SCOPE_A, seven_day=99 if tier == "soft" else 100)
        result = watch.run_once(
            store=store, now=NOW, registry_file=reg, config_path=cfg,
            auth_reader=lambda d: _auth(EMAIL_A if d is None else EMAIL_B), bound_reader=bound,
            resume_caller=lambda **kw: moved.append(kw) or {"generation": 2},
            mail_sender=lambda **kw: notices.append(kw) or {"ok": True},
        )
        assert {x["session"] for x in moved} == (
            set() if tier == "soft" else {"cc-waiting", "cc-halted", "cc-owed", "cc-due", "cc-standing"}
        )
        assert not any("first_input" in item for item in moved)
        if tier == "grant_expired":
            assert any(row["reason"] == "grant_expired" for row in result["recoveries"])
        if tier != "soft":
            assert any("cc-manager-sub" in item["body"] for item in notices)


def test_rev4_c34_resume_contract_uses_real_dispatch_and_no_extra_input(tmp_path, monkeypatch):
    from host_contract import ContractHost
    _attest_login_job(tmp_path, monkeypatch)
    store, reg, cfg, _ = _setup_env(tmp_path)
    with store:
        seed_active(store, cfg, "cc-contract")
        transport = ContractHost({"resume": {"generation": 2}})
        before = [dict(row) for row in store.read("SELECT * FROM messages")]
        watch._default_u2p5_resume(
            session="cc-contract", expect_login=ID_A, expect_generation=1,
            store=store, room=Room(store), host=transport, env={},
        )
        assert transport.reached == [("resume", {
            "execution_id": "cc-contract", "expect_login": ID_A, "expect_generation": 1,
            "live_replacement": True, "attested_peer": None,
        })]
        assert [dict(row) for row in store.read("SELECT * FROM messages")] == before


def test_rev4_c36_manager_sub_is_not_a_login_resume_target(tmp_path, monkeypatch):
    from host_contract import ContractHost
    _attest_login_job(tmp_path, monkeypatch)
    store, reg, cfg, _ = _setup_env(tmp_path)
    with store:
        seed_active(store, cfg, "cc-sub", role="manager_sub")
        transport = ContractHost()
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.resume_session("cc-sub", attested_actor=True, store=store, room=Room(store), host=transport, env={})
        assert exc.value.code == "no_authority" and transport.reached == []


def test_rev4_c37_selected_login_switches_before_other_login_moves(tmp_path, monkeypatch):
    store, reg, cfg, folder_b = _setup_env(tmp_path)
    third = tmp_path / "third"
    third.mkdir()
    email_c, scope_c = "third@example.invalid", "acct-c/org-c"
    id_c = accounts.email_identity(email_c)
    raw = json.loads(reg.read_text())
    # Non-selected work deliberately precedes the selected personal login.
    raw["emails"] = {"work": EMAIL_B, "personal": EMAIL_A, "third": email_c}
    raw["scopes"]["third"] = scope_c
    raw["folders"]["third"] = str(third)
    raw["directories"].append(str(third))
    reg.write_text(json.dumps(raw))
    events = []
    monkeypatch.setattr(room_mod, "read_process", lambda *a: "alive")
    with store:
        _select(store, label="personal", config_dir="default", ident=ID_A, scope=SCOPE_A)
        _seed_session(store, cfg, "cc-work", role="worker", login_id=ID_B, login_dir=folder_b, login_scope=SCOPE_B)
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind = 'waiting', pid = 1001, pid_start = 1 WHERE id = 'cc-work'")
        def select(**kw):
            events.append(("switch", kw["label"]))
            _select(store, label="third", config_dir=str(third), ident=id_c, scope=scope_c, version=2)
            return {"outcome": "committed"}
        def resume(**kw):
            events.append(("resume", Room(store).login_selection()["data"]["label"]))
            return {"generation": 2}
        watch.run_once(
            store=store, now=NOW, registry_file=reg, config_path=cfg,
            auth_reader=lambda d: _auth(email_c if d == str(third) else EMAIL_A if d is None else EMAIL_B),
            bound_reader=lambda d, **kw: _bound_ok(scope_c) if d == str(third) else _bound_401(),
            use_account_caller=select, resume_caller=resume, mail_sender=lambda **kw: {},
        )
        assert events == [("switch", "third"), ("resume", "third")]


@pytest.mark.parametrize("code", ["selection_moved", "transition_in_progress"])
def test_rev4_c38_live_seat_error_is_structured_and_moves_nothing(tmp_path, monkeypatch, code):
    store, reg, cfg, folder_b = _setup_env(tmp_path)
    moved, notices = [], []
    monkeypatch.setattr(room_mod, "read_process", lambda *a: "alive")
    with store:
        _select(store, label="personal", config_dir="default", ident=ID_A, scope=SCOPE_A, version=4)
        seed_active(store, cfg, "cc-waiting")
        def refuse(**kw):
            raise oc_backend.SeatError("Private structured switch refusal.", 1, code=code)
        result = run(
            store, reg, cfg, folder_b, use_account_caller=refuse,
            resume_caller=lambda **kw: moved.append(kw), mail_sender=lambda **kw: notices.append(kw) or {},
        )
        assert moved == [] and result["recoveries"][0]["code"] == code
        assert any(item["key"] == f"login-recover:personal:switch-refused:{code}:v4" for item in notices)


def test_rev4_c39_notice_epochs_manager_sets_and_distinct_outcomes(tmp_path, monkeypatch):
    from _test_u3_host_fixture import ensure_union_schemas
    _attest_login_job(tmp_path, monkeypatch)
    store, reg, cfg, folder_b = _setup_env(tmp_path)
    ensure_union_schemas(store)
    monkeypatch.setattr(room_mod, "read_process", lambda *a: "alive")
    with store:
        _select(store, label="work", config_dir=folder_b, ident=ID_B, scope=SCOPE_B)
        signed_kwargs = dict(
            store=store, registry_file=reg, config_path=cfg,
            auth_reader=lambda d: _auth(EMAIL_A, logged_in=False) if d is None else _auth(EMAIL_B),
            bound_reader=lambda d, **kw: _bound_ok(SCOPE_B),
        )
        before_midnight = NOW - NOW % 86400 + 86390
        watch.run_once(now=before_midnight, **signed_kwargs)
        watch.run_once(now=before_midnight + 20, **signed_kwargs)
        rows = store.read("SELECT key FROM messages WHERE key LIKE 'login-recover:personal:signed-out:%'")
        assert [r["key"] for r in rows] == ["login-recover:personal:signed-out:enrolled"]
        signin = accounts.record_signin("personal", store=store, now=before_midnight + 21)
        watch.run_once(now=before_midnight + 22, **signed_kwargs)
        rows = store.read("SELECT key FROM messages WHERE key LIKE 'login-recover:personal:signed-out:%'")
        assert len(rows) == 2 and any(signin["signed_in_at"] in r["key"] for r in rows)
        seed_active(store, cfg, "cc-manager", role="manager")
        seed_active(store, cfg, "cc-retry")
        def refuse(**kw):
            raise oc_backend.SeatError("Host is unavailable.", 1, code="host_unavailable")
        run(store, reg, cfg, folder_b, resume_caller=refuse)
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET generation = 2 WHERE id = 'cc-manager'")
        run(store, reg, cfg, folder_b, resume_caller=lambda **kw: {"generation": 2})
        keys = [r["key"] for r in store.read("SELECT key FROM messages")]
        assert "login-recover:personal:cc-retry:1:failed:host_unavailable" in keys
        assert "login-recover:personal:cc-retry:1:moved" in keys
        assert any("managers:expired:cc-manager@1" in k for k in keys)
        assert any("managers:expired:cc-manager@2" in k for k in keys)


def test_rev4_c33_real_watch_live_replacement_carries_and_same_file_hook(tmp_path, monkeypatch):
    from test_claude_start_f1_preflight import (
        _RunningHost, _open_full_engine, _stage_workflowy_config, _write_oc_config, _write_fake_cli,
        _seed_selection, _auth_ok, _usage_payload, _profile_payload,
        EMAIL_A as A, EMAIL_B as B, ID_A as IA, ID_B as IB, SCOPE_A as SA, SCOPE_B as SB,
        ACCT_A, ACCT_B, ORG_A, ORG_B,
    )
    _attest_login_job(tmp_path, monkeypatch)
    _stage_workflowy_config(tmp_path, monkeypatch)
    # Only this test's real frontend is in the private population. Its pidfd stop and drain remain real.
    monkeypatch.setattr(host_mod.close_task.census, "by_binding",
                        lambda *args, **kwargs: {"processes": [], "unknown_proc_entries": []})
    cfg = _write_oc_config(tmp_path)
    raw_cfg = json.loads(cfg.read_text())
    raw_cfg.update(claude_login_warn_lead_s=86400, claude_signin_reminder_days=7)
    cfg.write_text(json.dumps(raw_cfg))
    a, b = tmp_path / "login-a", tmp_path / "login-b"
    canonical = tmp_path / "canonical/projects/slug"
    canonical.mkdir(parents=True)
    for folder in (a, b):
        folder.mkdir()
        (folder / "projects").symlink_to(canonical.parent, target_is_directory=True)
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps({
        "emails": {"alpha": A, "beta": B}, "scopes": {"alpha": SA, "beta": SB},
        "folders": {"alpha": str(a), "beta": str(b)}, "directories": [str(a), str(b)],
    }))
    fake_cli = _write_fake_cli(
        tmp_path, record_file=tmp_path / "native-record.json",
        email_by_dir={str(a): (A, ORG_A), str(b): (B, ORG_B)}, default_email_org=(A, ORG_A),
    )
    monkeypatch.setattr(launch, "CLI", str(fake_cli))
    def read_auth(d):
        return _auth_ok(A, ACCT_A) if d == str(a) else _auth_ok(B, ACCT_B)
    def healthy(d, **kw):
        email, scope = (A, SA) if d == str(a) else (B, SB)
        return {"ok": True, "profile_ok": True, "usage_ok": True, "scope": scope,
                "profile_identity": accounts.email_identity(email), "usage": _usage_payload()}
    with _open_full_engine(tmp_path) as store:
        _seed_selection(store, label="alpha", config_dir=str(a), identity=IA, scope=SA)
        with _RunningHost(host_root=tmp_path / "host", engine_store=store, auth_reader=read_auth,
                          bound_usage_reader=healthy, f1_config_path=cfg) as rh:
            launched = rh.client().call(
                "launch", cwd=str(tmp_path), model="anthropic/claude-opus-5-5", effort="high",
                role="worker", system_prompt="Private live replacement proof.", await_confirmation=True,
            )
            sid = launched["execution_id"]
            first = rh.await_initialized(sid)
            transcript = canonical / f"{first.sid}.jsonl"
            transcript.touch()
            path_a = str(a / f"projects/slug/{first.sid}.jsonl")
            path_b = str(b / f"projects/slug/{first.sid}.jsonl")
            async def hook(sess, path):
                await sess._handle_hook_callback({
                    "type": "control_request", "request_id": "path-proof", "request": {
                        "subtype": "hook_callback", "callback_id": "transcript-path-guard",
                        "input": {"hook_event_name": "UserPromptSubmit", "session_id": sess.sid,
                                  "transcript_path": path, "cwd": str(tmp_path)},
                    },
                })
            rh.run_coro(hook(first, path_a))
            with store.write("state") as tx:
                original, _ = messages.insert_message(
                    tx, kind="steer", sender=sid, to=sid, body="Finish this exact input.",
                    delivery="queue", record=None, reply_to=None, supersedes=None, carry_of=None,
                    wake="now", door=None, key="test:live-carry",
                )
                tx.execute("UPDATE messages SET state = 'passed', passed_to = ?, generation = 1, passed_seq = 1 WHERE id = ?",
                           (sid, original["id"]))
            _seed_selection(store, label="beta", config_dir=str(b), identity=IB, scope=SB, version=2)
            result = watch.run_once(
                store=store, now=NOW, registry_file=reg, config_path=cfg, auth_reader=read_auth,
                bound_reader=lambda d, **kw: _bound_401() if d == str(a) else healthy(d),
                resume_caller=lambda **kw: watch._default_u2p5_resume(
                    store=store, room=Room.over(store), host=rh.client(), env={}, **kw,
                ),
                mail_sender=lambda **kw: {},
            )
            assert not result["recoveries"][0]["errors"], json.dumps(result["recoveries"][0]["errors"])
            assert result["recoveries"][0]["moved"], result["recoveries"]
            assert result["recoveries"][0]["moved"][0]["session"] == sid
            second = rh.await_initialized(sid)
            assert second.generation == 2 and second.process.returncode is None
            rh.run_coro(hook(second, path_b))
            assert second.process.returncode is None
            saved = Room.over(store).session(sid, live=False)["data"]
            assert saved["login"] == IB and saved["transcript_path"] == path_a
            assert store.read("SELECT id FROM messages WHERE key = ?", (f"carry:{original['id']}",))
            assert not store.read("SELECT id FROM messages WHERE key = ?", (f"login-recover:{sid}:1:input",))
