"""Unit 2 K2 private-store proofs: F3 start-client closure, birth vocabulary, CQ-1 seam, and 3-engine births.

Runs strictly against `tmp_path` (`Store.open(path, create=True)`) and `Store.memory()` with real production
`config/field_ownership.toml` (all F1/F2/F3/F4/F5/F6/F8 fillers loaded) and real `config/allocator-providers.json`.
Zero live-store, live-daemon, or network contact.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import oc_backend  # noqa: E402
import oc_client  # noqa: E402
import oc_seat  # noqa: E402
import oc_usage_api  # noqa: E402
import session_kinds  # noqa: E402
from engine import identity, state as state_pkg  # noqa: E402
from engine.alloc import schema as alloc_schema  # noqa: E402
from engine.alloc.store import Allocator  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.desk import schema as desk_schema  # noqa: E402
from engine.login import fillers as f1_fillers, schema as login_schema  # noqa: E402
from engine.mark import schema as mark_schema  # noqa: E402
from engine.neon_gate import schema as neon_gate_schema, set_gate as set_neon_gate  # noqa: E402
from engine.operations import schema as operations_schema  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.refusals import schema as refusals_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused, programs, schema as state_schema, sessions as state_sessions  # noqa: E402
from engine.store import Store  # noqa: E402
from engine.supervision import schema as supervision_schema  # noqa: E402


@pytest.fixture(autouse=True)
def _offline_instruction_entries(monkeypatch):
    """New role doctrine uses a private PUT leaf beside the native-create fakes."""
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *a, **kw: (204, None))


def _make_full_store(db_path: Path | None = None) -> tuple[Store, Room]:
    store = Store.memory() if db_path is None else Store.open(db_path, create=True)
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    operations_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    mark_schema.ensure(store)
    app_schema.ensure(store)
    desk_schema.ensure(store)
    neon_gate_schema.ensure(store)
    refusals_schema.ensure(store)
    return store, Room.over(store)


def _seed_primary_and_programs(store: Store) -> dict[str, str]:
    bind_hash = hashlib.sha256(b"k2-bind-secret").hexdigest()
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, seat, seat_number, holds_seat, covered_seq,
                program_kind, close_on_done, started_at, requested_model
            ) VALUES (
                'ses_primary', 'opencode', 'manager', 'role:primary', 1, 1, 0,
                'freestanding', 0, 100.0, 'openai/gpt-6.1-sol'
            )"""
        )
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, model, requested_model, generation, boot_id, binding_sha256,
                run_dir, cwd, effort, context_tokens, context_window, context_at,
                program_kind, close_on_done, holds_seat, covered_seq, started_at
            ) VALUES (
                'cc-mgr-parent', 'claude', 'manager', 'anthropic/claude-opus-5-5', 'anthropic/claude-opus-5-5',
                1, 'boot-k2', ?, '/tmp/k2-run', '/tmp/k2-cwd', 'high', 20000, 100000, 100.0,
                'freestanding', 0, 0, 0, 100.0
            )""",
            (bind_hash,),
        )
        programs.birth(
            tx,
            id="[ap:K2OPEN]",
            kind="full",
            title="Open K2 test program",
            started_by="ses_primary",
            excluded_families=[],
            env={"OPENCODE_SESSION_ID": "ses_primary"},
            now=100.0,
        )
        programs.birth(
            tx,
            id="[ap:K2PROT]",
            kind="full",
            title="Protected K2 test program",
            started_by="ses_primary",
            excluded_families=["rule:no_chinese"],
            env={"OPENCODE_SESSION_ID": "ses_primary"},
            now=100.0,
        )
    return {"OPENCODE_SESSION_ID": "ses_primary"}


def _seed_ladder(store: Store, *, ladder_id: str, roles: list[str], rungs: list[dict[str, Any]]) -> None:
    env = {"OPENCODE_SESSION_ID": "ses_primary"}
    norm_rungs = [
        {
            "tier": r["tier"],
            "ordinal": r["ordinal"],
            "agent": r.get("agent", ""),
            "model": r.get("model", ""),
            "effort": r.get("effort", ""),
            "account": r.get("account", ""),
            "route_pool": r.get("route_pool", ""),
            "banned": r.get("banned", 0),
        }
        for r in rungs
    ]
    with store.write("alloc") as tx:
        Allocator.create_ladder(
            tx,
            ladder_id=ladder_id,
            ladder_name=ladder_id,
            scope_kind="global",
            scope_key="",
            enabled=1,
            roles_json=roles,
            rungs=norm_rungs,
            caller="ses_primary",
            env=env,
            now=101.0,
        )


def _openrouter_bundle(
    *,
    total_credits: Any = 50.0,
    total_usage: Any = 10.0,
    limit: Any = None,
    limit_remaining: Any = None,
    key_error: str | None = None,
    credits_error: Any = None,
) -> dict[str, Any]:
    return {
        "ok": key_error is None,
        "key_error": key_error,
        "key": None if key_error else {"data": {"name": "k2-key", "limit": limit, "limit_remaining": limit_remaining}},
        "credits": None if credits_error else {"data": {"total_credits": total_credits, "total_usage": total_usage}},
        "credits_error": credits_error,
        "read_at": 1000.0,
    }


def _healthy_claude_preflight(
    config_path: Path,
    *,
    seven_day_util: float = 0.25,
    extra_enabled: bool = True,
    spend_limit_reached: bool = False,
) -> dict[str, Any]:
    email = "dan@example.com"
    ident = f1_fillers.email_identity(email)
    scope = "acct-uuid-1/org-uuid-1"
    return {
        "label": "max1",
        "login": ident,
        "login_dir": "/tmp/k2-claude-login",
        "login_scope": scope,
        "observed_scope": scope,
        "profile_ok": True,
        "usage": {
            "seven_day": {"utilization": seven_day_util * 100.0},
            "five_hour": {"utilization": 10.0},
            "extra_usage": {
                "is_enabled": extra_enabled,
                "monthly_limit": 50000,
                "used_credits": 1000,
                "spend_limit_reached": spend_limit_reached,
                "disabled_reason": None,
                "user_disabled": False,
            },
        },
        "config_path": str(config_path),
    }


def _stop_generation_reply(
    *,
    status: str = "already_absent",
    code: str | None = None,
    pids: list[int] | None = None,
    detail: str | None = None,
    scope: str = "identity_carrying_only",
) -> dict[str, Any]:
    """Build a real 7-key `close_task.stop_generation` reply dict for private-store tests."""
    return {
        "status": status,
        "code": code,
        "reason": "close",
        "pids": list(pids or []),
        "scope": scope,
        "detail": detail if detail is not None else f"{status} (test fixture)",
        "unknown_proc_entries": [],
    }


class _RealStartHost:
    """Private-store fake HostConnection that runs real `state_sessions.start` with real F1/F3 fillers."""

    def __init__(
        self,
        store: Store,
        *,
        config_path: Path,
        claude_preflight: dict[str, Any] | None = None,
        parent_login_not_kept: str | None = None,
        close_reply: dict[str, Any] | None = None,
        run_dir: Path,
        cwd: Path,
    ):
        self.store = store
        self.config_path = config_path
        self.claude_preflight = claude_preflight
        self.parent_login_not_kept = parent_login_not_kept
        self.close_reply = close_reply
        self.run_dir = run_dir
        self.cwd = cwd
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._seq = 0

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        self._seq += 1
        self.calls.append((method, params))
        if method == "antigravity":
            engine = "antigravity"
            op = params.get("operation")
            sid = f"agy-k2-{self._seq:04d}"
        else:
            engine = "claude"
            op = method
            sid = f"cc-k2-{self._seq:04d}"

        if op in ("close_session", "close"):
            return dict(self.close_reply) if self.close_reply is not None else _stop_generation_reply()
        if op not in ("launch", "fork"):
            return {"ok": True}

        core_row: dict[str, Any] = {
            "id": sid,
            "engine": engine,
            "program": params.get("program"),
            "program_kind": params.get("program_kind") or ("program" if params.get("program") else "freestanding"),
            "socket": params.get("socket_handle"),
            "parent": params.get("parent"),
            "role": params.get("role") or "worker",
            "requested_model": params.get("model"),
            "requested_ladder": params.get("requested_ladder"),
            "requested_rung": params.get("requested_rung"),
            "seat": params.get("seat"),
            "generation": 1,
            "boot_id": "boot-k2",
            "binding_sha256": hashlib.sha256(sid.encode()).hexdigest(),
            "run_dir": str(self.run_dir),
            "cwd": str(params.get("cwd") or self.cwd),
            "effort": params.get("effort") or "high",
            "close_on_done": params.get("close_on_done", 1),
            "prompt_source": params.get("prompt_source"),
        }
        if core_row["program"] is None and params.get("excluded_families") is not None:
            core_row["excluded_families"] = list(params["excluded_families"])

        pre: dict[str, Any] = {"config_path": str(self.config_path)}
        if engine == "claude":
            pre = dict(self.claude_preflight or _healthy_claude_preflight(self.config_path))

        try:
            with self.store.write(state_pkg.start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row=core_row,
                    caller_check=params.get("caller_check"),
                    require_seat=params.get("require_seat"),
                    attested_job_start=params.get("attested_job_start", False),
                    env={} if params.get("attested_job_start") else None,
                    preflight=pre,
                    start_args=params.get("start_args"),
                    native_source=params.get("source_execution_id"),
                    catalog=oc_seat.load_provider_catalog(),
                    now=200.0 + self._seq,
                )
        except StateRefused as exc:
            raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None

        reply: dict[str, Any] = {"session": sid}
        if engine == "claude" and op == "fork" and self.parent_login_not_kept is not None:
            reply["parent_login_not_kept"] = self.parent_login_not_kept
        return reply


# ------------------------------------------------------------------ 1. Pooled DeepSeek walk, passed_over & notices


def test_sessionless_meter_failure_writes_no_message(capsys):
    store, _room = _make_full_store()
    try:
        emitted = oc_seat._send_pool_meter_notices(
            store,
            pool_read={"pools": {"go": {"standing": "not known", "reason": "meter unavailable"}}},
            env={},
        )
        assert emitted == []
        assert store.read("SELECT sender FROM messages") == []
        assert "Pool meter read failed for go: meter unavailable" in capsys.readouterr().err
    finally:
        store.close()


def test_attested_job_meter_failure_records_real_sender(tmp_path, monkeypatch):
    from test_oc_standing_seat import _attest_unit

    _attest_unit(monkeypatch, tmp_path, "oc-mem-claims.service")
    store, _room = _make_full_store()
    try:
        emitted = oc_seat._send_pool_meter_notices(
            store,
            pool_read={"pools": {"go": {"standing": "not known", "reason": "meter unavailable"}}},
            env={},
            attested_job_start=True,
        )
        assert len(emitted) == 1
        assert [row["sender"] for row in store.read("SELECT sender FROM messages")] == ["job:oc-mem-claims"]
    finally:
        store.close()


@pytest.mark.parametrize("engine", ["opencode", "claude", "antigravity"])
@pytest.mark.parametrize("stop_fails", [False, True], ids=["stop succeeds", "stop fails loudly"])
def test_unseated_conductor_composed_close_and_engine_stop(tmp_path, monkeypatch, engine, stop_fails):
    import oc_launch
    from test_oc_standing_seat import _seed_session_row

    # [ap:40QKKD] rev 5 §4.1/§5.5: X22 replaces X6 on the stop act.
    # Exercise its additional declared operations module through the real F5 registry and filler.
    ownership = identity.DEFAULT_OWNERSHIP_CONFIG.read_text(encoding="utf-8")
    f5_modules = (
        'interfaces = ["X1", "X2", "X3", "X5", "X7", "X13", "X19", "X20", "X22"]\n'
        'store_modules = ["supervision"]'
    )
    assert ownership.count(f5_modules) == 1
    test_ownership = tmp_path / "field_ownership.toml"
    test_ownership.write_text(
        ownership.replace(f5_modules, f5_modules.replace(
            'store_modules = ["supervision"]', 'store_modules = ["supervision", "operations"]',
        )),
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", test_ownership)
    store, room = _make_full_store(tmp_path / "cleanup.sqlite3")
    try:
        env = _seed_primary_and_programs(store)
        _seed_session_row(store, "unseated-conductor", engine=engine, role="conductor", program="[ap:K2OPEN]")
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET parent='ses_primary' WHERE id='unseated-conductor'")
        # [ap:40QKKD] rev 5 §5.5: the stop door selects the bound X22 modules.
        modules = state_pkg.park_write_modules()
        assert {"supervision", "operations", "state"}.issubset(modules)
        events = []
        real_wait = state_sessions.wait_for_no_passing

        def wait(active_store, *, session):
            # [ap:40QKKD] rev 5 §2.2/§4.1: the act-stop commits before waiting.
            assert room.session(session, live=False)["data"]["live_state"] == "stopped"
            real_wait(active_store, session=session)
            events.append("waited")

        monkeypatch.setattr(state_sessions, "wait_for_no_passing", wait)

        def stop(stopped_engine, sid, generation, **kw):
            assert events == ["waited"]
            assert (stopped_engine, sid, generation) == (
                engine, "unseated-conductor", None if engine == "opencode" else 1,
            )
            events.append("stop attempted")
            if stop_fails:
                raise RuntimeError("The injected native engine stop failed")

        monkeypatch.setattr(oc_seat, "_stop_session_engine", stop)
        if stop_fails:
            with pytest.raises(oc_backend.SeatError, match="The injected native engine stop failed") as exc:
                oc_launch._close_unseated_session(
                    store, session_id="unseated-conductor", engine=engine, caller_id="ses_primary", env=env,
                )
            # [ap:40QKKD] rev 5 §4.1: an unstructured transport failure still refuses.
            assert exc.value.code == "close_failed"
        else:
            oc_launch._close_unseated_session(
                store, session_id="unseated-conductor", engine=engine, caller_id="ses_primary", env=env,
            )
        assert events == ["waited", "stop attempted"]
        # [ap:40QKKD] rev 5 §2.2/§4.1: the cause fact replaces the retired closer column.
        stopped = room.session("unseated-conductor", live=False)["data"]
        assert stopped["live_state"] == "stopped" and stopped["ended_by_act"] is True
    finally:
        store.close()


def test_unseated_conductor_close_refusal_is_not_swallowed():
    import oc_launch

    store, _room = _make_full_store()
    try:
        env = _seed_primary_and_programs(store)
        with pytest.raises(oc_backend.SeatError, match="missing-session") as exc:
            oc_launch._close_unseated_session(
                store, session_id="missing-session", engine="claude", caller_id="ses_primary", env=env,
            )
        assert exc.value.code == "no_session_row"
    finally:
        store.close()


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
@pytest.mark.parametrize(
    "reply,expect_ok",
    [
        (_stop_generation_reply(status="already_absent", detail="already_absent (scope emptied)"), True),
        (_stop_generation_reply(status="orphans_ended", pids=[88], detail="orphans_ended (scope emptied)"), True),
        (
            _stop_generation_reply(
                status="not_known",
                code="process_not_known",
                pids=[],
                detail="not known (witness unreadable)",
            ),
            False,
        ),
        (
            _stop_generation_reply(
                status="close_stuck",
                code="close_stuck",
                pids=[42],
                detail="close_stuck (1 pid(s) remaining)",
            ),
            False,
        ),
    ],
)
def test_unseated_conductor_surfaces_real_native_stop_generation_outcome(
    tmp_path: Path, engine: str, reply: dict[str, Any], expect_ok: bool
):
    """Rev 5 §4.1/§5.6: unseated cleanup files unsettled native stop receipts with the Desk."""
    import oc_launch
    from test_oc_standing_seat import _seed_session_row

    store, room = _make_full_store(tmp_path / "unseated_native_stop.sqlite3")
    try:
        env = _seed_primary_and_programs(store)
        sid = f"unseated-{engine}-1"
        _seed_session_row(store, sid, engine=engine, role="conductor", program="[ap:K2OPEN]")
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET parent='ses_primary' WHERE id=?", (sid,))
        host = _RealStartHost(
            store,
            config_path=tmp_path / "unused-config.json",
            close_reply=reply,
            run_dir=tmp_path / "run",
            cwd=tmp_path,
        )
        # [ap:40QKKD] rev 5 §4.1/§5.6: a structured unsettled stop returns normally.
        oc_launch._close_unseated_session(
            store, session_id=sid, engine=engine, caller_id="ses_primary", env=env, host=host,
        )
        if not expect_ok:
            code = reply.get("code")
            suffix = f":{code}" if code and code != reply["status"] else ""
            key = f"lifecycle-unsettled:{sid}:1:stop_{reply['status']}{suffix}"
            item = room.message_by_key(key)["data"]
            assert (item["kind"], item["to"], item["sender"]) == ("ask", "role:desk", "ses_primary")
            msg = item["body"]
            assert reply["status"] in msg
            assert str(reply["code"]) in msg
            assert reply["detail"] in msg
            for pid in reply["pids"]:
                assert str(pid) in msg
        # [ap:40QKKD] rev 5 §2.2/§4.1: the act-stop remains committed for every receipt.
        stopped = room.session(sid, live=False)["data"]
        assert stopped["live_state"] == "stopped" and stopped["ended_by_act"] is True
    finally:
        store.close()


def test_pooled_walk_records_pool_pool_read_prints_passed_over_and_sends_idempotent_meter_notice(
    tmp_path: Path, monkeypatch, capsys
):
    store, room = _make_full_store(tmp_path / "pooled.sqlite3")
    try:
        env = _seed_primary_and_programs(store)
        _seed_ladder(
            store,
            ladder_id="helpers-pooled",
            roles=["helper"],
            rungs=[
                {"tier": "preferred", "ordinal": 1, "agent": "quick-ds41ollama-flash"},
                {"tier": "preferred", "ordinal": 2, "agent": "quick-ds41go-flash"},
            ],
        )

        def fake_read_provider(meter_id: str, **kw: Any) -> dict[str, Any]:
            if meter_id == "ollama":
                raise oc_usage_api.ProviderError("timeout contacting ollama meter")
            if meter_id == "opencode-go":
                return {
                    "ok": True,
                    "status": "ok",
                    "windows": [
                        {"id": "5h", "percent_used": 20},
                        {"id": "weekly", "percent_used": 30},
                        {"id": "monthly", "percent_used": 15},
                    ],
                    "provider_data": {
                        "window_statuses": {"5h": "ok", "weekly": "ok", "monthly": "ok"},
                    },
                }
            raise AssertionError(f"unexpected meter {meter_id}")

        monkeypatch.setattr(oc_usage_api, "read_provider", fake_read_provider)
        created = 0

        def fake_create(**kw: Any):
            nonlocal created
            created += 1
            return (200, {"id": f"ses_ds_go_{created}"})

        monkeypatch.setattr(oc_client, "oc_create_session", fake_create)

        for idx in (1, 2):
            args = argparse.Namespace(
                fork_self=False,
                standing_role=None,
                socket=f"[ap:SCK00{idx}]",
                program="[ap:K2OPEN]",
                parent_seat=None,
                helper=True,
                agent=None,
                model=None,
                variant=None,
                ladder="helpers-pooled",
                after_refusal=None,
                fork_from=None,
                before=None,
                no_chinese=False,
                map=None,
                no_map=True,
                title=f"helper {idx}",
                row=None,
                target=None,
                no_auto_resume=False,
                keep_open=False,
                queue=False,
                no_wait=True,
                allow_gpt62=False,
                key=f"quick:pooled:{idx}",
                cwd=None,
            )
            rc = oc_seat.cmd_quick(args, store=store, room=room, env=env)
            assert rc == 0

        captured = capsys.readouterr()
        assert "(pool=ollama): not_known" in captured.err

        row = room.session("ses_ds_go_1", live=False)["data"]
        assert row["pool"] == "go"
        pr = json.loads(row["pool_read"])
        assert pr["chosen_pool"] == "go"
        assert pr["pools"]["ollama"]["standing"] == "not known"
        assert pr["pools"]["go"]["standing"] == "eligible"

        # Keyed pool-meter notice sent to role:primary ONCE (idempotent across both starts).
        notices = store.read(
            "SELECT key, kind, \"to\", delivery, sender FROM messages WHERE key LIKE 'pool-meter:ollama:%'"
        )
        assert len(notices) == 1
        assert notices[0]["kind"] == "notice"
        assert notices[0]["to"] == "role:primary"
        assert notices[0]["delivery"] == "steer"
        assert notices[0]["sender"] == "ses_primary"
    finally:
        store.close()


# ------------------------------------------------------------------ 2. OpenRouter pre-create check & F3 X1


@pytest.mark.parametrize(
    "cfg_data,bundle,expected_code",
    [
        ({}, _openrouter_bundle(total_credits=50.0, total_usage=10.0), "openrouter_config_missing"),
        ({"openrouter_min_remaining_usd": 5.0}, _openrouter_bundle(key_error="auth failed"), "openrouter_balance_not_known"),
        (
            {"openrouter_min_remaining_usd": 5.0},
            _openrouter_bundle(limit=100.0, limit_remaining=80.0, credits_error={"status": 403, "detail": "forbidden"}),
            "openrouter_credits_not_known",
        ),
        (
            {"openrouter_min_remaining_usd": 5.0},
            _openrouter_bundle(limit=100.0, limit_remaining=None),
            "openrouter_key_limit_not_known",
        ),
        (
            {"openrouter_min_remaining_usd": 20.0},
            _openrouter_bundle(total_credits=25.0, total_usage=10.0),
            "openrouter_below_minimum",
        ),
    ],
)
def test_openrouter_preflight_refuses_before_oc_create_session_with_zero_rows(
    tmp_path: Path, monkeypatch, cfg_data: dict[str, Any], bundle: dict[str, Any], expected_code: str
):
    store, room = _make_full_store(tmp_path / "or_refuse.sqlite3")
    try:
        env = _seed_primary_and_programs(store)
        cfg = tmp_path / ".oc_config.json"
        cfg.write_text(json.dumps(cfg_data), encoding="utf-8")

        create_calls = 0

        def boom_create(**kw: Any):
            nonlocal create_calls
            create_calls += 1
            return (200, {"id": "ses_should_never_exist"})

        monkeypatch.setattr(oc_client, "oc_create_session", boom_create)

        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="opencode",
                role="worker",
                program="[ap:K2OPEN]",
                socket="[ap:SCKOR1]",
                body="OpenRouter work",
                m1_key="dispatch:or:refuse",
                requested_model="openrouter/deepseek/deepseek-v4.1-flash",
                no_wait=True,
                env=env,
                catalog=oc_seat.load_provider_catalog(),
                config_path=cfg,
                openrouter_preflight_reader=lambda: bundle,
            )
        assert exc.value.code == expected_code
        assert create_calls == 0
        assert room.session("ses_should_never_exist", live=False)["code"] == "not_found"
    finally:
        store.close()


def test_openrouter_preflight_admits_above_minimum_and_records_pool_openrouter(tmp_path: Path, monkeypatch):
    store, room = _make_full_store(tmp_path / "or_admit.sqlite3")
    try:
        env = _seed_primary_and_programs(store)
        cfg = tmp_path / ".oc_config.json"
        cfg.write_text(json.dumps({"openrouter_min_remaining_usd": 5.0}), encoding="utf-8")
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: (200, {"id": "ses_or_ok"}))

        res = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="opencode",
            role="worker",
            program="[ap:K2OPEN]",
            socket="[ap:SCKOR2]",
            body="OpenRouter work",
            m1_key="dispatch:or:ok",
            requested_model="openrouter/deepseek/deepseek-v4.1-flash",
            no_wait=True,
            env=env,
            catalog=oc_seat.load_provider_catalog(),
            config_path=cfg,
            openrouter_preflight_reader=lambda: _openrouter_bundle(total_credits=50.0, total_usage=10.0),
        )
        assert res["session"] == "ses_or_ok"
        row = room.session("ses_or_ok", live=False)["data"]
        assert row["pool"] == "openrouter"
        assert row["pool_read"] is None
    finally:
        store.close()


# ------------------------------------------------------------------ 3. Kimi R17 pre-create, ladder walk, and race


def test_kimi_r17_refuses_pre_create_walks_ladder_refuses_explicit_and_handles_race(
    tmp_path: Path, monkeypatch, capsys
):
    store, room = _make_full_store(tmp_path / "kimi.sqlite3")
    try:
        env = _seed_primary_and_programs(store)
        _seed_ladder(
            store,
            ladder_id="worker-kimi-fallback",
            roles=["worker"],
            rungs=[
                {"tier": "preferred", "ordinal": 1, "agent": "kimi31-high"},
                {"tier": "acceptable", "ordinal": 1, "agent": "sol61-high"},
            ],
        )

        # [ap:40QKKD] rev 5 §2.1/§2.2: the cap counts 4 running Kimi sessions.
        with store.write("state") as tx:
            for i in range(1, 5):
                tx.execute(
                    """INSERT INTO sessions (
                        id, engine, role, pool, requested_model, program_kind,
                        close_on_done, holds_seat, covered_seq, started_at, live_state
                    ) VALUES (?, 'opencode', 'worker', 'kimi', 'kimi-code-plan-global/k3.1-pro', 'freestanding', 1, 0, 0, 110.0, 'running')""",
                    (f"ses_kimi_open_{i}",),
                )

        create_models: list[Any] = []

        def fake_create(**kw: Any):
            create_models.append(kw.get("model"))
            return (200, {"id": f"ses_created_{len(create_models)}"})

        monkeypatch.setattr(oc_client, "oc_create_session", fake_create)

        # (a) Explicit --model on Kimi refuses pool_at_limit BEFORE oc_create_session (0 native sessions, no walk).
        explicit_args = argparse.Namespace(
            agent="sol61-high",
            socket="[ap:SCKK1]",
            program="[ap:K2OPEN]",
            lead=False,
            model="kimi-code-plan-global/k3.1-pro",
            ladder="worker-kimi-fallback",
            after_refusal=None,
            variant="high",
            cwd=None,
            target=None,
            title="explicit kimi",
            no_wait=True,
            no_auto_resume=False,
            keep_open=False,
            queue=False,
            row=None,
            allow_gpt62=False,
            key="dispatch:kimi:explicit",
        )
        with pytest.raises(oc_backend.SeatError) as exc_exp:
            oc_seat.cmd_dispatch(explicit_args, store=store, room=room, env=env)
        assert exc_exp.value.code == "pool_at_limit"
        assert create_models == []

        # (b) Ladder walk hits Kimi pool_at_limit pre-create, moves on via refused -> succeeds on sol-2!
        walk_args = argparse.Namespace(**{
            **vars(explicit_args),
            "agent": None,
            "model": None,
            "key": "dispatch:kimi:walk",
            "socket": "[ap:SCKK2]",
        })
        rc = oc_seat.cmd_dispatch(walk_args, store=store, room=room, env=env)
        assert rc == 0
        assert len(create_models) == 1
        assert create_models[0]["providerID"] == "openai"
        walk_row = room.session("ses_created_1", live=False)["data"]
        assert walk_row["pool"] == "chatgpt"
        assert walk_row["requested_rung"] == "acceptable:1"
        assert "(pool=kimi): pool_at_limit" in capsys.readouterr().err

        # [ap:40QKKD] rev 5 §2.1/§2.2: stopping one row frees a slot for the race.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = 'ses_kimi_open_4'")

        interrupts: list[str] = []
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: interrupts.append(sid) or (200, {}))

        def racing_create(**kw: Any):
            with store.write("state") as tx:
                tx.execute(
                    """INSERT INTO sessions (
                        id, engine, role, pool, requested_model, program_kind,
                        close_on_done, holds_seat, covered_seq, started_at, live_state
                    ) VALUES ('ses_kimi_racer', 'opencode', 'worker', 'kimi', 'kimi-code-plan-global/k3.1-pro', 'freestanding', 1, 0, 0, 121.0, 'running')"""
                )
            return (200, {"id": "ses_kimi_post_refused"})

        monkeypatch.setattr(oc_client, "oc_create_session", racing_create)
        with pytest.raises(oc_backend.SeatError) as exc_race:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="opencode",
                role="worker",
                program="[ap:K2OPEN]",
                socket="[ap:SCKK3]",
                body="raced kimi",
                m1_key="dispatch:kimi:race",
                requested_model="kimi-code-plan-global/k3.1-pro",
                no_wait=True,
                env=env,
                catalog=oc_seat.load_provider_catalog(),
            )
        assert exc_race.value.code == "pool_at_limit"
        assert interrupts == ["ses_kimi_post_refused"]
        refused_row = room.session("ses_kimi_post_refused", live=False)["data"]
        # [ap:MTAN2E] rev 2: prospective failed-birth OpenCode rows stay stopped with stop_act_generation=NULL (ended_by_act=False).
        assert (refused_row["live_state"], refused_row["stop_act_generation"], refused_row["ended_by_act"]) == (
            "stopped", None, False,
        )
    finally:
        store.close()


# ------------------------------------------------------------------ 4. --after-refusal <S> contract


@pytest.mark.parametrize(
    "error_obj,expected_type,expected_status,expected_code",
    [
        ({"type": "provider.rate-limit", "status": 503}, "provider.rate-limit", 503, None),
        ({"type": "provider.unknown", "status": 429}, "provider.unknown", 429, None),
        ({"type": "provider.unknown", "status": 402}, "provider.unknown", 402, None),
        (
            {
                "type": "provider.invalid-request",
                "status": 400,
                "response": {"body": json.dumps({"error": {"code": "GoUsageLimitError"}})},
            },
            "provider.invalid-request",
            400,
            "GoUsageLimitError",
        ),
        (
            {
                "type": "provider.invalid-request",
                "status": 400,
                "response": {"body": "[prefill_cap_refused] prefill cap exceeded"},
            },
            "provider.invalid-request",
            400,
            "prefill_cap_refused",
        ),
    ],
)
def test_after_refusal_accepts_all_three_locked_classes_and_records_pool_read(
    tmp_path: Path, monkeypatch, error_obj: dict[str, Any], expected_type: str, expected_status: int, expected_code: str | None
):
    store, room = _make_full_store(tmp_path / "after_ok.sqlite3")
    try:
        env = _seed_primary_and_programs(store)
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, pool, requested_model, program_kind,
                    close_on_done, holds_seat, covered_seq, started_at
                ) VALUES (
                    'ses_refused_go', 'opencode', 'helper', 'go', 'opencode-go/deepseek-v4.1-flash',
                    'freestanding', 1, 0, 0, 110.0
                )"""
            )
        _seed_ladder(
            store,
            ladder_id="helpers-after",
            roles=["helper"],
            rungs=[
                {"tier": "preferred", "ordinal": 1, "agent": "quick-ds41go-flash"},
                {"tier": "acceptable", "ordinal": 1, "agent": "quick-sol61-high"},
            ],
        )
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: (200, {"id": "ses_after_winner"}))

        def fake_recent(sid: str, n: int = 1, type: str | None = None):
            assert sid == "ses_refused_go" and n == 1 and type == "assistant"
            return [{"id": "msg_err", "model": {"providerID": "opencode-go", "id": "deepseek-v4.1-flash"}, "error": error_obj}]

        args = argparse.Namespace(
            fork_self=False,
            standing_role=None,
            socket="[ap:SCKA1]",
            program="[ap:K2OPEN]",
            parent_seat=None,
            helper=True,
            agent=None,
            model=None,
            variant=None,
            ladder="helpers-after",
            after_refusal="ses_refused_go",
            fork_from=None,
            before=None,
            no_chinese=False,
            map=None,
            no_map=True,
            title="after refusal",
            row=None,
            target=None,
            no_auto_resume=False,
            keep_open=False,
            queue=False,
            no_wait=True,
            allow_gpt62=False,
            key="quick:after:ok",
            cwd=None,
        )
        rc = oc_seat.cmd_quick(args, store=store, room=room, env=env, recent_messages_fn=fake_recent)
        assert rc == 0

        # Non-pooled surviving rung STILL carries all 5 locked after-refusal keys in sessions.pool_read!
        row = room.session("ses_after_winner", live=False)["data"]
        assert row["pool"] == "chatgpt"
        pr = json.loads(row["pool_read"])
        assert pr["after_refusal_session"] == "ses_refused_go"
        assert pr["refused_pool"] == "go"
        assert pr["refused_error_type"] == expected_type
        assert pr["refused_status"] == expected_status
        assert pr["refused_provider_code"] == expected_code
    finally:
        store.close()


@pytest.mark.parametrize(
    "case_name,pool_val,recent_fn",
    [
        (
            "unmatched_400",
            "go",
            lambda sid, n=1, type=None: [
                {"model": {"providerID": "opencode-go"}, "error": {"type": "provider.invalid-request", "status": 400, "response": {"body": '{"error":{"code":"malformed_schema"}'}}}
            ],
        ),
        (
            "prose_at_capacity",
            "go",
            lambda sid, n=1, type=None: [
                {"model": {"providerID": "opencode-go"}, "error": {"type": "provider.invalid-request", "status": 400, "response": {"body": "upstream is at capacity; usage limit reached"}}}
            ],
        ),
        (
            "tool_execution",
            "go",
            lambda sid, n=1, type=None: [
                {"model": {"providerID": "opencode-go"}, "error": {"type": "tool.execution", "status": 429}}
            ],
        ),
        (
            "null_pool",
            None,
            lambda sid, n=1, type=None: [
                {"model": {"providerID": "opencode-go"}, "error": {"type": "provider.rate-limit", "status": 429}}
            ],
        ),
        (
            "missing_error",
            "go",
            lambda sid, n=1, type=None: [{"id": "msg_ok", "model": {"providerID": "opencode-go"}}],
        ),
        (
            "unreadable_opencode",
            "go",
            lambda sid, n=1, type=None: (_ for _ in ()).throw(oc_client.OpenCodeError(502, "bad-gw", "down")),
        ),
    ],
)
def test_after_refusal_rejects_unconfirmed_cases(tmp_path: Path, case_name: str, pool_val: str | None, recent_fn):
    store, room = _make_full_store(tmp_path / f"after_bad_{case_name}.sqlite3")
    try:
        _seed_primary_and_programs(store)
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, pool, requested_model, program_kind,
                    close_on_done, holds_seat, covered_seq, started_at
                ) VALUES ('ses_bad_ref', 'opencode', 'helper', ?, 'opencode-go/deepseek-v4.1-flash', 'freestanding', 1, 0, 0, 110.0)""",
                (pool_val,),
            )
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat._resolve_after_refusal(
                "ses_bad_ref",
                room=room,
                catalog=oc_seat.load_provider_catalog(),
                recent_messages_fn=recent_fn,
            )
        assert exc.value.code == "after_refusal_not_confirmed"
    finally:
        store.close()


# ------------------------------------------------------------------ 5. _run_opencode_self_fork pool carry & R17


def test_opencode_self_fork_carries_caller_pool_blocks_r17_before_fork_and_needs_no_f3_active_flag(
    tmp_path: Path, monkeypatch
):
    store, room = _make_full_store(tmp_path / "self_fork.sqlite3")
    try:
        _seed_primary_and_programs(store)
        cfg = tmp_path / ".oc_config.json"
        cfg.write_text(json.dumps({"fork_context_limit": 0.65, "max_live_manager_forks": 12}), encoding="utf-8")

        with store.write("state") as tx:
            # [ap:40QKKD] rev 5 §2.1/§2.2: the caller participates in the running pool count.
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, pool, requested_model, program_kind,
                    close_on_done, holds_seat, covered_seq, started_at, live_state
                ) VALUES ('ses_mgr_kimi', 'opencode', 'manager', 'kimi', 'kimi-code-plan-global/k3.1-pro', 'freestanding', 0, 0, 0, 110.0, 'running')"""
            )

        monkeypatch.setattr(
            oc_client,
            "oc_recent_messages",
            lambda sid, n=2, type=None: [
                {"id": "msg_now", "time": {}},
                {
                    "id": "msg_prev",
                    "time": {"completed": 1000},
                    "model": {"providerID": "kimi-code-plan-global", "id": "k3.1-pro"},
                    "tokens": {"input": 10000, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                },
            ],
        )
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "kimi-code-plan-global", "id": "k3.1-pro", "limit": {"context": 200000, "input": 100000}}],
        )
        monkeypatch.setattr(oc_client, "oc_session", lambda sid: {
            "id": sid, "location": {"directory": "/native/birth-context"},
        })

        fork_calls = 0

        def fake_fork(sid: str, before: str | None = None):
            nonlocal fork_calls
            fork_calls += 1
            return (200, {"id": f"ses_kimi_fork_{fork_calls}"})

        monkeypatch.setattr(oc_client, "oc_fork", fake_fork)

        # Admitted self-fork carries caller.pool='kimi' through real F1+F3 fillers!
        res = oc_seat.start_manager_fork(
            title="kimi fork 1",
            before="msg_now",
            no_wait=True,
            environ={"OPENCODE_SESSION_ID": "ses_mgr_kimi"},
            store=store,
            room=room,
            config_path=cfg,
            catalog=oc_seat.load_provider_catalog(),
        )
        assert res["session"] == "ses_kimi_fork_1"
        assert room.session("ses_kimi_fork_1", live=False)["data"]["pool"] == "kimi"

        # [ap:40QKKD] rev 5 §2.1/§2.2: fill the remaining 2 running Kimi slots.
        with store.write("state") as tx:
            for i in (2, 3):
                tx.execute(
                    """INSERT INTO sessions (
                        id, engine, role, pool, requested_model, program_kind,
                        close_on_done, holds_seat, covered_seq, started_at, live_state
                    ) VALUES (?, 'opencode', 'worker', 'kimi', 'kimi-code-plan-global/k3.1-pro', 'freestanding', 1, 0, 0, 115.0, 'running')""",
                    (f"ses_kimi_pad_{i}",),
                )

        # Next self-fork refuses pool_at_limit inside pre_effect_start BEFORE oc_fork is called!
        before_calls = fork_calls
        with pytest.raises(oc_backend.SeatError) as exc_lim:
            oc_seat.start_manager_fork(
                title="kimi fork blocked",
                before="msg_now",
                no_wait=True,
                environ={"OPENCODE_SESSION_ID": "ses_mgr_kimi"},
                store=store,
                room=room,
                config_path=cfg,
                catalog=oc_seat.load_provider_catalog(),
            )
        assert exc_lim.value.code == "pool_at_limit"
        assert fork_calls == before_calls
    finally:
        store.close()


# ------------------------------------------------------------------ 6. Real private-store births across all 3 engines + protections + CQ-1


def test_real_private_store_births_all_three_engines_protections_and_cq1_seam(tmp_path: Path, monkeypatch, capsys):
    db_path = tmp_path / "births.sqlite3"
    run_dir = tmp_path / "runs"
    cwd = tmp_path / "cwd"
    run_dir.mkdir()
    cwd.mkdir()
    cfg = tmp_path / ".oc_config.json"
    cfg.write_text(
        json.dumps({
            "claude_backend": "claude-code",
            "claude_max_seats": 1,
            "claude_quota_seven_day": 0.97,
            "max_live_manager_forks": 1,
            "fork_context_limit": 0.65,
            "openrouter_min_remaining_usd": 5.0,
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(oc_backend, "CONFIG_PATH", cfg)

    store, room = _make_full_store(db_path)
    try:
        env = _seed_primary_and_programs(store)
        set_neon_gate(store, state="open", expected_version=0, caller="ses_primary", env=env, now=105.0)

        # (a) OpenCode real birth (with X11 exclusion enforced on protected program).
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: (200, {"id": "ses_birth_oc"}))
        res_oc = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="opencode",
            role="worker",
            program="[ap:K2PROT]",
            socket="[ap:SCKOC1]",
            body="opencode work",
            m1_key="birth:oc:1",
            requested_model="openai/gpt-6.1-sol",
            no_wait=True,
            env=env,
            catalog=oc_seat.load_provider_catalog(),
        )
        assert res_oc["session"] == "ses_birth_oc"
        assert room.session("ses_birth_oc", live=False)["data"]["pool"] == "chatgpt"
        assert room.message(res_oc["message_id"])["data"]["to"] == "ses_birth_oc"
        assert room.message(res_oc["ring_id"])["data"]["kind"] == "ring"

        with pytest.raises(oc_backend.SeatError) as exc_x11:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="opencode",
                role="worker",
                program="[ap:K2PROT]",
                socket="[ap:SCKOC2]",
                body="blocked",
                m1_key="birth:oc:blocked",
                requested_model="opencode-go/deepseek-v4.1-flash",
                no_wait=True,
                env=env,
                catalog=oc_seat.load_provider_catalog(),
            )
        assert exc_x11.value.code == "not_proved"

        # (b) Claude real birth through injected HostConnection running real F1 X1 (seat cap, D5 quota, prompt_source, attested_job_start).
        host = _RealStartHost(
            store,
            config_path=cfg,
            claude_preflight=_healthy_claude_preflight(cfg),
            run_dir=run_dir,
            cwd=cwd,
        )
        res_cl = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="claude",
            role="worker",
            program="[ap:K2OPEN]",
            socket="[ap:SCKCL1]",
            body="claude work",
            m1_key="birth:claude:1",
            model="anthropic/claude-opus-5-5",
            requested_model="anthropic/claude-opus-5-5",
            variant="high",
            cwd=str(cwd),
            system_prompt="Quick worker prompt",
            prompt_source="deadbeef1234",
            no_wait=True,
            env=env,
            catalog=oc_seat.load_provider_catalog(),
            host=host,
        )
        cl_row = room.session(res_cl["session"], live=False)["data"]
        assert cl_row["engine"] == "claude"
        assert cl_row["prompt_source"] == "deadbeef1234"
        assert cl_row["login"] == f1_fillers.email_identity("dan@example.com")
        assert host.calls[-1][0] == "launch"
        assert host.calls[-1][1]["prompt_source"] == "deadbeef1234"

        # Dan's F1 Claude seat cap refuses second counted Claude worker at cap=1!
        with pytest.raises(oc_backend.SeatError) as exc_cap:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="claude",
                role="worker",
                program="[ap:K2OPEN]",
                socket="[ap:SCKCL2]",
                body="second claude",
                m1_key="birth:claude:2",
                model="anthropic/claude-opus-5-5",
                requested_model="anthropic/claude-opus-5-5",
                variant="high",
                cwd=str(cwd),
                no_wait=True,
                env=env,
                catalog=oc_seat.load_provider_catalog(),
                host=host,
            )
        assert exc_cap.value.code == "claude_seat_cap_reached"

        # Raise cap to 5 and verify F1 D5 quota refuses when seven_day >= 0.97 and extra_usage disabled!
        cfg.write_text(
            json.dumps({
                "claude_backend": "claude-code",
                "claude_max_seats": 5,
                "claude_quota_seven_day": 0.97,
                "max_live_manager_forks": 1,
                "fork_context_limit": 0.65,
                "openrouter_min_remaining_usd": 5.0,
            }),
            encoding="utf-8",
        )
        host.claude_preflight = _healthy_claude_preflight(cfg, seven_day_util=0.98, extra_enabled=False)
        with pytest.raises(oc_backend.SeatError) as exc_quota:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="claude",
                role="worker",
                program="[ap:K2OPEN]",
                socket="[ap:SCKCL3]",
                body="exhausted quota",
                m1_key="birth:claude:3",
                model="anthropic/claude-opus-5-5",
                requested_model="anthropic/claude-opus-5-5",
                variant="high",
                cwd=str(cwd),
                no_wait=True,
                env=env,
                catalog=oc_seat.load_provider_catalog(),
                host=host,
            )
        assert exc_quota.value.code == "quota_exhausted"

        # Restore healthy quota and prove CQ-1 Host.fork `parent_login_not_kept` verbatim printing + Manager fork limit!
        host.claude_preflight = _healthy_claude_preflight(cfg)
        host.parent_login_not_kept = "parent login not kept: no subscription room"
        mgr_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-mgr-parent",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "k2-bind-secret",
        }
        capsys.readouterr()
        fork_res = oc_seat.start_manager_fork(
            title="mgr fork 1",
            no_wait=True,
            environ=mgr_env,
            store=store,
            room=room,
            host=host,
            config_path=cfg,
            catalog=oc_seat.load_provider_catalog(),
        )
        assert fork_res["parent_login_not_kept"] == "parent login not kept: no subscription room"
        assert "parent login not kept: no subscription room" in capsys.readouterr().err

        # Second Manager self-fork hits F1 max_live_manager_forks=1!
        with pytest.raises(oc_backend.SeatError) as exc_mf:
            oc_seat.start_manager_fork(
                title="mgr fork 2",
                no_wait=True,
                environ=mgr_env,
                store=store,
                room=room,
                host=host,
                config_path=cfg,
                catalog=oc_seat.load_provider_catalog(),
            )
        assert exc_mf.value.code == "manager_fork_limit_reached"

        # (c) Antigravity / Neon real birth (open gate admitted, closed gate refused, background Neon ban enforced).
        res_neon = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="antigravity",
            role="worker",
            program="[ap:K2PROT]",
            socket="[ap:SCKNE1]",
            body="neon work",
            m1_key="birth:neon:1",
            model="antigravity/gemini-4-neon",
            requested_model="antigravity/gemini-4-neon",
            variant="xhigh",
            cwd=str(cwd),
            no_wait=True,
            env=env,
            catalog=oc_seat.load_provider_catalog(),
            host=host,
        )
        assert room.session(res_neon["session"], live=False)["data"]["engine"] == "antigravity"

        set_neon_gate(store, state="closed", expected_version=1, caller="ses_primary", env=env, now=150.0)
        with pytest.raises(oc_backend.SeatError) as exc_ng:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="antigravity",
                role="worker",
                program="[ap:K2PROT]",
                socket="[ap:SCKNE2]",
                body="neon blocked",
                m1_key="birth:neon:2",
                model="antigravity/gemini-4-neon",
                requested_model="antigravity/gemini-4-neon",
                variant="xhigh",
                cwd=str(cwd),
                no_wait=True,
                env=env,
                catalog=oc_seat.load_provider_catalog(),
                host=host,
            )
        assert exc_ng.value.code == "neon_gate_closed"

        # Background Neon ban via cmd_quick standing role.
        bg_args = argparse.Namespace(
            fork_self=False,
            standing_role="inbox",
            socket="[ap:SCKBG1]",
            program=None,
            parent_seat=None,
            helper=False,
            agent="quick-neon-xhigh",
            model="antigravity/gemini-4-neon",
            variant="xhigh",
            ladder=None,
            after_refusal=None,
            fork_from=None,
            before=None,
            no_chinese=False,
            map=None,
            no_map=True,
            title="bg neon",
            row=None,
            target=None,
            no_auto_resume=False,
            keep_open=False,
            queue=False,
            no_wait=True,
            allow_gpt62=False,
            key="birth:neon:bg",
            cwd=str(cwd),
        )
        with pytest.raises(oc_backend.SeatError) as exc_bg:
            oc_seat.cmd_quick(bg_args, store=store, room=room, host=host, env=env)
        assert exc_bg.value.code == "neon_forbidden_for_background"

        # (d) CLI parser pins CQ-1 (--login omitted everywhere) and --after-refusal on create/dispatch/quick.
        ap = oc_seat.build_parser()
        sub = next(a for a in ap._actions if hasattr(a, "choices") and isinstance(a.choices, dict))
        for name, sp in sub.choices.items():
            flags = {opt for act in sp._actions for opt in act.option_strings}
            assert "--login" not in flags, f"--login must stay omitted on {name}"
            if name in ("create", "dispatch", "quick"):
                assert "--after-refusal" in flags, f"--after-refusal missing on {name}"

        # (e) attested_job_start forwarding on Claude launch RPC.
        monkeypatch.setattr(identity, "attested_unit", lambda environ=None: ("job", "oc-engine-daily"))
        host.calls.clear()
        res_job = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="claude",
            role="worker",
            program="[ap:K2OPEN]",
            socket="[ap:SCKJB1]",
            body="scheduled job work",
            m1_key="birth:claude:job",
            model="anthropic/claude-opus-5-5",
            requested_model="anthropic/claude-opus-5-5",
            variant="high",
            cwd=str(cwd),
            no_wait=True,
            attested_job_start=True,
            env={},
            catalog=oc_seat.load_provider_catalog(),
            host=host,
        )
        assert res_job["ring_id"] is None
        assert host.calls[-1][1]["attested_job_start"] is True

        # (f) session_kinds catalog loads cleanly with zero oc_stamp import.
        assert "manager" in session_kinds.catalog()
        assert "oc_stamp" not in sys.modules
    finally:
        store.close()


# ------------------------------------------------------------------ 7. K2e sealed one-shot writer passthrough


def _write_ownership_without_note_writer(tmp_path: Path) -> Path:
    """Create a private tmp_path copy of config/field_ownership.toml removing 'note_writer' from app:oc-manager-app."""
    src = identity.DEFAULT_OWNERSHIP_CONFIG.read_text(encoding="utf-8")
    needle = ', "note_writer"'
    assert needle in src
    dst = tmp_path / "field_ownership_no_note_writer.toml"
    dst.write_text(src.replace(needle, "", 1), encoding="utf-8")
    return dst


class _SealedWriterHost:
    """Private-store fake Claude HostConnection modeling H6's extended Host.launch (@eff14bc64)."""

    def __init__(
        self,
        store: Store,
        *,
        config_path: Path,
        run_dir: Path,
        cwd: Path,
        mode: str = "ok",
    ):
        self.store = store
        self.config_path = config_path
        self.run_dir = run_dir
        self.cwd = cwd
        self.mode = mode
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._seq = 0

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        self._seq += 1
        self.calls.append((method, dict(params)))
        if method != "launch":
            raise AssertionError(f"unexpected host IPC verb {method!r}; K2e uses existing 'launch' only")
        if self.mode == "pre_row_refuse":
            raise oc_backend.SeatError(
                "❌ invalid_argument: legacy host lacks sealed_writer",
                oc_backend.EXIT_ERROR,
                error={"code": "invalid_argument", "message": "legacy host lacks sealed_writer", "extra": {}},
            )

        sid = f"cc-k2e-{self._seq:04d}"
        core_row: dict[str, Any] = {
            "id": sid,
            "engine": "claude",
            "program": params.get("program"),
            "program_kind": params.get("program_kind") or "freestanding",
            "socket": params.get("socket_handle"),
            "parent": params.get("parent"),
            "role": params.get("role") or "worker",
            "requested_model": params.get("model"),
            "requested_ladder": params.get("requested_ladder"),
            "requested_rung": params.get("requested_rung"),
            "seat": params.get("seat"),
            "generation": 1,
            "boot_id": "boot-k2e",
            "binding_sha256": hashlib.sha256(sid.encode()).hexdigest(),
            "run_dir": str(self.run_dir),
            "cwd": str(params.get("cwd") or self.cwd),
            "effort": params.get("effort") or "high",
            "close_on_done": params.get("close_on_done", 1),
            "prompt_source": params.get("prompt_source"),
        }
        pre = _healthy_claude_preflight(self.config_path)
        try:
            with self.store.write(state_pkg.start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row=core_row,
                    preflight=pre,
                    start_args=params.get("start_args"),
                    start_key=params.get("start_key"),
                    catalog=oc_seat.load_provider_catalog(),
                    now=300.0 + self._seq,
                )
        except StateRefused as exc:
            raise oc_backend.SeatError(f"❌ {exc.code}: {exc.message}", oc_backend.EXIT_ERROR, code=exc.code) from None

        if self.mode == "post_init_error":
            raise oc_backend.SeatError(
                "❌ claude_writer_error: synthetic provider failure",
                oc_backend.EXIT_ERROR,
                error={
                    "code": "claude_writer_error",
                    "message": "synthetic provider failure",
                    "extra": {"execution_id": sid, "generation": 1, "subtype": "error_during_execution"},
                },
            )
        if self.mode == "pre_init_already_closed":
            # [ap:40QKKD] rev 5 §4.1/§5.5: a failed host start records an act-stop through X22.
            with self.store.write(state_pkg.park_write_modules()) as close_tx:
                state_sessions.close_failed_start(
                    close_tx,
                    session=sid,
                    now=301.0 + self._seq,
                )
            raise oc_backend.SeatError(
                "❌ initialize_failed: init handshake failed",
                oc_backend.EXIT_ERROR,
                error={
                    "code": "initialize_failed",
                    "message": "init handshake failed",
                    "extra": {"execution_id": sid, "generation": 1},
                },
            )
        if self.mode == "missing_writer_result":
            return {"execution_id": sid, "generation": 1, "model": params.get("model"), "route_supported": True}

        reply: dict[str, Any] = {
            "execution_id": sid,
            "generation": 1,
            "model": params.get("model"),
            "route_supported": True,
        }
        if params.get("sealed_writer"):
            reply["writer_result"] = {
                "text": f"Refined: {params['one_shot_user']}",
                "model": params.get("model"),
                "account": "max1",
                "duration_ms": 420,
                "usage": {"input_tokens": 120, "output_tokens": 45},
                "is_error": False,
                "subtype": "success",
            }
        return reply


def test_k2e_sealed_writer_forwards_launch_args_skips_m1_and_closes_app_attested(tmp_path: Path, monkeypatch):
    store, room = _make_full_store(tmp_path / "k2e_happy.sqlite3")
    try:
        _seed_primary_and_programs(store)
        cfg = tmp_path / ".oc_config.json"
        cfg.write_text(
            json.dumps({"claude_max_seats": 1, "claude_quota_seven_day": 0.97, "max_live_manager_forks": 12}),
            encoding="utf-8",
        )
        run_dir = tmp_path / "run"
        cwd = tmp_path / "cwd"
        run_dir.mkdir()
        cwd.mkdir()

        monkeypatch.setattr(identity, "attested_unit", lambda environ=None: ("app", "oc-manager-app"))

        host = _SealedWriterHost(store, config_path=cfg, run_dir=run_dir, cwd=cwd, mode="ok")

        res = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="claude",
            role="worker",
            program=None,
            socket=None,
            body="Rewrite this note cleanly.",
            system_prompt="You are Dan's Refine writer.",
            model="anthropic/claude-opus-5-5",
            requested_model="anthropic/claude-opus-5-5",
            variant="high",
            close_on_done=1,
            no_auto_resume=True,
            m1_key="app:note-writer:op-123",
            attested_app_start=True,
            app_act="note_writer",
            door="paired:dan-iphone",
            sealed_writer=True,
            output_tokens=4096,
            cwd=str(cwd),
            env={},
            catalog=oc_seat.load_provider_catalog(),
            host=host,
            now=400.0,
        )

        # Single existing 'launch' verb only (zero new IPC verb, zero redundant close_session call).
        assert len(host.calls) == 1
        verb, rpc = host.calls[0]
        assert verb == "launch"
        assert rpc["sealed_writer"] is True
        assert rpc["output_tokens"] == 4096
        assert rpc["one_shot_user"] == "Rewrite this note cleanly."
        assert rpc["start_key"] == "app:note-writer:op-123"
        assert rpc["system_prompt"] == "You are Dan's Refine writer."
        assert rpc["role"] == "worker"
        assert rpc["close_on_done"] == 1
        assert rpc["parent"] is None
        assert rpc["program"] is None
        assert rpc["start_args"]["auto_resume_on_mail"] == 0

        # Return shape carries writer_result and zero M1/ring ids.
        sid = res["session"]
        assert sid == "cc-k2e-0001"
        assert res["generation"] == 1
        assert res["key"] == "app:note-writer:op-123"
        assert res["engine"] == "claude"
        assert res["deduped"] is False
        assert res["message_id"] is None
        assert res["ring_id"] is None
        assert res["writer_result"]["text"] == "Refined: Rewrite this note cleanly."
        assert res["writer_result"]["account"] == "max1"
        assert res["writer_result"]["is_error"] is False

        # [ap:40QKKD] rev 5 §5.5: X22 retires the unowed deadline; there is no M1 or dispatcher ring.
        non_deadline = store.read("SELECT id, kind, key FROM messages WHERE key NOT LIKE 'deadline:%'")
        assert non_deadline == []
        assert store.read("SELECT id FROM messages WHERE state = 'waiting'") == []

        # [ap:40QKKD] rev 5 §2.2/§4.1: App-attested cleanup records a stop and its cause.
        row = room.session(sid, live=False)["data"]
        assert row["live_state"] == "stopped"
        assert row["ended_by_act"] is True

        # Seat cap (1) is immediately freed so a second sealed call (defaulting app_act -> 'note_writer') succeeds.
        res2 = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="claude",
            role="worker",
            program=None,
            socket=None,
            body="Second note.",
            system_prompt="You are Reply.",
            model="anthropic/claude-opus-5-5",
            requested_model="anthropic/claude-opus-5-5",
            variant="high",
            close_on_done=1,
            m1_key="app:note-writer:op-124",
            attested_app_start=True,
            app_act=None,
            door="cloudflare_access:dan@example.com",
            sealed_writer=True,
            cwd=str(cwd),
            env={},
            catalog=oc_seat.load_provider_catalog(),
            host=host,
            now=405.0,
        )
        assert res2["session"] == "cc-k2e-0002"
        assert "output_tokens" not in host.calls[-1][1]
        # [ap:40QKKD] rev 5 §2.2/§4.1: the second App cleanup is also an act-stop.
        assert room.session("cc-k2e-0002", live=False)["data"]["ended_by_act"] is True
        assert store.read("SELECT id, kind, key FROM messages WHERE key NOT LIKE 'deadline:%'") == []
        assert store.read("SELECT id FROM messages WHERE state = 'waiting'") == []
    finally:
        store.close()


def test_k2e_sealed_writer_closes_row_on_host_error_and_enforces_attestation_and_x11(tmp_path: Path, monkeypatch):
    store, room = _make_full_store(tmp_path / "k2e_errors.sqlite3")
    try:
        _seed_primary_and_programs(store)
        cfg = tmp_path / ".oc_config.json"
        cfg.write_text(
            json.dumps({"claude_max_seats": 50, "claude_quota_seven_day": 0.97, "max_live_manager_forks": 12}),
            encoding="utf-8",
        )
        run_dir = tmp_path / "run"
        cwd = tmp_path / "cwd"
        run_dir.mkdir()
        cwd.mkdir()

        monkeypatch.setattr(identity, "attested_unit", lambda environ=None: ("app", "oc-manager-app"))

        # (a) Ownership TOML lacking 'note_writer' -> refuses act_not_listed with 0 host calls.
        host_ok = _SealedWriterHost(store, config_path=cfg, run_dir=run_dir, cwd=cwd, mode="ok")
        with monkeypatch.context() as mp:
            mp.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", _write_ownership_without_note_writer(tmp_path))
            with pytest.raises(oc_backend.SeatError) as exc_act:
                oc_seat.dispatch_two_tx(
                    store=store,
                    room=room,
                    engine="claude",
                    role="worker",
                    program=None,
                    socket=None,
                    body="note",
                    system_prompt="sys",
                    model="anthropic/claude-opus-5-5",
                    requested_model="anthropic/claude-opus-5-5",
                    variant="high",
                    close_on_done=1,
                    m1_key="app:note-writer:no-act",
                    attested_app_start=True,
                    app_act="note_writer",
                    door="paired:dan-iphone",
                    sealed_writer=True,
                    env={},
                    catalog=oc_seat.load_provider_catalog(),
                    host=host_ok,
                )
        assert exc_act.value.code == "act_not_listed"
        assert host_ok.calls == []

        # Remaining cases run directly against production config/field_ownership.toml (which lists 'note_writer').

        # (b) Dan door required (loopback / None refused with 0 host calls).
        for bad_door in ("loopback", None):
            with pytest.raises(oc_backend.SeatError) as exc_door:
                oc_seat.dispatch_two_tx(
                    store=store,
                    room=room,
                    engine="claude",
                    role="worker",
                    program=None,
                    socket=None,
                    body="note",
                    system_prompt="sys",
                    model="anthropic/claude-opus-5-5",
                    requested_model="anthropic/claude-opus-5-5",
                    variant="high",
                    close_on_done=1,
                    m1_key="app:note-writer:bad-door",
                    attested_app_start=True,
                    door=bad_door,
                    sealed_writer=True,
                    env={},
                    catalog=oc_seat.load_provider_catalog(),
                    host=host_ok,
                )
            assert exc_door.value.code == "dan_door_required"
        assert host_ok.calls == []

        # (c) Core X11 admission still gates sealed_writer before hitting host.
        with pytest.raises(oc_backend.SeatError) as exc_x11:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                body="note",
                system_prompt="sys",
                model="anthropic/claude-opus-5-5",
                requested_model="anthropic/claude-opus-5-5",
                variant="high",
                excluded_families=["claude"],
                close_on_done=1,
                m1_key="app:note-writer:x11-block",
                attested_app_start=True,
                door="paired:dan-iphone",
                sealed_writer=True,
                env={},
                catalog=oc_seat.load_provider_catalog(),
                host=host_ok,
            )
        assert exc_x11.value.code == "not_proved"
        assert host_ok.calls == []

        # (d) Post-init host failure: propagates claude_writer_error AND closes row via App-attested request_close in finally.
        host_err = _SealedWriterHost(store, config_path=cfg, run_dir=run_dir, cwd=cwd, mode="post_init_error")
        with pytest.raises(oc_backend.SeatError) as exc_werr:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                body="note",
                system_prompt="sys",
                model="anthropic/claude-opus-5-5",
                requested_model="anthropic/claude-opus-5-5",
                variant="high",
                close_on_done=1,
                m1_key="app:note-writer:err-1",
                attested_app_start=True,
                door="paired:dan-iphone",
                sealed_writer=True,
                output_tokens=1024,
                env={},
                catalog=oc_seat.load_provider_catalog(),
                host=host_err,
                now=410.0,
            )
        assert exc_werr.value.code == "claude_writer_error"
        err_row = room.session("cc-k2e-0001", live=False)["data"]
        # [ap:40QKKD] rev 5 §2.2/§4.1: provider failure cleanup keeps the act-stop mark.
        assert err_row["live_state"] == "stopped"
        assert err_row["ended_by_act"] is True
        assert store.read("SELECT id, kind, key FROM messages WHERE key NOT LIKE 'deadline:%'") == []
        assert store.read("SELECT id FROM messages WHERE state = 'waiting'") == []

        # [ap:40QKKD] rev 5 §4.1: an already act-stopped pre-init failure stays stopped.
        host_pre = _SealedWriterHost(store, config_path=cfg, run_dir=run_dir, cwd=cwd, mode="pre_init_already_closed")
        host_pre._seq = 5
        with pytest.raises(oc_backend.SeatError) as exc_init:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                body="note",
                system_prompt="sys",
                model="anthropic/claude-opus-5-5",
                requested_model="anthropic/claude-opus-5-5",
                variant="high",
                close_on_done=1,
                m1_key="app:note-writer:err-2",
                attested_app_start=True,
                door="paired:dan-iphone",
                sealed_writer=True,
                env={},
                catalog=oc_seat.load_provider_catalog(),
                host=host_pre,
                now=415.0,
            )
        assert exc_init.value.code == "initialize_failed"
        # [ap:40QKKD] rev 5 §2.2/§4.1: the host's stopped generation is the cause fact.
        assert room.session("cc-k2e-0006", live=False)["data"]["ended_by_act"] is True

        # (f) Legacy/broken host returning reply without writer_result: refuses loudly AND still closes row in finally.
        host_missing = _SealedWriterHost(store, config_path=cfg, run_dir=run_dir, cwd=cwd, mode="missing_writer_result")
        host_missing._seq = 10
        with pytest.raises(oc_backend.SeatError) as exc_missing:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                body="note",
                system_prompt="sys",
                model="anthropic/claude-opus-5-5",
                requested_model="anthropic/claude-opus-5-5",
                variant="high",
                close_on_done=1,
                m1_key="app:note-writer:err-3",
                attested_app_start=True,
                door="paired:dan-iphone",
                sealed_writer=True,
                env={},
                catalog=oc_seat.load_provider_catalog(),
                host=host_missing,
                now=420.0,
            )
        assert exc_missing.value.code == "host_missing_writer_result"
        # [ap:40QKKD] rev 5 §2.2/§4.1: the missing result still leaves an act-stop.
        assert room.session("cc-k2e-0011", live=False)["data"]["ended_by_act"] is True

        # (g) Pre-row-insert refusal (legacy host refusing sealed_writer kwarg): loud error, zero fallback, no close attempt.
        host_refuse = _SealedWriterHost(store, config_path=cfg, run_dir=run_dir, cwd=cwd, mode="pre_row_refuse")
        with pytest.raises(oc_backend.SeatError) as exc_refuse:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                body="note",
                system_prompt="sys",
                model="anthropic/claude-opus-5-5",
                requested_model="anthropic/claude-opus-5-5",
                variant="high",
                close_on_done=1,
                m1_key="app:note-writer:err-4",
                attested_app_start=True,
                door="paired:dan-iphone",
                sealed_writer=True,
                env={},
                catalog=oc_seat.load_provider_catalog(),
                host=host_refuse,
            )
        assert exc_refuse.value.code == "invalid_argument"

        # (h) Strict parameter validation (bad output_tokens, non-Claude engine, blank body/key).
        for bad_tokens in (0, -5, True, 2**63):
            with pytest.raises(oc_backend.SeatError) as exc_tok:
                oc_seat.dispatch_two_tx(
                    store=store,
                    room=room,
                    engine="claude",
                    role="worker",
                    program=None,
                    socket=None,
                    body="note",
                    m1_key="app:note-writer:bad-tok",
                    attested_app_start=True,
                    door="paired:dan-iphone",
                    sealed_writer=True,
                    output_tokens=bad_tokens,  # type: ignore[arg-type]
                    env={},
                    host=host_ok,
                )
            assert exc_tok.value.code == "invalid_argument"
        with pytest.raises(oc_backend.SeatError) as exc_eng:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="opencode",
                role="worker",
                program=None,
                socket=None,
                body="note",
                m1_key="app:note-writer:bad-eng",
                attested_app_start=True,
                door="paired:dan-iphone",
                sealed_writer=True,
                env={},
                host=host_ok,
            )
        assert exc_eng.value.code == "invalid_argument"
    finally:
        store.close()


def test_k2e_start_engine_session_direct_session_caller_and_non_sealed_unchanged(tmp_path: Path):
    store, room = _make_full_store(tmp_path / "k2e_direct.sqlite3")
    try:
        env = _seed_primary_and_programs(store)
        cfg = tmp_path / ".oc_config.json"
        cfg.write_text(
            json.dumps({"claude_max_seats": 50, "claude_quota_seven_day": 0.97, "max_live_manager_forks": 12}),
            encoding="utf-8",
        )
        run_dir = tmp_path / "run"
        cwd = tmp_path / "cwd"
        run_dir.mkdir()
        cwd.mkdir()

        host = _SealedWriterHost(store, config_path=cfg, run_dir=run_dir, cwd=cwd, mode="ok")

        # (a) Direct _start_engine_session(..., sealed_writer=True) forwards all 4 args and returns the host reply dict.
        direct_reply = oc_seat._start_engine_session(
            store=store,
            engine="claude",
            role="worker",
            program=None,
            socket=None,
            parent=None,
            model="anthropic/claude-opus-5-5",
            requested_model="anthropic/claude-opus-5-5",
            requested_ladder=None,
            requested_rung=None,
            variant="high",
            title=None,
            agent=None,
            row=None,
            target=None,
            seat=None,
            excluded_families=None,
            auto_resume_on_mail=0,
            close_on_done=1,
            caller_id=None,
            env={},
            attested_job_start=False,
            catalog=oc_seat.load_provider_catalog(),
            host=host,
            cwd=str(cwd),
            system_prompt="Direct sys",
            sealed_writer=True,
            output_tokens=2048,
            one_shot_user="Direct user prompt",
            start_key="op-direct-1",
        )
        assert isinstance(direct_reply, dict)
        assert direct_reply["execution_id"] == "cc-k2e-0001"
        assert direct_reply["writer_result"]["text"] == "Refined: Direct user prompt"
        assert host.calls[-1][1]["sealed_writer"] is True
        assert host.calls[-1][1]["output_tokens"] == 2048
        assert host.calls[-1][1]["one_shot_user"] == "Direct user prompt"
        assert host.calls[-1][1]["start_key"] == "op-direct-1"

        # (b) one_shot_user without sealed_writer=True refuses invalid_argument.
        with pytest.raises(oc_backend.SeatError) as exc_osu:
            oc_seat._start_engine_session(
                store=store,
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                parent=None,
                model="anthropic/claude-opus-5-5",
                requested_model="anthropic/claude-opus-5-5",
                requested_ladder=None,
                requested_rung=None,
                variant="high",
                title=None,
                agent=None,
                row=None,
                target=None,
                seat=None,
                excluded_families=None,
                auto_resume_on_mail=0,
                close_on_done=1,
                caller_id=None,
                env={},
                attested_job_start=False,
                catalog=oc_seat.load_provider_catalog(),
                host=host,
                sealed_writer=False,
                one_shot_user="should fail",
            )
        assert exc_osu.value.code == "invalid_argument"

        # (c) Session-attested caller (attested_app_start=False) on sealed_writer=True keeps parent=None and closes by caller_id.
        sess_res = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="claude",
            role="worker",
            program=None,
            socket=None,
            body="Session caller sealed note",
            system_prompt="Sys",
            model="anthropic/claude-opus-5-5",
            requested_model="anthropic/claude-opus-5-5",
            variant="high",
            close_on_done=1,
            m1_key="app:note-writer:sess-1",
            attested_app_start=False,
            sealed_writer=True,
            cwd=str(cwd),
            env=env,
            catalog=oc_seat.load_provider_catalog(),
            host=host,
            now=430.0,
        )
        assert host.calls[-1][1]["parent"] is None
        # [ap:40QKKD] rev 5 §2.2/§4.1: session-attested cleanup has the same cause fact.
        assert room.session(sess_res["session"], live=False)["data"]["ended_by_act"] is True
        assert store.read("SELECT id, kind, key FROM messages WHERE key NOT LIKE 'deadline:%'") == []
        assert (
            store.read(
                "SELECT id FROM messages WHERE key LIKE ? AND state = 'waiting'",
                (f"deadline:{sess_res['session']}:%",),
            )
            == []
        )

        # (d) Ordinary non-sealed dispatch_two_tx is byte-for-byte unchanged: no sealed keys, creates M1 + ring, stays open.
        ord_res = oc_seat.dispatch_two_tx(
            store=store,
            room=room,
            engine="claude",
            role="worker",
            program="[ap:K2OPEN]",
            socket="[ap:SCKORD1]",
            body="Ordinary async work",
            m1_key="dispatch:ordinary:1",
            model="anthropic/claude-opus-5-5",
            requested_model="anthropic/claude-opus-5-5",
            variant="high",
            close_on_done=1,
            no_wait=True,
            cwd=str(cwd),
            env=env,
            catalog=oc_seat.load_provider_catalog(),
            host=host,
            now=440.0,
        )
        ord_rpc = host.calls[-1][1]
        for k in ("sealed_writer", "output_tokens", "one_shot_user", "start_key"):
            assert k not in ord_rpc
        assert ord_res["message_id"] is not None
        assert ord_res["ring_id"] is not None
        assert "writer_result" not in ord_res
        # [ap:40QKKD] rev 5 §2.2/§4.3: ordinary dispatch stays running.
        assert room.session(ord_res["session"], live=False)["data"]["live_state"] == "running"
    finally:
        store.close()


def test_stage2_all_three_engines_row_births_self_forks_and_cmd_info(tmp_path: Path, monkeypatch, capsys):
    """Stage 2: explicit row births across all 3 engines, self-fork row forwarding/omission, and oc_seat.cmd_info projection."""
    db_path = tmp_path / "stage2_births.sqlite3"
    run_dir = tmp_path / "runs"
    cwd = tmp_path / "cwd"
    run_dir.mkdir()
    cwd.mkdir()
    cfg = tmp_path / ".oc_config.json"
    cfg.write_text(
        json.dumps({
            "claude_backend": "claude-code",
            "claude_max_seats": 10,
            "claude_quota_seven_day": 0.97,
            "max_live_manager_forks": 12,
            "fork_context_limit": 0.65,
            "openrouter_min_remaining_usd": 5.0,
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(oc_backend, "CONFIG_PATH", cfg)

    store, room = _make_full_store(db_path)
    try:
        env = _seed_primary_and_programs(store)
        set_neon_gate(store, state="open", expected_version=0, caller="ses_primary", env=env, now=105.0)
        catalog = oc_seat.load_provider_catalog()
        host = _RealStartHost(
            store,
            config_path=cfg,
            claude_preflight=_healthy_claude_preflight(cfg),
            run_dir=run_dir,
            cwd=cwd,
        )

        # 1. All-three-engine production births with explicit row AND omitted row (zero SQL row seeding).
        oc_seq = iter(["ses_s2_oc_row", "ses_s2_oc_null", "ses_s2_cond_oc"])
        monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: (200, {"id": next(oc_seq)}))

        res_oc_row = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="opencode", role="worker", program="[ap:K2OPEN]",
            socket="[ap:S2OC1]", body="oc work", m1_key="s2:oc:row",
            requested_model="openai/gpt-6.1-sol", row="IMPL.primary",
            no_wait=True, env=env, catalog=catalog,
        )
        res_oc_null = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="opencode", role="worker", program="[ap:K2OPEN]",
            socket="[ap:S2OC2]", body="oc null", m1_key="s2:oc:null",
            requested_model="openai/gpt-6.1-sol", row=None,
            no_wait=True, env=env, catalog=catalog,
        )
        res_cl_row = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="claude", role="worker", program="[ap:K2OPEN]",
            socket="[ap:S2CL1]", body="cl work", m1_key="s2:cl:row",
            model="anthropic/claude-opus-5-5", requested_model="anthropic/claude-opus-5-5", variant="high",
            cwd=str(cwd), row="SPEC.author", no_wait=True, env=env, catalog=catalog, host=host,
        )
        res_ne_row = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="antigravity", role="worker", program="[ap:K2OPEN]",
            socket="[ap:S2NE1]", body="ne work", m1_key="s2:ne:row",
            model="antigravity/gemini-4-neon", requested_model="antigravity/gemini-4-neon", variant="xhigh",
            cwd=str(cwd), row="AUDIT.findings", no_wait=True, env=env, catalog=catalog, host=host,
        )
        res_ne_null = oc_seat.dispatch_two_tx(
            store=store, room=room, engine="antigravity", role="worker", program="[ap:K2OPEN]",
            socket="[ap:S2NE2]", body="ne null", m1_key="s2:ne:null",
            model="antigravity/gemini-4-neon", requested_model="antigravity/gemini-4-neon", variant="xhigh",
            cwd=str(cwd), row=None, no_wait=True, env=env, catalog=catalog, host=host,
        )

        assert room.session(res_oc_row["session"], live=False)["data"]["row"] == "IMPL.primary"
        assert room.session(res_oc_null["session"], live=False)["data"]["row"] is None
        assert room.session(res_cl_row["session"], live=False)["data"]["row"] == "SPEC.author"
        assert room.session(res_ne_row["session"], live=False)["data"]["row"] == "AUDIT.findings"
        assert room.session(res_ne_null["session"], live=False)["data"]["row"] is None

        # 2. Explicit self-fork row forwarding & omission across OpenCode Manager fork and OpenCode/Neon Conductor fork --self.
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, pool, requested_model, program_kind,
                    close_on_done, holds_seat, covered_seq, started_at
                ) VALUES ('ses_s2_mgr', 'opencode', 'manager', 'chatgpt', 'openai/gpt-6.1-sol', 'freestanding', 0, 0, 0, 120.0)"""
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, program, pool, requested_model, program_kind,
                    close_on_done, holds_seat, covered_seq, started_at
                ) VALUES ('ses_s2_cond', 'opencode', 'conductor', '[ap:K2OPEN]', 'chatgpt', 'openai/gpt-6.1-sol', 'program', 0, 0, 0, 121.0)"""
            )
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, program, model, requested_model, generation, boot_id, binding_sha256,
                    run_dir, cwd, effort, context_tokens, context_window, program_kind,
                    close_on_done, holds_seat, covered_seq, started_at
                ) VALUES ('agy-s2-cond', 'antigravity', 'conductor', '[ap:K2OPEN]', 'antigravity/gemini-4-neon',
                          'antigravity/gemini-4-neon', 1, 'boot-k2', ?, ?, ?, 'xhigh', 10000, 1000000, 'program', 0, 0, 0, 122.0)""",
                (hashlib.sha256(b"agy-s2-cond-bind").hexdigest(), str(run_dir), str(cwd)),
            )

        monkeypatch.setattr(
            oc_client,
            "oc_recent_messages",
            lambda sid, n=2, type=None: [
                {"id": "msg_now", "time": {}},
                {
                    "id": "msg_prev",
                    "time": {"completed": 1000},
                    "model": {"providerID": "openai", "id": "gpt-6.1-sol"},
                    "tokens": {"input": 10000, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                },
            ],
        )
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "openai", "id": "gpt-6.1-sol", "limit": {"context": 200000, "input": 100000}}],
        )
        monkeypatch.setattr(oc_client, "oc_session", lambda sid: {
            "id": sid, "location": {"directory": "/native/birth-context"},
        })
        fork_ids = iter(["ses_s2_mf_row", "ses_s2_mf_null", "ses_s2_cf_row", "ses_s2_cf_null"])
        monkeypatch.setattr(oc_client, "oc_fork", lambda sid, before=None: (200, {"id": next(fork_ids)}))

        # (a) OpenCode Manager self-fork with explicit row AND omitted row; preserves caller pool/model/parent.
        mf_row = oc_seat.start_manager_fork(
            title="triage fork", before="msg_now", row="FORK.triage", no_wait=True,
            environ={"OPENCODE_SESSION_ID": "ses_s2_mgr"}, store=store, room=room,
            config_path=cfg, catalog=catalog,
        )
        mf_row_data = room.session(mf_row["session"], live=False)["data"]
        assert mf_row_data["row"] == "FORK.triage"
        assert mf_row_data["pool"] == "chatgpt"
        assert mf_row_data["requested_model"] == "openai/gpt-6.1-sol"
        assert mf_row_data["parent"] == "ses_s2_mgr"

        mf_null = oc_seat.start_manager_fork(
            title="plain fork", before="msg_now", no_wait=True,
            environ={"OPENCODE_SESSION_ID": "ses_s2_mgr"}, store=store, room=room,
            config_path=cfg, catalog=catalog,
        )
        assert room.session(mf_null["session"], live=False)["data"]["row"] is None

        # (b) Conductor `fork --self` through real parser + cmd_fork_self on OpenCode (with --row and without --row).
        parser = oc_seat.build_parser()
        args_cf_row = parser.parse_args(["fork", "--self", "--before", "msg_now", "--row", "COND.side", "--no-wait"])
        capsys.readouterr()
        assert oc_seat.cmd_fork_self(
            args_cf_row, store=store, room=room, config_path=cfg, catalog=catalog,
            env={"OPENCODE_SESSION_ID": "ses_s2_cond"},
        ) == 0
        cf_row_sid = capsys.readouterr().out.strip().split()[0]
        cf_row_data = room.session(cf_row_sid, live=False)["data"]
        assert cf_row_data["row"] == "COND.side"
        assert cf_row_data["program"] == "[ap:K2OPEN]"
        assert cf_row_data["pool"] == "chatgpt"

        args_cf_null = parser.parse_args(["fork", "--self", "--before", "msg_now", "--no-wait"])
        assert oc_seat.cmd_fork_self(
            args_cf_null, store=store, room=room, config_path=cfg, catalog=catalog,
            env={"OPENCODE_SESSION_ID": "ses_s2_cond"},
        ) == 0
        cf_null_sid = capsys.readouterr().out.strip().split()[0]
        assert room.session(cf_null_sid, live=False)["data"]["row"] == "CONDUCTOR.fork"

        # (c) Conductor `fork --self` through real parser + cmd_fork_self on Neon (with --row and without --row).
        neon_cond_env = {
            "AGY_CONTEXT_EXECUTION_ID": "agy-s2-cond",
            "AGY_CONTEXT_GENERATION": "1",
            "AGY_CONTEXT_BINDING": "agy-s2-cond-bind",
        }
        args_ne_cf = parser.parse_args(["fork", "--self", "--row", "COND.neon", "--no-wait"])
        assert oc_seat.cmd_fork_self(
            args_ne_cf, store=store, room=room, host=host, config_path=cfg, catalog=catalog,
            env=neon_cond_env,
        ) == 0
        ne_cf_sid = capsys.readouterr().out.strip().split()[0]
        assert room.session(ne_cf_sid, live=False)["data"]["row"] == "COND.neon"
        assert room.session(ne_cf_sid, live=False)["data"]["program"] == "[ap:K2OPEN]"

        args_ne_cf_null = parser.parse_args(["fork", "--self", "--no-wait"])
        assert oc_seat.cmd_fork_self(
            args_ne_cf_null, store=store, room=room, host=host, config_path=cfg, catalog=catalog,
            env=neon_cond_env,
        ) == 0
        ne_cf_null_sid = capsys.readouterr().out.strip().split()[0]
        assert room.session(ne_cf_null_sid, live=False)["data"]["row"] == "CONDUCTOR.fork"

        # 3. oc_seat.cmd_info projects populated row and None in both --json and plain output.
        capsys.readouterr()
        info_json_args = parser.parse_args(["info", res_ne_row["session"], "--json"])
        assert oc_seat.cmd_info(info_json_args, store=store, room=room, live=False) == 0
        info_payload = json.loads(capsys.readouterr().out)
        assert info_payload["role"] == "worker"
        assert info_payload["row"] == "AUDIT.findings"

        info_null_args = parser.parse_args(["info", res_oc_null["session"], "--json"])
        assert oc_seat.cmd_info(info_null_args, store=store, room=room, live=False) == 0
        info_null_payload = json.loads(capsys.readouterr().out)
        assert info_null_payload["role"] == "worker"
        assert info_null_payload["row"] is None

        info_text_args = parser.parse_args(["info", res_oc_row["session"]])
        assert oc_seat.cmd_info(info_text_args, store=store, room=room, live=False) == 0
        info_text = capsys.readouterr().out
        assert "role: worker" in info_text
        assert "row: IMPL.primary" in info_text
    finally:
        store.close()
