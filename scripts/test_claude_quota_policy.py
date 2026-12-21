"""Subscription policy proofs through real Claude admission, resume, fork and writer paths."""
from __future__ import annotations

from contextlib import contextmanager
from functools import partial
import json
import sys
from pathlib import Path

import pytest

import test_claude_start_f1_preflight as f1
from claude_headless import accounts, launch as launch_mod
from claude_headless.client import HostError
from engine import identity
from engine.room import Room
import oc_seat
import oc_backend
import oc_login_watch

PANE = str(Path(__file__).resolve().parents[1] / "transcription-pane")
if PANE not in sys.path:
    sys.path.insert(0, PANE)
import note_writer


@contextmanager
def running(tmp_path, monkeypatch):
    """Use the production host and IPC, substituting only credentials and the native child."""
    f1._stage_workflowy_config(tmp_path, monkeypatch)
    cfg = f1._write_oc_config(tmp_path)
    cwd = tmp_path / "work"
    cwd.mkdir()
    login = tmp_path / "claude-alpha"
    login.mkdir()
    peer_login = tmp_path / "claude-beta"
    peer_login.mkdir()
    fake = f1._write_fake_cli(
        tmp_path, record_file=tmp_path / "child.json",
        email_by_dir={str(login): (f1.EMAIL_A, f1.ORG_A), str(peer_login): (f1.EMAIL_B, f1.ORG_B)},
        default_email_org=(f1.EMAIL_A, f1.ORG_A),
    )
    monkeypatch.setattr(launch_mod, "CLI", str(fake))
    facts = {"weekly": 98.0, "hourly": 10.0, "extra": True, "peer_weekly": 20.0}

    def bound(_folder, *, login_expires_at):
        peer = _folder == str(peer_login)
        return {
            "ok": True, "profile_ok": True, "usage_ok": True, "auth_refused": False,
            "scope": f1.SCOPE_B if peer else f1.SCOPE_A,
            "usage": f1._usage_payload(facts["peer_weekly"] if peer else facts["weekly"],
                                      facts["hourly"], extra_enabled=facts["extra"]),
        }

    store = f1._open_full_engine(tmp_path)
    f1._seed_selection(
        store, label="alpha", config_dir=str(login), identity=f1.ID_A, scope=f1.SCOPE_A,
    )
    try:
        with f1._RunningHost(
            host_root=tmp_path / "host", engine_store=store,
            auth_reader=lambda d: f1._auth_ok(f1.EMAIL_B, f1.ACCT_B)
            if d == str(peer_login) else f1._auth_ok(f1.EMAIL_A, f1.ACCT_A),
            bound_usage_reader=bound, f1_config_path=cfg,
        ) as host:
            yield store, host, facts, cfg, cwd
    finally:
        store.close()


def launch(host, cwd, role):
    return host.client().call(
        "launch", cwd=str(cwd), model="anthropic/claude-opus-5-5",
        effort="high", system_prompt="Quota policy fixture.", role=role,
        await_confirmation=True,
    )["execution_id"]


def test_live_one_percent_replay_through_host_launch(tmp_path, monkeypatch):
    """Replay the reported payload through production IPC, F1 and launch admission."""
    with running(tmp_path, monkeypatch) as (store, host, facts, cfg, cwd):
        usage = {
            "seven_day": {
                "utilization": 1.0, "utilization_precise": 0.6,
                "resets_at": "2026-12-27T07:00:00+00:00",
            },
            "five_hour": None,
            "limits": [
                {"kind": "weekly_all", "percent": 1, "percent_precise": 0.6},
                {"kind": "weekly_scoped", "percent": 0, "percent_precise": 0.0},
            ],
            "extra_usage": {"is_enabled": False},
        }
        host.host.bound_usage_reader = lambda _folder, *, login_expires_at: {
            "ok": True, "profile_ok": True, "usage_ok": True, "auth_refused": False,
            "scope": f1.SCOPE_A, "usage": usage,
        }
        sid = launch(host, cwd, "worker")
        metrics = accounts.parse_usage_metrics(usage)
        assert metrics["seven_day_utilization"] == 0.01
        assert metrics["max_window_utilization"] == 0.01
        host.stop_and_drain(sid, 1)


@pytest.mark.parametrize("role", ["manager", "manager_sub"])
def test_manager_admission_and_resume_are_subscription_only(tmp_path, monkeypatch, role):
    with running(tmp_path, monkeypatch) as (store, host, facts, cfg, cwd):
        _, caller_env = f1._seed_caller(store)
        sid = launch(host, cwd, role)
        host.stop_and_drain(sid, 1)
        resumed = oc_seat.resume_session(
            sid, store=store, room=Room(store), host=host.client(), env=caller_env,
        )
        assert resumed["generation"] == 2
        host.await_initialized(sid)
        host.stop_and_drain(sid, 2)
        # Manager conversations have their own line (MANAGER_SEVEN_DAY_LIMIT = None): no usage percent refuses them.
        for weekly, hourly in [(99.0, 10.0), (98.9999, 100.0), (100.0, 100.0)]:
            facts.update(weekly=weekly, hourly=hourly, extra=False)
            sid2 = launch(host, cwd, role)
            host.stop_and_drain(sid2, 1)


def test_manager_fork_keeps_parent_at_98_and_refuses_extra_at_99(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (store, host, facts, cfg, cwd):
        parent = launch(host, cwd, "manager")
        native = host.host.sessions[parent.removeprefix("cc-")]
        env = {
            "CC_CONTEXT_EXECUTION_ID": parent,
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": native.binding,
        }
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET context_tokens = 10, context_window = 1000 WHERE id = ?", (parent,))
        f1._seed_selection(
            store, label="beta", config_dir=str(tmp_path / "claude-beta"),
            identity=f1.ID_B, scope=f1.SCOPE_B, version=2,
        )
        out = oc_seat.start_manager_fork(
            title="Quota fork fixture", no_wait=True, environ=env,
            store=store, room=Room(store), host=host.client(), config_path=cfg,
        )
        fork = out["session"]
        host.await_initialized(fork)
        row = Room(store).session(fork, live=False)["data"]
        assert row["role"] == "manager_fork" and row["login"] == f1.ID_A
        assert "parent_login_not_kept" not in out
        host.stop_and_drain(fork, 1)
        _, primary_env = f1._seed_caller(store)
        resumed = oc_seat.resume_session(
            fork, store=store, room=Room(store), host=host.client(), env=primary_env,
        )
        assert "parent_login_not_kept" not in resumed["reply"]
        host.await_initialized(fork)
        host.stop_and_drain(fork, 2)
        facts["weekly"] = 99.0
        facts["peer_weekly"] = 99.0
        with pytest.raises(HostError) as exc:
            oc_seat.start_manager_fork(
                title="Quota refused fixture", no_wait=True, environ=env,
                store=store, room=Room(store), host=host.client(), config_path=cfg,
            )
        assert exc.value.code == "quota_exhausted"


@pytest.mark.parametrize("weekly, hourly, admitted", [
    (97.0, 10.0, True), (98.9999, 10.0, True),
    (99.0, 10.0, False), (98.0, 100.0, False),
])
@pytest.mark.parametrize("extra", [False, True])
def test_real_note_writer_uses_explicit_attested_act(tmp_path, monkeypatch, weekly, hourly, admitted, extra):
    monkeypatch.setattr(identity, "attested_unit", lambda **_: ("app", "oc-manager-app"))
    peer_calls = []

    def attest_peer(_peer, *, required_act=None, **_):
        peer_calls.append(required_act)
        return "app", "oc-manager-app"

    monkeypatch.setattr(identity, "attested_peer_unit", attest_peer)
    with running(tmp_path, monkeypatch) as (store, host, facts, cfg, cwd):
        facts.update(weekly=weekly, hourly=hourly, extra=extra)
        args = dict(
            system="Polish the supplied words.", user="A private fixture.",
            model="claude-opus-5-5", effort="high", operation_id="quota-writer",
            door="paired:fixture", store=store, room=Room(store),
            host=oc_backend.HostConnection(host.sock_path), env={}, cwd=str(cwd),
        )
        if not admitted:
            with pytest.raises(note_writer.WriterError) as exc:
                note_writer.admitted_start(**args)
            assert exc.value.detail_code == "quota_exhausted"
        else:
            reply = note_writer.admitted_start(**args)
            row = Room(store).session(reply.session, live=False)["data"]
            assert row["app_act"] == "note_writer"
            assert peer_calls == ["note_writer"]
            # Lifecycle [ap:40QKKD] rev 5 §4.1/§5.3 (read through Room, §2.2): the sealed one-shot writer's
            # act-stop in dispatch_two_tx replaces the retired birth-time close flag; nothing purged it.
            assert (row["live_state"], row["ended_by_act"]) == ("stopped", True)
            assert row["stop_act_generation"] == row["generation"]
            assert row["purge_state"] is None
        # A non-App writer has the same code and sealed_writer mode, but no attested act.
        if weekly >= 0.97:
            args.update(door=None, operation_id="ordinary-writer")
            facts["extra"] = False
            _, args["env"] = f1._seed_caller(store)
            with pytest.raises(note_writer.WriterError) as exc:
                note_writer.admitted_start(**args)
            assert exc.value.detail_code == "quota_exhausted"


def test_unattested_ipc_cannot_claim_note_writer(tmp_path, monkeypatch):
    from engine.identity import IdentityRefused

    def refuse(*_, **__):
        raise IdentityRefused("not_attested", "The peer is not the App.")

    monkeypatch.setattr(identity, "attested_peer_unit", refuse)
    with running(tmp_path, monkeypatch) as (store, host, facts, cfg, cwd):
        with pytest.raises(HostError) as exc:
            host.client().call(
                "launch", cwd=str(cwd), model="anthropic/claude-opus-5-5",
                effort="high", system_prompt="Private fixture.", role="worker",
                app_act="note_writer",
            )
        assert exc.value.code == "not_attested"
        assert store.read("SELECT id FROM sessions") == []


def test_recorded_act_survives_resume_and_start_args_cannot_forge_it(tmp_path, monkeypatch):
    monkeypatch.setattr(identity, "attested_peer_unit", lambda *a, **kw: ("app", "oc-manager-app"))
    with running(tmp_path, monkeypatch) as (store, host, facts, cfg, cwd):
        facts["extra"] = False
        # Use an open lifetime to prove that the same birth fact survives generation admission.
        reply = host.client().call(
            "launch", cwd=str(cwd), model="anthropic/claude-opus-5-5", effort="high",
            system_prompt="Act propagation fixture.", role="worker",
            app_act="note_writer", await_confirmation=True,
        )
        sid = reply["execution_id"]
        host.stop_and_drain(sid, 1)
        _, primary_env = f1._seed_caller(store)
        oc_seat.resume_session(sid, store=store, room=Room(store), host=host.client(), env=primary_env)
        host.await_initialized(sid)
        assert Room(store).session(sid, live=False)["data"]["app_act"] == "note_writer"
        host.stop_and_drain(sid, 2)
        with pytest.raises(HostError) as exc:
            host.client().call(
                "launch", cwd=str(cwd), model="anthropic/claude-opus-5-5", effort="high",
                system_prompt="No act may be inferred.", role="worker",
                start_args={"app_act": "note_writer"},
            )
        assert exc.value.code == "quota_exhausted"


def test_login_watch_recovery_reaches_real_resume_with_recorded_act(tmp_path, monkeypatch):
    """The real watcher replaces blocked live note-writer work at 100% onto known subscription room at 98%."""
    monkeypatch.setattr(f1.host_mod.close_task.census, "by_binding",
                        lambda *args, **kwargs: {"processes": [], "unknown_proc_entries": []})
    monkeypatch.setattr(identity, "attested_peer_unit", lambda *a, **kw: ("app", "oc-manager-app"))
    with running(tmp_path, monkeypatch) as (store, host, facts, cfg, cwd):
        sid = host.client().call(
            "launch", cwd=str(cwd), model="anthropic/claude-opus-5-5", effort="high",
            system_prompt="Watch recovery fixture.", role="worker",
            app_act="note_writer", await_confirmation=True,
        )["execution_id"]
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind = 'waiting' WHERE id = ?", (sid,))
        facts.update(weekly=100.0, peer_weekly=98.0, extra=True)
        peer_dir = str(tmp_path / "claude-beta")
        f1._seed_selection(store, label="beta", config_dir=peer_dir,
                           identity=f1.ID_B, scope=f1.SCOPE_B, version=2)
        registry = tmp_path / "registry.json"
        registry.write_text(json.dumps({
            "emails": {"alpha": f1.EMAIL_A, "beta": f1.EMAIL_B},
            "directories": [str(tmp_path / "claude-alpha"), peer_dir],
            "scopes": {"alpha": f1.SCOPE_A, "beta": f1.SCOPE_B},
            "folders": {"alpha": str(tmp_path / "claude-alpha"), "beta": peer_dir},
        }), encoding="utf-8")
        monkeypatch.setattr(identity, "attested_unit", lambda **kw: ("job", "oc-login-watch"))
        result = oc_login_watch.run_once(
            store=store, registry_file=registry, config_path=cfg,
            auth_reader=host.host.auth_reader, bound_reader=host.host.bound_usage_reader,
            resume_caller=partial(oc_login_watch._default_u2p5_resume, store=store, room=Room(store),
                                  host=oc_backend.HostConnection(host.sock_path), env={}),
            mail_sender=lambda **kw: {"ok": True},
        )
        moved = [move for recovery in result["recoveries"] for move in recovery["moved"]]
        assert [move["session"] for move in moved] == [sid]
        host.await_initialized(sid)
        row = Room(store).session(sid, live=False)["data"]
        assert row["generation"] == 2 and row["login"] == f1.ID_B and row["app_act"] == "note_writer"
        host.stop_and_drain(sid, 2)


@pytest.mark.parametrize("weekly, extra, admitted", [
    (96.9999, False, True), (97.0, False, False),
    (98.0, True, True), (99.0, True, True),
])
def test_ordinary_admission_keeps_current_line_and_extra_usage(tmp_path, monkeypatch, weekly, extra, admitted):
    with running(tmp_path, monkeypatch) as (store, host, facts, cfg, cwd):
        facts.update(weekly=weekly, extra=extra)
        if admitted:
            sid = launch(host, cwd, "worker")
            host.stop_and_drain(sid, 1)
        else:
            with pytest.raises(HostError) as exc:
                launch(host, cwd, "worker")
            assert exc.value.code == "quota_exhausted"


@pytest.mark.parametrize("role, app_act, limit", [
    ("manager_fork", None, 0.99), ("worker", "note_writer", 0.99),
    ("worker", None, 0.97), ("conductor_fork", None, 0.97),
])
def test_single_policy_exact_boundary_and_no_inferred_identity(role, app_act, limit):
    metrics = {"seven_day_utilization": limit, "max_window_utilization": limit, "extra_usage_room": True}
    result = accounts.subscription_eligibility(metrics, seven_day_limit=0.97, role=role, app_act=app_act)
    assert result["subscription_room"] is False
    assert result["extra_usage_room"] is (limit == 0.97)
    metrics["seven_day_utilization"] = limit - 0.000001
    result = accounts.subscription_eligibility(metrics, seven_day_limit=0.97, role=role, app_act=app_act)
    assert result["subscription_room"] is True


@pytest.mark.parametrize("role", ["manager", "manager_sub"])
def test_manager_conversations_have_no_usage_percent_line(role):
    assert accounts.MANAGER_SEVEN_DAY_LIMIT is None
    for weekly, window in [(0.99, 0.5), (1.0, 1.0)]:
        metrics = {"seven_day_utilization": weekly, "max_window_utilization": window, "extra_usage_room": True}
        result = accounts.subscription_eligibility(metrics, seven_day_limit=0.97, role=role)
        assert result["subscription_room"] is True and result["extra_usage_room"] is False
        assert result["weekly_limit"] is None
    # The general Claude limit is unchanged for other seats.
    worker = accounts.subscription_eligibility(
        {"seven_day_utilization": 0.99, "max_window_utilization": 0.5, "extra_usage_room": False},
        seven_day_limit=0.97, role="worker",
    )
    assert worker["subscription_room"] is False
