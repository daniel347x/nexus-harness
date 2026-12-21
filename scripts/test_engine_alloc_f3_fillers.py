"""Unit 6 A5 (checkpoint 6j, F3 executable fillers X1 & X7) real-boundary tests.

Proves on real `Store.memory()` + `tmp_path` + local loopback HTTP (zero fake `sys.modules`,
zero live-store/live-credential contact):
- Production `config/field_ownership.toml` registers `piece = "F3"` (`X1`, `X7`, `store_modules = ["alloc"]`)
  with every `*_write_modules()` composition inside `ALLOWED_MODULE_COMPOSITIONS`.
- Kimi R17 unclosed-session start gate (`X1`): counts active Kimi rows via `sessions_open_pool_idx`
  (un-hinted `EXPLAIN QUERY PLAN` uses index, never `SCAN sessions`), refuses `pool_at_limit` at limit 4
  across normal `sessions.start`, `post_create_refusal_mode=True` (writes refused row closed without inflating
  open count), and `sessions.pre_effect_start`, admits after `sessions.request_close`, leaves non-Kimi and
  undeclared pools unaffected, and fails closed on unreadable/invalid `provider_data_path`.
- Declared `sessions.{pool, pool_read}` immutable birth recording on OpenCode `mode="start"` only
  (zero writes on `pre_effect`, `resume`, Claude, or Neon; zero `"alloc"` table writes).
- Desk D-368 OpenRouter start-act check (`X1`): real local loopback HTTP `read_openrouter_preflight`
  (secret-free, uncached), all 5 fail-closed refusal codes (`openrouter_config_missing` with zero env
  override, `openrouter_balance_not_known`, `openrouter_credits_not_known` incl. HTTP 403 on capped key,
  `openrouter_key_limit_not_known`, `openrouter_below_minimum`) and uncapped/capped admission storing
  zero balance data in SQLite.
- Design §3.10.2 `--after-refusal` `validate_after_refusal_error` (typed errors, HTTP 402/429, strict
  structured HTTP 400 only; refuses prose/malformed/non-provider/missing pool).
- H2 Neon start/resume gate delegation (`X1` -> `engine.neon_gate.require_open`): `unknown_coverage`,
  `no_neon_gate_recorded`, `neon_gate_closed`, and `'open'` admission on `sessions.start` & `next_generation`.
- R6 `X7` seal delegation (`programs.seal` & quick-program `sessions.stop(kind="done")` ->
  `Allocator.on_program_sealed`): atomic queue removal, multi-blocker hold release, full seal rollback on
  blocker read error, and `missing_store_module` refusal without `"alloc"`.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import allocator_providers  # noqa: E402
import oc_usage_api  # noqa: E402
import oc_usage_openrouter  # noqa: E402
from engine import identity, store as engine_store  # noqa: E402
from engine.alloc import (  # noqa: E402
    AFTER_REFUSAL_TYPED_ERROR_TYPES,
    Allocator,
    build_f3_fillers,
    evaluate_openrouter_admission,
    read_openrouter_preflight,
    validate_after_refusal_error,
)
from engine.alloc import schema as alloc_schema  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.desk import schema as desk_schema  # noqa: E402
from engine.login import schema as login_schema  # noqa: E402
from engine.mark import schema as mark_schema  # noqa: E402
from engine.neon_gate import schema as neon_gate_schema, set_gate as set_neon_gate  # noqa: E402
from engine.operations import schema as operations_schema  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import (  # noqa: E402
    StateRefused,
    close_write_modules,
    park_write_modules,
    programs,
    require_executable_filler,
    resume_write_modules,
    schema as state_schema,
    seal_write_modules,
    sessions,
    start_write_modules,
    stop_write_modules,
)
from engine.store import Store  # noqa: E402
from engine.supervision import schema as supervision_schema  # noqa: E402

PROVIDER_DATA_PATH = HERE.parent / "config" / "allocator-providers.json"


def _make_full_store(*, include_neon_gate: bool = True) -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    operations_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    mark_schema.ensure(store)
    app_schema.ensure(store)
    desk_schema.ensure(store)
    if include_neon_gate:
        neon_gate_schema.ensure(store)
    return store


def _seed_primary(store: Store, sid: str = "ses_primary") -> dict[str, Any]:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions
                   (id, engine, role, seat, holds_seat, covered_seq, close_on_done, started_at)
               VALUES (?, 'opencode', 'manager', 'role:primary', 1, 0, 0, 100.0)""",
            (sid,),
        )
    return {"caller": sid, "env": {"OPENCODE_SESSION_ID": sid}}


def _opencode_core_row(
    sid: str,
    *,
    requested_model: str | None = "kimi-code-plan-global/k3.1-pro",
    role: str = "worker",
    program: str | None = None,
) -> dict[str, Any]:
    return {
        "id": sid,
        "engine": "opencode",
        "program": program,
        "program_kind": "program" if program is not None else "freestanding",
        "role": role,
        "requested_model": requested_model,
        "close_on_done": 1,
    }


def _neon_core_row(sid: str, *, run_dir: Path, cwd: Path) -> dict[str, Any]:
    return {
        "id": sid,
        "engine": "antigravity",
        "program": None,
        "program_kind": "freestanding",
        "role": "worker",
        "requested_model": "antigravity/gemini-4-neon",
        "generation": 1,
        "boot_id": "boot-neon-1",
        "binding_sha256": "a" * 64,
        "run_dir": str(run_dir),
        "cwd": str(cwd),
        "effort": "xhigh",
        "close_on_done": 0,
    }


def _write_oc_config(tmp_path: Path, data: Any, name: str = ".oc_config.json") -> Path:
    cfg = tmp_path / name
    cfg.write_text(json.dumps(data), encoding="utf-8")
    return cfg


def _healthy_openrouter_preflight(
    *,
    total_credits: Any = 100.0,
    total_usage: Any = 40.0,
    limit: Any = None,
    limit_remaining: Any = None,
    credits_error: Any = None,
    key_error: Any = None,
) -> dict[str, Any]:
    return {
        "ok": key_error is None,
        "key_error": key_error,
        "key": {
            "data": {
                "name": "main-key",
                "limit": limit,
                "limit_remaining": limit_remaining,
            }
        },
        "credits": None
        if credits_error is not None
        else {"data": {"total_credits": total_credits, "total_usage": total_usage}},
        "credits_error": credits_error,
        "read_at": 1000.0,
    }


# ------------------------------------------------------------------ 1. Production registration & compositions


def test_production_toml_registers_f3_and_admits_all_write_compositions():
    exts = identity.load_extension_fillers()
    assert "F3" in exts.pieces
    x1 = require_executable_filler("F3", "X1", registry=exts)
    x7 = require_executable_filler("F3", "X7", registry=exts)
    assert callable(x1)
    assert callable(x7)
    assert exts.store_modules_for("F3", "X1") == frozenset({"alloc"})
    assert exts.store_modules_for("F3", "X7") == frozenset({"alloc"})
    assert any(piece == "F3" for piece, _ in exts.hooks_for("X1"))
    assert any(piece == "F3" for piece, _ in exts.hooks_for("X7"))

    for mods in (
        start_write_modules(),
        resume_write_modules(),
        seal_write_modules(),
        stop_write_modules(kind="done"),
    ):
        assert isinstance(mods, tuple)
        assert "alloc" in mods
        assert mods in engine_store.ALLOWED_MODULE_COMPOSITIONS

    # Direct factory contract returns strictly X1 and X7.
    built = build_f3_fillers(exts.context_for("F3"))
    assert set(built) == {"X1", "X7"}


# ------------------------------------------------------------------ 2. Kimi R17 unclosed-session count & index plan


def test_kimi_r17_unclosed_session_count_refuses_at_limit_and_admits_after_close():
    store = _make_full_store()
    try:
        caller_check = _seed_primary(store)
        room = Room.over(store)
        kimi_ids = [f"ses_kimi_{i}" for i in range(1, 5)]

        # 4 Kimi starts succeed and record sessions.pool == 'kimi'.
        for sid in kimi_ids:
            with store.write(start_write_modules()) as tx:
                res = sessions.start(
                    tx,
                    core_row=_opencode_core_row(sid, requested_model="kimi-code-plan-global/k3.1-pro"),
                    caller_check=caller_check,
                    now=200.0,
                )
            assert res["refused"] is False
            snap = room.session(sid)
            assert snap["ok"] is True
            assert snap["data"]["pool"] == "kimi"
            assert snap["data"]["pool_read"] is None

        # (a) 5th normal start refuses pool_at_limit listing all 4 open ids and rolls back cleanly.
        with pytest.raises(StateRefused) as err:
            with store.write(start_write_modules()) as tx:
                sessions.start(
                    tx,
                    core_row=_opencode_core_row("ses_kimi_5", requested_model="kimi-code-plan-global/k3.1-pro"),
                    caller_check=caller_check,
                    now=205.0,
                )
        assert err.value.code == "pool_at_limit"
        assert err.value.details == {
            "pool": "kimi",
            "limit": 4,
            "count": 4,
            "sessions": kimi_ids,
        }
        assert room.session("ses_kimi_5")["code"] == "not_found"

        # (b) post_create_refusal_mode=True writes refused row already stopped, never inflating open count ([ap:40QKKD] rev 5 §2.1).
        with store.write(start_write_modules()) as tx:
            refused = sessions.start(
                tx,
                core_row=_opencode_core_row("ses_kimi_5_post", requested_model="kimi-code-plan-global/k3.1-pro"),
                caller_check=caller_check,
                post_create_refusal_mode=True,
                now=206.0,
            )
        assert refused["refused"] is True
        assert refused["code"] == "pool_at_limit"
        assert refused["live_state"] == "stopped"  # [ap:40QKKD] rev 5 §2.1
        post_row = store.read(
            "SELECT pool, live_state, close_requested_at FROM sessions WHERE id = ?",
            ("ses_kimi_5_post",),
        )[0]
        assert post_row["live_state"] == "stopped"  # [ap:40QKKD] rev 5 §2.1
        assert post_row["close_requested_at"] is None  # [ap:40QKKD] rev 5 §2.1
        assert post_row["pool"] is None

        # (c) pre_effect_start also blocks before native fork/load with pool_at_limit.
        with pytest.raises(StateRefused) as pre_err:
            with store.write(start_write_modules()) as tx:
                sessions.pre_effect_start(
                    tx,
                    start_key="sk-kimi-fork-1",
                    engine="opencode",
                    native_source="ses_kimi_1",
                    start_args={
                        "role": "worker",
                        "requested_model": "kimi-code-plan-global/k3.1-pro",
                        "caller": "ses_primary",
                    },
                    now=207.0,
                )
        assert pre_err.value.code == "pool_at_limit"
        assert pre_err.value.details["sessions"] == kimi_ids

        # Stopping 1 Kimi session drops running count to 3 and admits the next Kimi start ([ap:40QKKD] rev 5 §2.1/§4.1/§5.5).
        with store.write(park_write_modules()) as tx:
            sessions.mark_stopped(
                tx,
                session="ses_kimi_1",
                cause="act",
                by="ses_primary",
                env=caller_check["env"],
                now=210.0,
            )
        with store.write(start_write_modules()) as tx:
            admitted = sessions.start(
                tx,
                core_row=_opencode_core_row("ses_kimi_6", requested_model="kimi-code-plan-global/k3.1-pro"),
                caller_check=caller_check,
                now=211.0,
            )
        assert admitted["refused"] is False
        assert room.session("ses_kimi_6")["data"]["pool"] == "kimi"
    finally:
        store.close()


def test_non_kimi_pools_do_not_count_against_kimi_and_undeclared_pool_is_null():
    store = _make_full_store()
    try:
        caller_check = _seed_primary(store)
        room = Room.over(store)

        for i in range(1, 5):
            with store.write(start_write_modules()) as tx:
                sessions.start(
                    tx,
                    core_row=_opencode_core_row(f"ses_k_{i}", requested_model="kimi-code-plan-global/k3.1-pro"),
                    caller_check=caller_check,
                    now=300.0 + i,
                )

        cases = [
            ("ses_go_1", "opencode-go/deepseek-v4.1-flash", "go"),
            ("ses_gpt_1", "openai/gpt-6.1-sol", "chatgpt"),
            ("ses_oll_1", "ollama-cloud/deepseek-v4.1-flash", "ollama"),
            ("ses_google_1", "google/gemini-3.8-flash", None),
        ]
        for sid, model, expected_pool in cases:
            with store.write(start_write_modules()) as tx:
                res = sessions.start(
                    tx,
                    core_row=_opencode_core_row(sid, requested_model=model),
                    caller_check=caller_check,
                    now=310.0,
                )
            assert res["refused"] is False
            assert room.session(sid)["data"]["pool"] == expected_pool
            assert room.session(sid)["data"]["pool_read"] is None
    finally:
        store.close()


def test_kimi_open_pool_query_uses_sessions_open_pool_idx_never_scan():
    store = _make_full_store()
    try:
        # [ap:40QKKD] rev 5 §2.1/§2.2: Room.running_sessions(engine='opencode', pool=...) queries live_state = 'running' over sessions_open_pool_idx.
        sql = (
            "SELECT id FROM sessions "
            "WHERE live_state = 'running' AND engine = 'opencode' AND pool = ?"
        )
        plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + sql, ("kimi",))]
        assert any("SEARCH sessions USING" in p and "sessions_open_pool_idx" in p for p in plans), plans
        assert all("SCAN sessions" not in p for p in plans), plans
    finally:
        store.close()


def test_unreadable_or_invalid_provider_data_path_refuses_fail_closed(tmp_path, monkeypatch):
    store = _make_full_store()
    try:
        caller_check = _seed_primary(store)
        missing = tmp_path / "missing-providers.json"
        broken = json.loads(PROVIDER_DATA_PATH.read_text(encoding="utf-8"))
        broken["providers"]["kimi"]["capabilities"]["concurrency_limit"] = None
        invalid_path = tmp_path / "invalid-providers.json"
        invalid_path.write_text(json.dumps(broken), encoding="utf-8")

        # Explicit pool with requested_model=None hits pool_start_gate directly -> pool_start_gate_unreadable.
        for bad_path in (missing, invalid_path):
            with pytest.raises(StateRefused) as err:
                with store.write(start_write_modules()) as tx:
                    sessions.start(
                        tx,
                        core_row=_opencode_core_row("ses_bad_gate", requested_model=None),
                        caller_check=caller_check,
                        start_args={"pool": "kimi"},
                        preflight={"provider_data_path": str(bad_path)},
                        now=400.0,
                    )
            assert err.value.code == "pool_start_gate_unreadable"

        # With requested_model given and unreadable file, pool_for_model fails closed before row insert.
        with pytest.raises(StateRefused) as err2:
            with store.write(start_write_modules()) as tx:
                sessions.start(
                    tx,
                    core_row=_opencode_core_row("ses_bad_data", requested_model="kimi-code-plan-global/k3.1-pro"),
                    caller_check=caller_check,
                    preflight={"provider_data_path": str(missing)},
                    now=401.0,
                )
        assert err2.value.code == "provider_data_unreadable"

        # If pool_start_gate itself raises ProviderDataError for a resolved model -> pool_start_gate_unreadable.
        def _boom(_pool, *, path=None):
            raise allocator_providers.ProviderDataError("simulated unreadable start gate")

        monkeypatch.setattr(allocator_providers, "pool_start_gate", _boom)
        with pytest.raises(StateRefused) as err3:
            with store.write(start_write_modules()) as tx:
                sessions.start(
                    tx,
                    core_row=_opencode_core_row("ses_boom_gate", requested_model="kimi-code-plan-global/k3.1-pro"),
                    caller_check=caller_check,
                    now=402.0,
                )
        assert err3.value.code == "pool_start_gate_unreadable"
    finally:
        store.close()


# ------------------------------------------------------------------ 3. Declared pool & pool_read recording


def test_opencode_birth_records_pool_and_canonical_pool_read_and_rejects_mismatch():
    store = _make_full_store()
    try:
        caller_check = _seed_primary(store)
        room = Room.over(store)

        pool_read_payload = {
            "chosen": "go",
            "candidates": {"go": {"min_remaining": 0.8}, "ollama": {"standing": "ineligible"}},
            "after_refusal_session": "ses_prev",
            "refused_pool": "ollama",
            "refused_error_type": "provider.rate-limit",
            "refused_status": 429,
            "refused_provider_code": None,
        }
        with store.write(start_write_modules()) as tx:
            sessions.start(
                tx,
                core_row=_opencode_core_row("ses_pooled_1", requested_model="opencode-go/deepseek-v4.1-flash"),
                caller_check=caller_check,
                preflight={"pool": "go", "pool_read": pool_read_payload},
                now=500.0,
            )
        snap = room.session("ses_pooled_1")["data"]
        assert snap["pool"] == "go"
        assert snap["pool_read"] == json.dumps(pool_read_payload, sort_keys=True, separators=(",", ":"))
        # Zero alloc_* table writes occurred inside X1.
        for table in ("alloc_queue", "alloc_holds", "alloc_ladders", "alloc_directives", "alloc_spikes"):
            assert store.read(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"] == 0

        # Explicit pool contradicting requested_model's declared pool refuses invalid_argument.
        with pytest.raises(StateRefused) as mismatch:
            with store.write(start_write_modules()) as tx:
                sessions.start(
                    tx,
                    core_row=_opencode_core_row("ses_mismatch", requested_model="opencode-go/deepseek-v4.1-flash"),
                    caller_check=caller_check,
                    start_args={"pool": "ollama"},
                    now=501.0,
                )
        assert mismatch.value.code == "invalid_argument"
        assert room.session("ses_mismatch")["code"] == "not_found"

        # Malformed pool_read refuses in gate before row insert.
        for bad_pr in ("{not json", "[1, 2, 3]", {"x": float("nan")}, 123):
            with pytest.raises(StateRefused) as pr_err:
                with store.write(start_write_modules()) as tx:
                    sessions.start(
                        tx,
                        core_row=_opencode_core_row("ses_bad_pr", requested_model="opencode-go/deepseek-v4.1-flash"),
                        caller_check=caller_check,
                        preflight={"pool_read": bad_pr},
                        now=502.0,
                    )
            assert pr_err.value.code == "invalid_argument"
            assert room.session("ses_bad_pr")["code"] == "not_found"
    finally:
        store.close()


def test_claude_and_neon_births_leave_pool_and_pool_read_null(tmp_path):
    store = _make_full_store()
    try:
        caller_check = _seed_primary(store)
        room = Room.over(store)
        set_neon_gate(store, state="open", expected_version=0, env=caller_check["env"])

        # Claude birth (manager role passes F1 X1 without D5 quota refusal).
        claude_dir = tmp_path / "claude_run"
        claude_dir.mkdir()
        with store.write(start_write_modules()) as tx:
            sessions.start(
                tx,
                core_row={
                    "id": "cc-birth-1",
                    "engine": "claude",
                    "program": None,
                    "program_kind": "freestanding",
                    "role": "manager",
                    "requested_model": "anthropic/claude-opus-5-5",
                    "generation": 1,
                    "boot_id": "boot-c1",
                    "binding_sha256": "b" * 64,
                    "run_dir": str(claude_dir),
                    "cwd": str(tmp_path),
                    "effort": "high",
                    "close_on_done": 0,
                },
                caller_check=caller_check,
                preflight={"pool": "claude", "pool_read": {"ignored": True}},
                now=600.0,
            )
        c_snap = room.session("cc-birth-1")["data"]
        assert c_snap["pool"] is None
        assert c_snap["pool_read"] is None

        # Neon birth (open gate admits).
        neon_dir = tmp_path / "neon_run"
        neon_dir.mkdir()
        with store.write(start_write_modules()) as tx:
            sessions.start(
                tx,
                core_row=_neon_core_row("agy-birth-1", run_dir=neon_dir, cwd=tmp_path),
                caller_check=caller_check,
                preflight={"pool": "neon", "pool_read": {"ignored": True}},
                now=601.0,
            )
        n_snap = room.session("agy-birth-1")["data"]
        assert n_snap["pool"] is None
        assert n_snap["pool_read"] is None
    finally:
        store.close()


# ------------------------------------------------------------------ 4. OpenRouter Desk D-368 start-act check


def test_read_openrouter_preflight_real_loopback_http_secret_free_and_uncached(tmp_path, monkeypatch):
    secret = "sk-or-test-secret-do-not-leak-999"
    seen_auth: dict[str, str] = {}
    mode = {"key_status": 200, "credits_status": 200}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen_auth[self.path] = self.headers.get("Authorization", "")
            if self.path == "/api/v1/key":
                status = mode["key_status"]
                body = {"data": {"name": "live-key", "limit": 50.0, "limit_remaining": 30.0}}
            elif self.path == "/api/v1/credits":
                status = mode["credits_status"]
                body = {"data": {"total_credits": 120.0, "total_usage": 20.0}}
            else:
                status = 404
                body = {"error": "not_found"}
            payload = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(oc_usage_openrouter, "KEY_URL", f"http://127.0.0.1:{port}/api/v1/key")
        monkeypatch.setattr(oc_usage_openrouter, "CREDITS_URL", f"http://127.0.0.1:{port}/api/v1/credits")
        # oc_usage_api is stateless in D2 (no local disk cache or STATE_DIR).
        assert not hasattr(oc_usage_api, "STATE_DIR")

        def _fake_cred_get(route: str, *_args: Any, **_kwargs: Any) -> Any:
            if route == "/api/integration":
                return [
                    {
                        "id": "openrouter",
                        "connections": [{"type": "credential", "id": "cred_or_1", "label": "OR main"}],
                    }
                ]
            if route == "/api/credential":
                return [
                    {
                        "id": "cred_or_1",
                        "integrationID": "openrouter",
                        "value": {"key": secret},
                    }
                ]
            raise AssertionError(f"unexpected route {route}")

        # 1. Both endpoints succeed over real loopback HTTP.
        pre = read_openrouter_preflight(credential_get=_fake_cred_get, now=1234.5)
        assert pre["ok"] is True
        assert pre["key_error"] is None
        assert pre["credits_error"] is None
        assert pre["key"]["data"]["limit_remaining"] == 30.0
        assert pre["credits"]["data"]["total_credits"] == 120.0
        assert pre["read_at"] == 1234.5
        assert seen_auth["/api/v1/key"] == f"Bearer {secret}"
        assert seen_auth["/api/v1/credits"] == f"Bearer {secret}"
        assert secret not in json.dumps(pre)

        # 2. HTTP 403 on /credits returns credits_error with status 403 and zero secret leakage.
        mode["credits_status"] = 403
        pre_403 = read_openrouter_preflight(credential_get=_fake_cred_get, now=1235.0)
        assert pre_403["ok"] is True
        assert pre_403["credits"] is None
        assert pre_403["credits_error"]["status"] == 403
        assert secret not in json.dumps(pre_403)

        # 3. HTTP 500 on /key returns ok=False with secret-free key_error.
        mode["key_status"] = 500
        pre_500 = read_openrouter_preflight(credential_get=_fake_cred_get, now=1236.0)
        assert pre_500["ok"] is False
        assert pre_500["key_error"] == "HTTP 500"
        assert secret not in json.dumps(pre_500)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_openrouter_admission_five_fail_closed_codes_and_success_end_to_end(tmp_path, monkeypatch):
    store = _make_full_store()
    try:
        caller_check = _seed_primary(store)
        room = Room.over(store)
        valid_cfg = _write_oc_config(tmp_path, {"openrouter_min_remaining_usd": 10.0})
        or_model = "openrouter/moonshotai/kimi-k3"

        def _try_both(sid: str, *, preflight: dict[str, Any]) -> None:
            with store.write(start_write_modules()) as tx:
                sessions.start(
                    tx,
                    core_row=_opencode_core_row(sid, requested_model=or_model),
                    caller_check=caller_check,
                    preflight=preflight,
                    now=700.0,
                )

        def _try_pre_effect(sk: str, *, preflight: dict[str, Any]) -> None:
            with store.write(start_write_modules()) as tx:
                sessions.pre_effect_start(
                    tx,
                    start_key=sk,
                    engine="opencode",
                    native_source="ses_primary",
                    start_args={"role": "worker", "requested_model": or_model, "caller": "ses_primary"},
                    preflight=preflight,
                    now=700.0,
                )

        # 1. openrouter_config_missing (missing file, missing key, bool, negative, plus zero env override).
        monkeypatch.setenv("OPENROUTER_MIN_REMAINING_USD", "1.0")
        bad_cfgs = [
            tmp_path / "absent.json",
            _write_oc_config(tmp_path, {}, "empty.json"),
            _write_oc_config(tmp_path, {"openrouter_min_remaining_usd": True}, "bool.json"),
            _write_oc_config(tmp_path, {"openrouter_min_remaining_usd": -0.5}, "neg.json"),
            _write_oc_config(tmp_path, {"openrouter_min_remaining_usd": "10"}, "str.json"),
        ]
        for idx, cfg_path in enumerate(bad_cfgs):
            pre = {"config_path": str(cfg_path), "openrouter": _healthy_openrouter_preflight()}
            with pytest.raises(StateRefused) as err:
                _try_both(f"ses_or_cfg_{idx}", preflight=pre)
            assert err.value.code == "openrouter_config_missing"
            with pytest.raises(StateRefused) as pre_err:
                _try_pre_effect(f"sk_or_cfg_{idx}", preflight=pre)
            assert pre_err.value.code == "openrouter_config_missing"

        # 2. openrouter_balance_not_known (missing preflight, key_error, missing key.data).
        for idx, or_pre in enumerate([
            None,
            _healthy_openrouter_preflight(key_error="HTTP 500"),
            {"ok": True, "key_error": None, "key": {}, "credits": {"data": {"total_credits": 50, "total_usage": 0}}, "credits_error": None},
        ]):
            pre = {"config_path": str(valid_cfg), "openrouter": or_pre}
            with pytest.raises(StateRefused) as err:
                _try_both(f"ses_or_key_{idx}", preflight=pre)
            assert err.value.code == "openrouter_balance_not_known"
            with pytest.raises(StateRefused) as pre_err:
                _try_pre_effect(f"sk_or_key_{idx}", preflight=pre)
            assert pre_err.value.code == "openrouter_balance_not_known"

        # 3. openrouter_credits_not_known (HTTP 403 on restricted key even with ample key cap; bool/missing totals).
        for idx, or_pre in enumerate([
            _healthy_openrouter_preflight(limit=500.0, limit_remaining=400.0, credits_error={"status": 403, "detail": "HTTP 403"}),
            _healthy_openrouter_preflight(total_credits=True, total_usage=0.0),
            _healthy_openrouter_preflight(total_credits=50.0, total_usage="10"),
        ]):
            pre = {"config_path": str(valid_cfg), "openrouter": or_pre}
            with pytest.raises(StateRefused) as err:
                _try_both(f"ses_or_cred_{idx}", preflight=pre)
            assert err.value.code == "openrouter_credits_not_known"
            with pytest.raises(StateRefused) as pre_err:
                _try_pre_effect(f"sk_or_cred_{idx}", preflight=pre)
            assert pre_err.value.code == "openrouter_credits_not_known"

        # 4. openrouter_key_limit_not_known (capped key with missing or boolean limit_remaining).
        for idx, or_pre in enumerate([
            _healthy_openrouter_preflight(limit=50.0, limit_remaining=None),
            _healthy_openrouter_preflight(limit=50.0, limit_remaining=True),
            _healthy_openrouter_preflight(limit="50", limit_remaining=25.0),
        ]):
            pre = {"config_path": str(valid_cfg), "openrouter": or_pre}
            with pytest.raises(StateRefused) as err:
                _try_both(f"ses_or_lim_{idx}", preflight=pre)
            assert err.value.code == "openrouter_key_limit_not_known"
            with pytest.raises(StateRefused) as pre_err:
                _try_pre_effect(f"sk_or_lim_{idx}", preflight=pre)
            assert pre_err.value.code == "openrouter_key_limit_not_known"

        # 5. openrouter_below_minimum (prepaid < min OR capped key limit_remaining < min).
        for idx, or_pre in enumerate([
            _healthy_openrouter_preflight(total_credits=20.0, total_usage=15.0, limit=None, limit_remaining=None),
            _healthy_openrouter_preflight(total_credits=200.0, total_usage=10.0, limit=50.0, limit_remaining=4.0),
        ]):
            pre = {"config_path": str(valid_cfg), "openrouter": or_pre}
            with pytest.raises(StateRefused) as err:
                _try_both(f"ses_or_low_{idx}", preflight=pre)
            assert err.value.code == "openrouter_below_minimum"
            assert err.value.details["openrouter_min_remaining_usd"] == 10.0
            assert "10.0000" in err.value.message
            with pytest.raises(StateRefused) as pre_err:
                _try_pre_effect(f"sk_or_low_{idx}", preflight=pre)
            assert pre_err.value.code == "openrouter_below_minimum"

        # 6. Admitted: uncapped (>= min) and capped (both >= min); stores pool='openrouter' and NOTHING from balance check.
        uncapped = _healthy_openrouter_preflight(total_credits=50.0, total_usage=40.0, limit=None, limit_remaining=None)
        capped = _healthy_openrouter_preflight(total_credits=100.0, total_usage=50.0, limit=30.0, limit_remaining=10.0)
        assert evaluate_openrouter_admission(uncapped, config_path=valid_cfg)["admitted"] is True
        assert evaluate_openrouter_admission(capped, config_path=valid_cfg)["admitted"] is True

        for sid, or_pre in (("ses_or_ok_uncapped", uncapped), ("ses_or_ok_capped", capped)):
            pre = {"config_path": str(valid_cfg), "openrouter": or_pre}
            _try_pre_effect(f"sk_{sid}", preflight=pre)
            _try_both(sid, preflight=pre)
            snap = room.session(sid)["data"]
            assert snap["pool"] == "openrouter"
            assert snap["pool_read"] is None
    finally:
        store.close()


# ------------------------------------------------------------------ 5. --after-refusal typed refusal validator


def test_validate_after_refusal_error_admits_typed_402_429_and_structured_400_only():
    # (a) Every declared OpenCode typed provider refusal error type is admitted.
    for err_type in sorted(AFTER_REFUSAL_TYPED_ERROR_TYPES):
        res = validate_after_refusal_error(
            {"type": err_type, "status": None},
            call_provider="opencode-go",
            pool="go",
        )
        assert res == {
            "refused_pool": "go",
            "refused_error_type": err_type,
            "refused_status": None,
            "refused_provider_code": None,
        }

    # (b) provider.* HTTP 402 and 429 are admitted.
    for status in (402, 429):
        res = validate_after_refusal_error(
            {"type": "provider.unknown", "status": status},
            call_provider="opencode-go",
            pool="go",
        )
        assert res["refused_status"] == status
        assert res["refused_pool"] == "go"

    # (c) provider.* HTTP 400 admitted ONLY with strict JSON or leading declared bracket code.
    res_json = validate_after_refusal_error(
        {
            "type": "provider.invalid-request",
            "status": 400,
            "response": {"body": '{"error":{"code":"GoUsageLimitError"}}'},
        },
        call_provider="opencode-go",
        pool="go",
    )
    assert res_json == {
        "refused_pool": "go",
        "refused_error_type": "provider.invalid-request",
        "refused_status": 400,
        "refused_provider_code": "GoUsageLimitError",
    }

    res_bracket = validate_after_refusal_error(
        {
            "type": "provider.invalid-request",
            "status": 400,
            "response": {"body": "[prefill_cap_refused] busy"},
        },
        call_provider="opencode-go",
        pool="go",
    )
    assert res_bracket["refused_provider_code"] == "prefill_cap_refused"

    # Refusals: prose 400, malformed 400, non-provider errors, 500, missing pool, missing error.
    refused_cases: list[tuple[Any, str | None, str | None]] = [
        ({"type": "provider.invalid-request", "status": 400, "response": {"body": "usage limit reached"}}, "opencode-go", "go"),
        ({"type": "provider.invalid-request", "status": 400, "response": {"body": "cluster at capacity"}}, "opencode-go", "go"),
        ({"type": "provider.invalid-request", "status": 400, "response": {"body": "{malformed"}}, "opencode-go", "go"),
        ({"type": "tool.execution", "status": 429}, "opencode-go", "go"),
        ({"type": "permission.rejected", "status": 402}, "opencode-go", "go"),
        ({"type": "provider.internal", "status": 500}, "opencode-go", "go"),
        ({"type": "provider.rate-limit", "status": 429}, "opencode-go", None),
        (None, "opencode-go", "go"),
    ]
    for err_obj, cp, pool_val in refused_cases:
        with pytest.raises(StateRefused) as caught:
            validate_after_refusal_error(err_obj, call_provider=cp, pool=pool_val)
        assert caught.value.code == "after_refusal_not_confirmed"


# ------------------------------------------------------------------ 6. Neon start/resume gate delegation


def test_neon_start_and_resume_delegate_to_h2_require_open(tmp_path):
    run_dir = tmp_path / "neon_gate_run"
    run_dir.mkdir()

    # Absent neon_gate table -> unknown_coverage.
    store_no_table = _make_full_store(include_neon_gate=False)
    try:
        caller_check = _seed_primary(store_no_table)
        with pytest.raises(StateRefused) as err:
            with store_no_table.write(start_write_modules()) as tx:
                sessions.start(
                    tx,
                    core_row=_neon_core_row("agy-no-table", run_dir=run_dir, cwd=tmp_path),
                    caller_check=caller_check,
                    now=800.0,
                )
        assert err.value.code == "unknown_coverage"
    finally:
        store_no_table.close()

    store = _make_full_store(include_neon_gate=True)
    try:
        caller_check = _seed_primary(store)
        room = Room.over(store)

        # Empty neon_gate table -> no_neon_gate_recorded.
        with pytest.raises(StateRefused) as err_empty:
            with store.write(start_write_modules()) as tx:
                sessions.start(
                    tx,
                    core_row=_neon_core_row("agy-empty", run_dir=run_dir, cwd=tmp_path),
                    caller_check=caller_check,
                    now=801.0,
                )
        assert err_empty.value.code == "no_neon_gate_recorded"

        # Closed gate -> neon_gate_closed.
        set_neon_gate(store, state="closed", expected_version=0, env=caller_check["env"])
        with pytest.raises(StateRefused) as err_closed:
            with store.write(start_write_modules()) as tx:
                sessions.start(
                    tx,
                    core_row=_neon_core_row("agy-closed", run_dir=run_dir, cwd=tmp_path),
                    caller_check=caller_check,
                    now=802.0,
                )
        assert err_closed.value.code == "neon_gate_closed"

        # Open gate -> start admitted (pool & pool_read stay None).
        set_neon_gate(store, state="open", expected_version=1, env=caller_check["env"])
        with store.write(start_write_modules()) as tx:
            started = sessions.start(
                tx,
                core_row=_neon_core_row("agy-live", run_dir=run_dir, cwd=tmp_path),
                caller_check=caller_check,
                now=803.0,
            )
        assert started["refused"] is False
        assert room.session("agy-live")["data"]["pool"] is None
        assert room.session("agy-live")["data"]["pool_read"] is None

        # Mark gen 1 drained and test next_generation (resume) with closed then re-opened gate.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET model = ?, drained_generation = 1 WHERE id = ?",
                ("antigravity/gemini-4-neon", "agy-live"),
            )

        set_neon_gate(store, state="closed", expected_version=2, env=caller_check["env"])
        with pytest.raises(StateRefused) as res_closed:
            with store.write(resume_write_modules()) as tx:
                sessions.next_generation(
                    tx,
                    session="agy-live",
                    expected_generation=1,
                    boot_id="boot-neon-2",
                    binding_sha256="c" * 64,
                    now=804.0,
                )
        assert res_closed.value.code == "neon_gate_closed"
        assert room.session("agy-live")["data"]["generation"] == 1

        set_neon_gate(store, state="open", expected_version=3, env=caller_check["env"])
        with store.write(resume_write_modules()) as tx:
            resumed = sessions.next_generation(
                tx,
                session="agy-live",
                expected_generation=1,
                boot_id="boot-neon-2",
                binding_sha256="c" * 64,
                now=805.0,
            )
        assert resumed["generation"] == 2
        snap2 = room.session("agy-live")["data"]
        assert snap2["generation"] == 2
        assert snap2["pool"] is None
        assert snap2["pool_read"] is None
    finally:
        store.close()


# ------------------------------------------------------------------ 7. Seal X7 delegation (programs.seal & quick stop)


def test_programs_seal_runs_f3_x7_atomically_and_rolls_back_on_blocker_error(monkeypatch):
    store = _make_full_store()
    try:
        caller_check = _seed_primary(store)
        env = caller_check["env"]
        alloc = Allocator(store)

        with store.write("state") as tx:
            for pid in ("[ap:PROG01]", "[ap:BLK001]", "[ap:BLK002]"):
                tx.execute(
                    """INSERT INTO programs (id, kind, title, lifecycle, excluded_families)
                       VALUES (?, 'full', ?, 'open', '[]')""",
                    (pid, f"Program {pid}"),
                )

        for pid in ("[ap:PROG01]", "[ap:BLK001]", "[ap:BLK002]"):
            alloc.create_queue_entry(
                row={"queue_key": pid, "program": pid, "class": "important", "care": "strict"},
                env=env,
            )
        alloc.create_hold(
            row={
                "hold_id": "h-pair",
                "queue_key": "[ap:PROG01]",
                "program": "[ap:PROG01]",
                "release_kind": "sealed",
                "reason_text": "wait for BLK001 and BLK002",
            },
            blockers=["[ap:BLK001]", "[ap:BLK002]"],
            env=env,
        )

        # Calling programs.seal without "alloc" in tx.modules refuses missing_store_module.
        with pytest.raises(StateRefused) as mod_err:
            with store.write(("purge", "state", "supervision")) as tx:
                programs.seal(tx, id="[ap:BLK001]", caller="ses_primary", env=env, now=900.0)
        assert mod_err.value.code == "missing_store_module"
        assert "alloc" in mod_err.value.details["missing_modules"]

        # Sealing BLK001 deletes BLK001's queue row atomically while keeping h-pair active (BLK002 still open).
        with store.write(seal_write_modules()) as tx:
            s1 = programs.seal(tx, id="[ap:BLK001]", caller="ses_primary", env=env, now=901.0)
        assert s1["sealed"] is True
        assert store.read("SELECT * FROM alloc_queue WHERE program = ?", ("[ap:BLK001]",)) == []
        h_mid = store.read("SELECT state, released_by FROM alloc_holds WHERE hold_id = 'h-pair'")[0]
        assert h_mid["state"] == "active"
        assert h_mid["released_by"] is None

        # Blocker read error inside X7 rolls back the ENTIRE seal (lifecycle stays open, queue & hold intact).
        orig_program = Room.program

        def _failing_program(self, program_id: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
            if program_id == "[ap:BLK001]":
                return {"ok": False, "code": "unknown_coverage", "message": "injected blocker read error"}
            return orig_program(self, program_id, *args, **kwargs)

        monkeypatch.setattr(Room, "program", _failing_program)
        with pytest.raises(Exception):
            with store.write(seal_write_modules()) as tx:
                programs.seal(tx, id="[ap:BLK002]", caller="ses_primary", env=env, now=902.0)
        monkeypatch.setattr(Room, "program", orig_program)

        assert store.read("SELECT lifecycle FROM programs WHERE id = '[ap:BLK002]'")[0]["lifecycle"] == "open"
        assert len(store.read("SELECT * FROM alloc_queue WHERE program = '[ap:BLK002]'")) == 1
        assert store.read("SELECT state FROM alloc_holds WHERE hold_id = 'h-pair'")[0]["state"] == "active"

        # Sealing BLK002 cleanly deletes BLK002's queue row AND releases h-pair atomically.
        with store.write(seal_write_modules()) as tx:
            s2 = programs.seal(tx, id="[ap:BLK002]", caller="ses_primary", env=env, now=903.0)
        assert s2["sealed"] is True
        assert store.read("SELECT * FROM alloc_queue WHERE program = ?", ("[ap:BLK002]",)) == []
        h_done = store.read(
            "SELECT state, released_at, released_by FROM alloc_holds WHERE hold_id = 'h-pair'"
        )[0]
        assert h_done["state"] == "released"
        assert h_done["released_at"] == 903.0
        assert h_done["released_by"] == "ses_primary"
    finally:
        store.close()


def test_quick_program_done_stop_runs_f3_x7_atomically():
    store = _make_full_store()
    try:
        caller_check = _seed_primary(store)
        primary_env = caller_check["env"]
        alloc = Allocator(store)

        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO programs (id, kind, title, lifecycle, excluded_families)
                   VALUES ('[ap:PROG01]', 'full', 'Main Program', 'open', '[]')"""
            )
            tx.execute(
                """INSERT INTO programs (id, kind, title, lifecycle, excluded_families)
                   VALUES ('[ap:QPROG1]', 'quick', 'Quick Program', 'open', '[]')"""
            )
            tx.execute(
                """INSERT INTO sessions
                       (id, engine, program, program_kind, role, seat, holds_seat, covered_seq, close_on_done, started_at)
                   VALUES ('ses_qlead', 'opencode', '[ap:QPROG1]', 'program', 'worker',
                           'program:[ap:QPROG1]', 1, 0, 1, 1000.0)"""
            )
            tx.execute(
                """INSERT INTO messages
                       (key, kind, sender, "to", body, wake, delivery, created_at, state,
                        passed_to, claims, passed_at, passed_seq)
                   VALUES ('m-q1', 'steer', 'ses_primary', 'ses_qlead', 'finish quick job',
                           'now', 'steer', 1001.0, 'passed', 'ses_qlead', 1, 1002.0, 1)"""
            )
            m1_id = int(tx.execute("SELECT id FROM messages WHERE key = 'm-q1'").fetchone()["id"])

        for pid in ("[ap:PROG01]", "[ap:QPROG1]"):
            alloc.create_queue_entry(
                row={"queue_key": pid, "program": pid, "class": "important", "care": "strict"},
                env=primary_env,
            )
        alloc.create_hold(
            row={
                "hold_id": "h-quick",
                "queue_key": "[ap:PROG01]",
                "program": "[ap:PROG01]",
                "release_kind": "sealed",
                "reason_text": "wait for quick program QPROG1",
            },
            blockers=["[ap:QPROG1]"],
            env=primary_env,
        )

        stop_res = sessions.stop(
            store,
            caller="ses_qlead",
            covers=m1_id,
            kind="done",
            env={"OPENCODE_SESSION_ID": "ses_qlead"},
            now=1100.0,
        )
        assert stop_res["changed"] is True
        assert stop_res["seal"] is not None
        assert stop_res["seal"]["sealed"] is True
        assert store.read("SELECT lifecycle FROM programs WHERE id = '[ap:QPROG1]'")[0]["lifecycle"] == "sealed"
        assert store.read("SELECT * FROM alloc_queue WHERE program = '[ap:QPROG1]'") == []
        h_after = store.read(
            "SELECT state, released_at, released_by FROM alloc_holds WHERE hold_id = 'h-quick'"
        )[0]
        assert h_after["state"] == "released"
        assert h_after["released_at"] == 1100.0
        assert h_after["released_by"] == "ses_qlead"
    finally:
        store.close()
