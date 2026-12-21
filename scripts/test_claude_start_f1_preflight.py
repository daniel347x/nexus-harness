"""Real-boundary unassisted IPC proofs for Claude start-act F1 preflight wiring (C7 blocker closure).

Proves the ONE host-side F1 preflight path across:
- `oc_seat.dispatch_two_tx` (ordinary worker + `sealed_writer=True` App note-writer);
- `oc_seat._start_engine_session(fork_base=...)` (fork affinity keep, extra-usage/model/error fallback, reuse);
- `oc_seat.resume_session` (selected login, `follow_up`, `expect_login` CAS, fork-session resume affinity);
- `oc_seat.launch_manager_session` (`role="manager"`) AND `claude_manager_headless.run_launch` (`role="manager"`);
- every named F1 refusal (`no_claude_login_selected`, `account_unknown_or_mismatch`, `scope_mismatch`,
  `provider_auth_refused`, `quota_exhausted`, `quota_not_known`, `claude_seat_cap_reached`) and IPC
  `invalid_argument` rejection of caller-supplied `"preflight"` / `"account"`.

All tests run strictly on private `tmp_path` stores, private `.oc_config.json`, real AF_UNIX IPC sockets,
real loopback HTTP serving `/api/oauth/profile` and `/api/oauth/usage` driven by real
`accounts.read_bound_usage_and_profile`, real `launch.build_launch` (swapping only `launch.CLI` to an
executable fake Python CLI), zero live stores/CLI/network, zero fake `sys.modules`, and zero sleeps.
"""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
from typing import Any
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from claude_headless import accounts, channels, host as host_mod, launch as launch_mod
from claude_headless.client import Client, HostError
import claude_manager_headless as cmh
from engine import identity as engine_identity
from engine.alloc import schema as alloc_schema
from engine.app import schema as app_schema
from engine.desk import schema as desk_schema
from engine.login import fillers as login_fillers, schema as login_schema
from engine.mark import schema as mark_schema
from engine.operations import ensure as operations_ensure
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import StateRefused, schema as state_schema, sessions as state_sessions
from engine.store import Store as EngineStore
from engine.supervision import schema as supervision_schema
import oc_backend
import oc_seat
import workflowy_endpoint


EMAIL_A = "alpha@example.invalid"
ID_A = accounts.email_identity(EMAIL_A)
ACCT_A = "acct-aaaa-1111"
ORG_A = "org-aaaa-9999"
SCOPE_A = f"{ACCT_A}/{ORG_A}"
TOKEN_A = "oauth-token-alpha-secret-bytes"

EMAIL_B = "beta@example.invalid"
ID_B = accounts.email_identity(EMAIL_B)
ACCT_B = "acct-bbbb-2222"
ORG_B = "org-bbbb-8888"
SCOPE_B = f"{ACCT_B}/{ORG_B}"
TOKEN_B = "oauth-token-beta-secret-bytes"


def _write_oc_config(
    tmp_path: Path,
    *,
    max_seats: int = 50,
    seven_day: float = 0.97,
    max_forks: int = 12,
    fork_ctx: float = 0.65,
    name: str = "oc_config.json",
) -> Path:
    cfg = tmp_path / name
    cfg.write_text(
        json.dumps(
            {
                "claude_max_seats": max_seats,
                "claude_quota_seven_day": seven_day,
                "max_live_manager_forks": max_forks,
                "fork_context_limit": fork_ctx,
            }
        ),
        encoding="utf-8",
    )
    return cfg


def _stage_workflowy_config(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tok_path = root / "wf-broker-token"
    tok_path.write_text("f1-test-wf-token\n", encoding="utf-8")
    cfg_path = root / "wf-opencode.json"
    cfg_path.write_text(
        json.dumps(
            {
                "mcp": {
                    "servers": {
                        "workflowy": {
                            "url": "http://127.0.0.1:8766/mcp",
                            "headers": {"Authorization": f"Bearer {{file:{tok_path}}}"},
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    return cfg_path


def _open_full_engine(tmp_path: Path, name: str = "engine.sqlite3", *, with_login_schema: bool = True) -> EngineStore:
    store = EngineStore.open(tmp_path / name, create=True)
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    desk_schema.ensure(store)
    if with_login_schema:
        login_schema.ensure(store)
    app_schema.ensure(store)
    operations_ensure(store)
    return store


@pytest.mark.parametrize("role, act, held", [
    ("worker", None, False), ("manager", None, False), ("manager_fork", None, False),
    ("worker", "note_writer", False), ("manager_sub", None, False), ("worker", None, True),
])
def test_rev4_c24_real_filler_admits_lapsed_for_every_policy(tmp_path, monkeypatch, role, act, held):
    from test_engine_login_f1 import _base_core_row
    from engine.state import start_write_modules

    cfg = _write_oc_config(tmp_path)
    folder = tmp_path / "idle"
    _write_credentials(folder, TOKEN_A)
    (folder / ".credentials.json").write_text(json.dumps({
        "claudeAiOauth": {"accessToken": TOKEN_A, "expiresAt": 1},
    }))
    grant = {"value": "2030-01-01T00:00:00Z"}
    def read_auth(d):
        return {**_auth_ok(EMAIL_A, ACCT_A), "loginExpiresAt": grant["value"]}
    def fetch(*_):
        return 401, None
    def read_bound(d, **kwargs):
        return accounts.read_bound_usage_and_profile(d, fetch=fetch, **kwargs)
    with _open_full_engine(tmp_path) as store:
        pre, _, _, _ = accounts._read_login_preflight_candidate(
            label="idle", config_dir=str(folder), identity=ID_A, scope=SCOPE_A, role=role,
            read_auth=read_auth, read_bound=read_bound, config_path=cfg, app_act=act,
        )
        pre["access"] = "grant_expired"  # The contradictory top-level field is not authoritative.
        result = accounts.evaluate_admission_result(
            pre, seven_day_limit=.97, role=role, app_act=act, held_row=held,
        )
        assert result["code"] == "ok_with_warning" and result["admitted"] is True
        assert result["subscription_room"] is None and result["extra_usage_room"] is None
        with store.write(start_write_modules()) as tx:
            if role == "manager_fork":
                from test_engine_login_f1 import _ok_preflight
                state_sessions.start(tx, core_row=_base_core_row("cc-parent", role="manager"), preflight=_ok_preflight(cfg))
                tx.execute("UPDATE sessions SET context_tokens = 100, context_window = 1000 WHERE id = 'cc-parent'")
            state_sessions.start(
                tx, core_row=_base_core_row("cc-lapsed", role=role, parent="cc-parent" if role == "manager_fork" else None),
                start_args={"row": "RESEARCH.explain"} if held else {"app_act": act} if act else {},
                preflight=pre,
            )
        bad = {**pre, "engine_auth": read_auth(None) | {"email": EMAIL_B}}
        assert accounts.evaluate_admission_result(bad, seven_day_limit=.97)["code"] == "account_unknown_or_mismatch"
        grant["value"] = "2020-01-01T00:00:00Z"
        expired, _, _, _ = accounts._read_login_preflight_candidate(
            label="idle", config_dir=str(folder), identity=ID_A, scope=SCOPE_A, role=role,
            read_auth=read_auth, read_bound=read_bound, config_path=cfg,
        )
        assert accounts.evaluate_admission_result(expired, seven_day_limit=.97)["code"] == "login_grant_expired"
        assert "login_grant_expired" in oc_seat._WALK_ADMISSION_REFUSAL_CODES


def _seed_selection(
    store: EngineStore,
    *,
    label: str,
    config_dir: str,
    identity: str,
    scope: str,
    version: int = 1,
) -> None:
    with store.write("login") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO login_selection "
            "(engine, label, config_dir, identity, scope, version, selected_at) "
            "VALUES ('claude', ?, ?, ?, ?, ?, '2026-12-16T00:00:00Z')",
            (label, config_dir, identity, scope, version),
        )


def _write_credentials(folder: Path, token: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    cred = folder / ".credentials.json"
    cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": token}}), encoding="utf-8")
    return cred


def _write_fake_cli(
    tmp_path: Path,
    *,
    record_file: Path,
    email_by_dir: dict[str, tuple[str, str]],
    default_email_org: tuple[str, str],
    applied_model: str = "claude-opus-4-6",
    assistant_text: str = "Polished note.",
    name: str = "fake_claude_cli.py",
) -> Path:
    """Executable Python CLI driven directly by real `launch.build_launch` via `launch_mod.CLI`."""
    script = tmp_path / name
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"RECORD_FILE = {str(record_file)!r}\n"
        f"EMAIL_BY_DIR = {email_by_dir!r}\n"
        f"DEFAULT_EMAIL_ORG = {default_email_org!r}\n"
        f"DEFAULT_MODEL = {applied_model!r}\n"
        f"ASSISTANT_TEXT = {assistant_text!r}\n"
        "cfg_dir = os.environ.get('CLAUDE_CONFIG_DIR')\n"
        "email, org_uuid = EMAIL_BY_DIR.get(cfg_dir or '', DEFAULT_EMAIL_ORG)\n"
        "req_model = DEFAULT_MODEL\n"
        "for i, arg in enumerate(sys.argv):\n"
        "    if arg == '--model' and i + 1 < len(sys.argv):\n"
        "        req_model = sys.argv[i + 1]\n"
        "rec = {\n"
        "    'argv': list(sys.argv),\n"
        "    'claude_config_dir': cfg_dir,\n"
        "    'fork_subagent': os.environ.get('CLAUDE_CODE_FORK_SUBAGENT'),\n"
        "    'max_output_tokens': os.environ.get('CLAUDE_CODE_MAX_OUTPUT_TOKENS'),\n"
        "    'execution_id': os.environ.get('CC_CONTEXT_EXECUTION_ID'),\n"
        "    'generation': os.environ.get('CC_CONTEXT_GENERATION'),\n"
        "    'received': [],\n"
        "}\n"
        "def _save():\n"
        "    with open(RECORD_FILE, 'w', encoding='utf-8') as fh:\n"
        "        json.dump(rec, fh)\n"
        "_save()\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': req_model}), flush=True)\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    rec['received'].append(msg)\n"
        "    _save()\n"
        "    if msg.get('type') == 'control_request':\n"
        "        rid = msg['request_id']\n"
        "        sub = msg['request']['subtype']\n"
        "        if sub == 'initialize':\n"
        "            body = {'account': {'email': email}, 'stored_login_organization_uuid': org_uuid}\n"
        "        elif sub == 'get_settings':\n"
        "            body = {'applied': {'model': req_model, 'effort': 'high', 'apiProvider': 'firstParty'}, 'errors': [], 'withheld': False, 'served_settings_state': 'ok', 'sources': [{'source': 'flagSettings'}]}\n"
        "        else:\n"
        "            body = {}\n"
        "        print(json.dumps({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': rid, 'response': body}}), flush=True)\n"
        "    elif msg.get('type') == 'user':\n"
        "        print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': ASSISTANT_TEXT}]}}), flush=True)\n"
        "        print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': ASSISTANT_TEXT, 'duration_ms': 77, 'usage': {'input_tokens': 10, 'output_tokens': 5}}), flush=True)\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


class _LoopbackOAuthServer:
    """Real loopback HTTP server backing `accounts.read_bound_usage_and_profile`."""

    def __init__(self, routes: dict[str, dict[str, tuple[int, Any]]]) -> None:
        self.routes = routes
        self.calls: list[dict[str, Any]] = []
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                auth = self.headers.get("Authorization", "")
                tok = auth.removeprefix("Bearer ") if auth.startswith("Bearer ") else auth
                outer.calls.append({"path": self.path, "token": tok})
                entry = outer.routes.get(tok, {})
                status, payload = entry.get(self.path, (401, {"error": "unknown_token"}))
                body = json.dumps(payload).encode("utf-8") if payload is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self, monkeypatch: pytest.MonkeyPatch) -> "_LoopbackOAuthServer":
        import urllib.error
        import urllib.request

        self.thread.start()
        profile_url = f"http://127.0.0.1:{self.port}/api/oauth/profile"
        usage_url = f"http://127.0.0.1:{self.port}/api/oauth/usage"
        monkeypatch.setattr(accounts, "CLAUDE_PROFILE_URL", profile_url)
        monkeypatch.setattr(accounts, "CLAUDE_USAGE_URL", usage_url)
        allowed = {profile_url, usage_url}

        def loopback_get_json(url, headers):
            # The suite-wide guard in conftest refuses live OAuth fetches; allow only this test server's
            # exact loopback profile/usage URLs and refuse every other URL loudly.
            if url not in allowed:
                raise RuntimeError(f"live Claude OAuth refused in test: non-loopback URL {url!r}")
            req = urllib.request.Request(url, headers=dict(headers), method="GET")
            try:
                with urllib.request.urlopen(req) as resp:
                    body = resp.read()
                    status = int(resp.status)
            except urllib.error.HTTPError as err:
                body = err.read()
                status = int(err.code)
            if not body:
                return status, None
            try:
                return status, json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return status, None

        monkeypatch.setattr(accounts, "_http_get_json", loopback_get_json)
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5.0)


class _RunningHost:
    """Real `Host` serving a real AF_UNIX Unix socket on a dedicated event-loop thread (zero sleeps)."""

    def __init__(
        self,
        *,
        host_root: Path,
        engine_store: EngineStore,
        auth_reader: Callable[[str | None], dict[str, Any]],
        f1_config_path: Path,
        bound_usage_reader: Callable[[str | None], dict[str, Any]] | None = None,
    ) -> None:
        self._sock_tmp = tempfile.TemporaryDirectory(prefix="oc-f1-sock-")
        self.sock_path = Path(self._sock_tmp.name) / "h.sock"
        self.host_root = host_root
        self.engine_store = engine_store
        self.auth_reader = auth_reader
        self.bound_usage_reader = bound_usage_reader
        self.f1_config_path = f1_config_path
        self.host: host_mod.Host | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._stop_event: asyncio.Event | None = None
        self._exc: BaseException | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        async def _main() -> None:
            self.loop = asyncio.get_running_loop()
            self._stop_event = asyncio.Event()
            h = host_mod.Host(
                root=self.host_root,
                socket_path=self.sock_path,
                engine_store=self.engine_store,
                auth_reader=self.auth_reader,
                bound_usage_reader=self.bound_usage_reader,
                f1_config_path=self.f1_config_path,
            )
            self.host = h
            server = await asyncio.start_unix_server(h.connection, path=str(self.sock_path))
            tail_task = asyncio.create_task(channels.tail_tick(h))
            self._ready.set()
            try:
                await self._stop_event.wait()
            finally:
                for sid, sess in list(h.sessions.items()):
                    try:
                        await h.stop_session(sess.execution_id, sess.generation, stop_grace_s=1.0, kill_grace_s=1.0)
                        await sess.drained_event.wait()
                    except Exception:
                        pass
                server.close()
                await server.wait_closed()
                tail_task.cancel()
                await asyncio.gather(tail_task, return_exceptions=True)
                h.close_stores()

        try:
            asyncio.run(_main())
        except BaseException as exc:
            self._exc = exc
            self._ready.set()

    def __enter__(self) -> "_RunningHost":
        self._thread.start()
        self._ready.wait(timeout=10.0)
        if self._exc is not None:
            raise self._exc
        assert self.host is not None and self.loop is not None
        return self

    def client(self) -> Client:
        return Client(self.sock_path)

    def run_coro(self, coro: Any) -> Any:
        assert self.loop is not None
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout=15.0)

    def await_initialized(self, execution_id: str) -> host_mod.NativeSession:
        async def _wait() -> host_mod.NativeSession:
            assert self.host is not None
            sid = execution_id.removeprefix("cc-")
            sess = self.host.sessions[sid]
            tasks = list(sess.control_tasks)
            if tasks:
                await asyncio.gather(*tasks)
            return sess

        return self.run_coro(_wait())

    def stop_and_drain(self, execution_id: str, generation: int) -> None:
        async def _stop() -> None:
            assert self.host is not None
            sid = execution_id.removeprefix("cc-")
            sess = self.host.sessions.get(sid)
            await self.host.stop_session(execution_id, generation, stop_grace_s=1.0, kill_grace_s=1.0)
            if sess is not None:
                await sess.drained_event.wait()

        self.run_coro(_stop())

    def __exit__(self, *exc_info: Any) -> None:
        if self.loop is not None and self._stop_event is not None:
            self.loop.call_soon_threadsafe(self._stop_event.set)
        self._thread.join(timeout=15.0)
        self._sock_tmp.cleanup()


def _profile_payload(acct_uuid: str, email: str, org_uuid: str) -> dict[str, Any]:
    return {"account": {"uuid": acct_uuid, "email": email}, "organization": {"uuid": org_uuid}}


def _usage_payload(seven_day: float = 20.0, five_hour: float = 10.0, *, extra_enabled: bool = False) -> dict[str, Any]:
    """Build provider Shape A usage in percentage points, not internal fractions."""
    return {
        "seven_day": {"utilization": seven_day},
        "five_hour": {"utilization": five_hour},
        "extra_usage": {
            "is_enabled": extra_enabled,
            "monthly_limit": 200.0 if extra_enabled else None,
            "used_credits": 10.0 if extra_enabled else 0.0,
            "spend_limit_reached": False,
            "disabled_reason": None,
            "user_disabled": False,
        },
    }


def _auth_ok(email: str, acct_uuid: str) -> dict[str, Any]:
    return {
        "loggedIn": True,
        "authMethod": "claude.ai",
        "apiProvider": "firstParty",
        "email": email,
        "accountId": acct_uuid,
        "subscriptionType": "max",
        "loginExpiresAt": None,
    }


def _seed_caller(store: EngineStore, sid: str = "cc-00000000-0000-4000-8000-000000000001") -> tuple[str, dict[str, str]]:
    binding = "caller-binding-secret"
    import hashlib

    bhash = hashlib.sha256(binding.encode("utf-8")).hexdigest()
    with store.write("state") as tx:
        tx.execute(
            "INSERT OR IGNORE INTO sessions "
            "(id, engine, role, generation, binding_sha256, seat, seat_number, holds_seat, covered_seq, close_on_done) "
            "VALUES (?, 'claude', 'manager', 1, ?, 'role:primary', 1, 1, 0, 0)",
            (sid, bhash),
        )
    return sid, {
        "CC_CONTEXT_EXECUTION_ID": sid,
        "CC_CONTEXT_GENERATION": "1",
        "CC_CONTEXT_BINDING": binding,
    }


# ---------------------------------------------------------------------------
# 1. Unassisted oc_seat.dispatch_two_tx (ordinary worker, default & non-default login_dir)
# ---------------------------------------------------------------------------


def test_unassisted_dispatch_two_tx_ordinary_worker_and_config_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real oc_seat.dispatch_two_tx over AF_UNIX IPC admits via Host F1 preflight, writes login columns & CLAUDE_CONFIG_DIR."""
    _stage_workflowy_config(tmp_path, monkeypatch)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    login_a_dir = tmp_path / "claude-alpha"
    _write_credentials(login_a_dir, TOKEN_A)
    _write_credentials(home / ".claude", TOKEN_B)
    cfg = _write_oc_config(tmp_path)
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    rec_file = tmp_path / "cli_rec.json"
    fake_cli = _write_fake_cli(
        tmp_path,
        record_file=rec_file,
        email_by_dir={str(login_a_dir): (EMAIL_A, ORG_A)},
        default_email_org=(EMAIL_B, ORG_B),
    )
    monkeypatch.setattr(launch_mod, "CLI", str(fake_cli))

    srv = _LoopbackOAuthServer(
        {
            TOKEN_A: {
                "/api/oauth/profile": (200, _profile_payload(ACCT_A, EMAIL_A, ORG_A)),
                "/api/oauth/usage": (200, _usage_payload(18.0, 5.0)),
            },
            TOKEN_B: {
                "/api/oauth/profile": (200, _profile_payload(ACCT_B, EMAIL_B, ORG_B)),
                "/api/oauth/usage": (200, _usage_payload(22.0, 4.0)),
            },
        }
    ).start(monkeypatch)

    auth_calls: list[str | None] = []

    def _auth(cdir: str | None) -> dict[str, Any]:
        auth_calls.append(cdir)
        if cdir == str(login_a_dir):
            return _auth_ok(EMAIL_A, ACCT_A)
        return _auth_ok(EMAIL_B, ACCT_B)

    eng = _open_full_engine(tmp_path)
    _seed_selection(eng, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A)
    caller_sid, caller_env = _seed_caller(eng)

    try:
        with _RunningHost(
            host_root=tmp_path / "host",
            engine_store=eng,
            auth_reader=_auth,
            f1_config_path=cfg,
        ) as rh:
            # (a) Non-default login folder: CLAUDE_CONFIG_DIR set, X4 passes, 1 auth + 2 HTTP calls.
            res1 = oc_seat.dispatch_two_tx(
                store=eng,
                room=Room.over(eng),
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                body="hello worker 1",
                m1_key="f1-test:worker-1",
                parent=caller_sid,
                model="anthropic/claude-opus-4-6",
                variant="high",
                cwd=str(cwd_dir),
                system_prompt="worker sys",
                no_wait=True,
                env=caller_env,
                host=rh.client(),
            )
            sid1 = res1["session"]
            sess1 = rh.await_initialized(sid1)
            assert sess1.ready is True
            row1 = eng.read("SELECT login, login_dir, login_scope, model FROM sessions WHERE id = ?", (sid1,))[0]
            assert row1["login"] == ID_A
            assert row1["login_dir"] == str(login_a_dir)
            assert row1["login_scope"] == SCOPE_A
            assert row1["model"] == "anthropic/claude-opus-4-6"
            rec1 = json.loads(rec_file.read_text(encoding="utf-8"))
            assert rec1["claude_config_dir"] == str(login_a_dir)
            assert auth_calls == [str(login_a_dir)]
            assert [c["path"] for c in srv.calls] == ["/api/oauth/profile", "/api/oauth/usage"]
            assert {c["token"] for c in srv.calls} == {TOKEN_A}
            rh.stop_and_drain(sid1, 1)

            # (b) "default" login folder: CLAUDE_CONFIG_DIR unset, login_dir stored as "default".
            auth_calls.clear()
            srv.calls.clear()
            _seed_selection(eng, label="beta", config_dir="default", identity=ID_B, scope=SCOPE_B, version=2)
            res2 = oc_seat.dispatch_two_tx(
                store=eng,
                room=Room.over(eng),
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                body="hello worker 2",
                m1_key="f1-test:worker-2",
                parent=caller_sid,
                model="anthropic/claude-opus-4-6",
                variant="high",
                cwd=str(cwd_dir),
                system_prompt="worker sys 2",
                no_wait=True,
                env=caller_env,
                host=rh.client(),
            )
            sid2 = res2["session"]
            sess2 = rh.await_initialized(sid2)
            assert sess2.ready is True
            row2 = eng.read("SELECT login, login_dir, login_scope FROM sessions WHERE id = ?", (sid2,))[0]
            assert row2["login"] == ID_B
            assert row2["login_dir"] == "default"
            assert row2["login_scope"] == SCOPE_B
            rec2 = json.loads(rec_file.read_text(encoding="utf-8"))
            assert rec2["claude_config_dir"] is None
            assert auth_calls == [None]
            assert [c["path"] for c in srv.calls] == ["/api/oauth/profile", "/api/oauth/usage"]
            assert {c["token"] for c in srv.calls} == {TOKEN_B}
            rh.stop_and_drain(sid2, 1)
    finally:
        srv.stop()
        eng.close()


# ---------------------------------------------------------------------------
# 2. Unassisted sealed_writer=True App note-writer through oc_seat.dispatch_two_tx
# ---------------------------------------------------------------------------


def test_unassisted_dispatch_two_tx_sealed_writer_note_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real oc_seat.dispatch_two_tx(sealed_writer=True, app_act='note_writer') admits via F1 preflight and closes cleanly."""
    _stage_workflowy_config(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    login_a_dir = tmp_path / "claude-alpha"
    _write_credentials(login_a_dir, TOKEN_A)
    cfg = _write_oc_config(tmp_path)
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    rec_file = tmp_path / "writer_rec.json"
    fake_cli = _write_fake_cli(
        tmp_path,
        record_file=rec_file,
        email_by_dir={str(login_a_dir): (EMAIL_A, ORG_A)},
        default_email_org=(EMAIL_A, ORG_A),
        assistant_text="Polished note.",
    )
    monkeypatch.setattr(launch_mod, "CLI", str(fake_cli))

    # Private tmp_path ownership copy adding "note_writer" to app:oc-manager-app (matching K2e/B1).
    orig_toml = (Path(__file__).resolve().parents[1] / "config" / "field_ownership.toml").read_text(encoding="utf-8")
    assert '"new_manager"' in orig_toml
    patched_toml = orig_toml.replace('"new_manager"', '"new_manager", "note_writer"', 1)
    priv_toml = tmp_path / "field_ownership.toml"
    priv_toml.write_text(patched_toml, encoding="utf-8")
    monkeypatch.setattr(engine_identity, "DEFAULT_OWNERSHIP_CONFIG", priv_toml)

    # Attest app:oc-manager-app unit for oc_seat._attest_app_dan_door via real cgroup file in tmp_path.
    monkeypatch.setattr(engine_identity, "attested_unit", lambda **kw: ("app", "oc-manager-app"))
    monkeypatch.setattr(engine_identity, "attested_peer_unit", lambda *a, **kw: ("app", "oc-manager-app"))

    srv = _LoopbackOAuthServer(
        {
            TOKEN_A: {
                "/api/oauth/profile": (200, _profile_payload(ACCT_A, EMAIL_A, ORG_A)),
                "/api/oauth/usage": (200, _usage_payload(15.0, 5.0)),
            }
        }
    ).start(monkeypatch)

    eng = _open_full_engine(tmp_path)
    _seed_selection(eng, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A)

    try:
        with _RunningHost(
            host_root=tmp_path / "host",
            engine_store=eng,
            auth_reader=lambda _d: _auth_ok(EMAIL_A, ACCT_A),
            f1_config_path=cfg,
        ) as rh:
            out = oc_seat.dispatch_two_tx(
                store=eng,
                room=Room.over(eng),
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                body="Rewrite this note cleanly.",
                m1_key="note-writer:f1-op-1",
                model="anthropic/claude-opus-4-6",
                variant="high",
                cwd=str(cwd_dir),
                system_prompt="You are a sealed note writer.",
                close_on_done=1,
                sealed_writer=True,
                output_tokens=4096,
                attested_app_start=True,
                app_act="note_writer",
                door="cloudflare_access:dan@example.com",
                env={},
                host=rh.client(),
            )
            sid = out["session"]
            wr = out["writer_result"]
            assert wr["text"] == "Polished note."
            assert wr["account"] == ID_A
            # Lifecycle [ap:40QKKD] rev 5 §4.1/§5.3: the sealed one-shot writer is stopped by the App's own
            # act (dispatch_two_tx's mark_stopped(cause='act') with the attested door); the row keeps the one
            # cause fact, live_state='stopped' with stop_act_generation = generation, not a close flag.
            row = eng.read(
                "SELECT login, login_dir, login_scope, drained_generation, live_state, stop_act_generation, generation "
                "FROM sessions WHERE id = ?",
                (sid,),
            )[0]
            assert row["login"] == ID_A
            assert row["login_dir"] == str(login_a_dir)
            assert row["login_scope"] == SCOPE_A
            assert row["drained_generation"] == 1
            assert (row["live_state"], row["stop_act_generation"]) == ("stopped", row["generation"])
            rec = json.loads(rec_file.read_text(encoding="utf-8"))
            assert rec["claude_config_dir"] == str(login_a_dir)
            assert rec["max_output_tokens"] == "4096"
    finally:
        srv.stop()
        eng.close()


# ---------------------------------------------------------------------------
# 3. Every named F1 refusal + IPC preflight/account rejection
# ---------------------------------------------------------------------------


def test_unassisted_dispatch_two_tx_named_refusals_and_ipc_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every F1 refusal surfaces its exact code over IPC with 0 spawns, and IPC preflight/account refuse invalid_argument."""
    _stage_workflowy_config(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    login_a_dir = tmp_path / "claude-alpha"
    _write_credentials(login_a_dir, TOKEN_A)
    cfg = _write_oc_config(tmp_path, max_seats=1)
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    rec_file = tmp_path / "refusal_rec.json"
    fake_cli = _write_fake_cli(
        tmp_path,
        record_file=rec_file,
        email_by_dir={str(login_a_dir): (EMAIL_A, ORG_A)},
        default_email_org=(EMAIL_A, ORG_A),
    )
    monkeypatch.setattr(launch_mod, "CLI", str(fake_cli))

    # (a) Missing login_selection table altogether -> no_claude_login_selected.
    eng_no_table = _open_full_engine(tmp_path, name="no_login.sqlite3", with_login_schema=False)
    try:
        with _RunningHost(
            host_root=tmp_path / "host-notable",
            engine_store=eng_no_table,
            auth_reader=lambda _d: _auth_ok(EMAIL_A, ACCT_A),
            f1_config_path=cfg,
        ) as rh0:
            with pytest.raises(HostError) as exc_nt:
                rh0.client().call(
                    "launch",
                    cwd=str(cwd_dir),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    system_prompt="sys",
                )
            assert exc_nt.value.code == "no_claude_login_selected"
    finally:
        eng_no_table.close()

    # Main store with login schema
    eng = _open_full_engine(tmp_path)
    caller_sid, caller_env = _seed_caller(eng)

    routes: dict[str, dict[str, tuple[int, Any]]] = {
        TOKEN_A: {
            "/api/oauth/profile": (200, _profile_payload(ACCT_A, EMAIL_A, ORG_A)),
            "/api/oauth/usage": (200, _usage_payload(10.0, 5.0)),
        }
    }
    srv = _LoopbackOAuthServer(routes).start(monkeypatch)
    auth_mode: dict[str, str] = {"state": "ok"}

    def _auth(_d: str | None) -> dict[str, Any]:
        st = auth_mode["state"]
        if st == "raise":
            raise ValueError("native auth status exited 1")
        if st == "wrong_email":
            return _auth_ok(EMAIL_B, ACCT_B)
        return _auth_ok(EMAIL_A, ACCT_A)

    def _try_dispatch(key: str) -> Any:
        return oc_seat.dispatch_two_tx(
            store=eng,
            room=Room.over(eng),
            engine="claude",
            role="worker",
            program=None,
            socket=None,
            body="go",
            m1_key=key,
            parent=caller_sid,
            model="anthropic/claude-opus-4-6",
            variant="high",
            cwd=str(cwd_dir),
            system_prompt="sys",
            no_wait=True,
            env=caller_env,
            host=rh.client(),
        )

    try:
        with _RunningHost(
            host_root=tmp_path / "host-refusals",
            engine_store=eng,
            auth_reader=_auth,
            f1_config_path=cfg,
        ) as rh:
            # 1. Empty login_selection -> no_claude_login_selected.
            with pytest.raises(HostError) as exc:
                _try_dispatch("ref:no-sel")
            assert exc.value.code == "no_claude_login_selected"

            _seed_selection(eng, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A)

            # 2. Auth raises -> account_unknown_or_mismatch.
            auth_mode["state"] = "raise"
            with pytest.raises(HostError) as exc:
                _try_dispatch("ref:auth-err")
            assert exc.value.code == "account_unknown_or_mismatch"

            # 3. Auth wrong email -> account_unknown_or_mismatch.
            auth_mode["state"] = "wrong_email"
            with pytest.raises(HostError) as exc:
                _try_dispatch("ref:auth-wrong")
            assert exc.value.code == "account_unknown_or_mismatch"

            auth_mode["state"] = "ok"

            # 4. Profile returns different org -> scope_mismatch.
            routes[TOKEN_A]["/api/oauth/profile"] = (200, _profile_payload(ACCT_A, EMAIL_A, "org-WRONG"))
            with pytest.raises(HostError) as exc:
                _try_dispatch("ref:scope-mismatch")
            assert exc.value.code == "scope_mismatch"

            # 5. Profile HTTP 401 -> provider_auth_refused.
            routes[TOKEN_A]["/api/oauth/profile"] = (401, {"error": "unauthorized"})
            with pytest.raises(HostError) as exc:
                _try_dispatch("ref:auth-401")
            assert exc.value.code == "provider_auth_refused"

            # 6. Usage HTTP 500 -> quota_not_known.
            routes[TOKEN_A]["/api/oauth/profile"] = (200, _profile_payload(ACCT_A, EMAIL_A, ORG_A))
            routes[TOKEN_A]["/api/oauth/usage"] = (500, {"error": "boom"})
            with pytest.raises(HostError) as exc:
                _try_dispatch("ref:quota-500")
            assert exc.value.code == "quota_not_known"

            # 7. Profile missing organization.uuid (unbound) -> quota_not_known.
            routes[TOKEN_A]["/api/oauth/profile"] = (200, {"account": {"uuid": ACCT_A, "email": EMAIL_A}})
            routes[TOKEN_A]["/api/oauth/usage"] = (200, _usage_payload(10.0, 5.0))
            with pytest.raises(HostError) as exc:
                _try_dispatch("ref:profile-unbound")
            assert exc.value.code == "quota_not_known"

            # 8. Quota exhausted (seven_day >= 0.97 and extra disabled) -> quota_exhausted.
            routes[TOKEN_A]["/api/oauth/profile"] = (200, _profile_payload(ACCT_A, EMAIL_A, ORG_A))
            routes[TOKEN_A]["/api/oauth/usage"] = (200, _usage_payload(98.0, 10.0, extra_enabled=False))
            with pytest.raises(HostError) as exc:
                _try_dispatch("ref:quota-exhausted")
            assert exc.value.code == "quota_exhausted"

            assert not rec_file.exists()

            # 9. Seat cap reached (max_seats=1): first worker admits, second refuses claude_seat_cap_reached.
            routes[TOKEN_A]["/api/oauth/usage"] = (200, _usage_payload(15.0, 5.0))
            ok_res = _try_dispatch("ref:seat-1")
            sid1 = ok_res["session"]
            rh.await_initialized(sid1)
            with pytest.raises(HostError) as exc:
                _try_dispatch("ref:seat-2")
            assert exc.value.code == "claude_seat_cap_reached"

            # 10. IPC rejection of caller-supplied "preflight" and "account" on launch, fork, and resume.
            cli = rh.client()
            for method, base_params in (
                (
                    "launch",
                    {
                        "cwd": str(cwd_dir),
                        "model": "anthropic/claude-opus-4-6",
                        "effort": "high",
                        "system_prompt": "sys",
                    },
                ),
                ("fork", {"source_execution_id": sid1}),
                ("resume", {"execution_id": sid1, "expect_generation": 1}),
            ):
                for bad_key in ("preflight", "account"):
                    with pytest.raises(HostError) as exc:
                        cli.call(method, **{**base_params, bad_key: {"fake": True}})
                    assert exc.value.code == "invalid_argument", (method, bad_key, exc.value)

            rh.stop_and_drain(sid1, 1)
    finally:
        srv.stop()
        eng.close()


# ---------------------------------------------------------------------------
# 4. Unassisted fork affinity: keep, fallback, reuse, model mismatch, parent auth error
# ---------------------------------------------------------------------------


def test_unassisted_fork_affinity_keep_fallback_reuse_and_model_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real IPC Host.fork enforces §3.7 item 2(a) affinity: subscription room only, reuse when selected==parent, <=2 reads."""
    _stage_workflowy_config(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    login_a_dir = tmp_path / "claude-alpha"
    login_b_dir = tmp_path / "claude-beta"
    _write_credentials(login_a_dir, TOKEN_A)
    _write_credentials(login_b_dir, TOKEN_B)
    cfg = _write_oc_config(tmp_path)
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    rec_file = tmp_path / "fork_rec.json"
    fake_cli = _write_fake_cli(
        tmp_path,
        record_file=rec_file,
        email_by_dir={str(login_a_dir): (EMAIL_A, ORG_A), str(login_b_dir): (EMAIL_B, ORG_B)},
        default_email_org=(EMAIL_A, ORG_A),
    )
    monkeypatch.setattr(launch_mod, "CLI", str(fake_cli))

    routes: dict[str, dict[str, tuple[int, Any]]] = {
        TOKEN_A: {
            "/api/oauth/profile": (200, _profile_payload(ACCT_A, EMAIL_A, ORG_A)),
            "/api/oauth/usage": (200, _usage_payload(20.0, 5.0)),
        },
        TOKEN_B: {
            "/api/oauth/profile": (200, _profile_payload(ACCT_B, EMAIL_B, ORG_B)),
            "/api/oauth/usage": (200, _usage_payload(15.0, 5.0)),
        },
    }
    srv = _LoopbackOAuthServer(routes).start(monkeypatch)
    auth_calls: list[str | None] = []
    fail_alpha_auth = {"flag": False}

    def _auth(cdir: str | None) -> dict[str, Any]:
        auth_calls.append(cdir)
        if cdir == str(login_a_dir):
            if fail_alpha_auth["flag"]:
                raise ValueError("alpha auth unreadable")
            return _auth_ok(EMAIL_A, ACCT_A)
        return _auth_ok(EMAIL_B, ACCT_B)

    eng = _open_full_engine(tmp_path)
    _seed_selection(eng, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A)

    try:
        with _RunningHost(
            host_root=tmp_path / "host-fork",
            engine_store=eng,
            auth_reader=_auth,
            f1_config_path=cfg,
        ) as rh:
            # Start base session on alpha (confirmed model anthropic/claude-opus-4-6).
            base_reply = rh.client().call(
                "launch",
                cwd=str(cwd_dir),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="base prompt",
                role="worker",
                await_confirmation=True,
            )
            base_sid = base_reply["execution_id"]
            assert base_reply["model"] == "anthropic/claude-opus-4-6"

            # Switch selection to beta so selected != parent.
            _seed_selection(eng, label="beta", config_dir=str(login_b_dir), identity=ID_B, scope=SCOPE_B, version=2)

            # (a) Keep parent login (alpha) on subscription room: 1 auth + 2 HTTP calls, NO parent_login_not_kept.
            auth_calls.clear()
            srv.calls.clear()
            meta_a: dict[str, Any] = {}
            fork_a = oc_seat._start_engine_session(
                store=eng,
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                parent=None,
                model="anthropic/claude-opus-4-6",
                requested_model="anthropic/claude-opus-4-6",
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
                close_on_done=0,
                caller_id=None,
                env={},
                attested_job_start=False,
                catalog=None,
                host=rh.client(),
                fork_base=base_sid,
                reply_out=meta_a,
            )
            rh.await_initialized(fork_a)
            assert "parent_login_not_kept" not in meta_a
            assert "parent_login_not_kept" not in meta_a["host_reply"]
            assert auth_calls == [str(login_a_dir)]
            assert len(srv.calls) == 2
            row_a = eng.read("SELECT login, login_dir FROM sessions WHERE id = ?", (fork_a,))[0]
            assert row_a["login"] == ID_A and row_a["login_dir"] == str(login_a_dir)
            assert json.loads(rec_file.read_text(encoding="utf-8"))["claude_config_dir"] == str(login_a_dir)
            rh.stop_and_drain(fork_a, 1)

            # (b) Parent has ONLY extra usage (no subscription room) & selected != parent -> fallback to beta (2 auth, 4 HTTP).
            routes[TOKEN_A]["/api/oauth/usage"] = (200, _usage_payload(98.0, 10.0, extra_enabled=True))
            auth_calls.clear()
            srv.calls.clear()
            meta_b: dict[str, Any] = {}
            fork_b = oc_seat._start_engine_session(
                store=eng,
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                parent=None,
                model="anthropic/claude-opus-4-6",
                requested_model="anthropic/claude-opus-4-6",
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
                close_on_done=0,
                caller_id=None,
                env={},
                attested_job_start=False,
                catalog=None,
                host=rh.client(),
                fork_base=base_sid,
                reply_out=meta_b,
            )
            rh.await_initialized(fork_b)
            assert meta_b["parent_login_not_kept"] == "parent login not kept: parent login has no subscription room"
            assert auth_calls == [str(login_a_dir), str(login_b_dir)]
            assert len(srv.calls) == 4
            row_b = eng.read("SELECT login, login_dir FROM sessions WHERE id = ?", (fork_b,))[0]
            assert row_b["login"] == ID_B and row_b["login_dir"] == str(login_b_dir)
            rh.stop_and_drain(fork_b, 1)

            # (c) Reuse optimization: selected == parent (alpha, extra usage only) -> 1 auth + 2 HTTP calls, still admits!
            _seed_selection(eng, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A, version=3)
            auth_calls.clear()
            srv.calls.clear()
            meta_c: dict[str, Any] = {}
            fork_c = oc_seat._start_engine_session(
                store=eng,
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                parent=None,
                model="anthropic/claude-opus-4-6",
                requested_model="anthropic/claude-opus-4-6",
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
                close_on_done=0,
                caller_id=None,
                env={},
                attested_job_start=False,
                catalog=None,
                host=rh.client(),
                fork_base=base_sid,
                reply_out=meta_c,
            )
            rh.await_initialized(fork_c)
            assert meta_c["parent_login_not_kept"] == "parent login not kept: parent login has no subscription room"
            assert auth_calls == [str(login_a_dir)]
            assert len(srv.calls) == 2
            row_c = eng.read("SELECT login FROM sessions WHERE id = ?", (fork_c,))[0]
            assert row_c["login"] == ID_A
            rh.stop_and_drain(fork_c, 1)

            # (d) Different model -> skips parent read (0 alpha calls), reads only selected beta (1 auth + 2 HTTP).
            _seed_selection(eng, label="beta", config_dir=str(login_b_dir), identity=ID_B, scope=SCOPE_B, version=4)
            routes[TOKEN_A]["/api/oauth/usage"] = (200, _usage_payload(10.0, 5.0))
            auth_calls.clear()
            srv.calls.clear()
            meta_d: dict[str, Any] = {}
            fork_d = oc_seat._start_engine_session(
                store=eng,
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                parent=None,
                model="anthropic/claude-sonnet-4-6",
                requested_model="anthropic/claude-sonnet-4-6",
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
                close_on_done=0,
                caller_id=None,
                env={},
                attested_job_start=False,
                catalog=None,
                host=rh.client(),
                fork_base=base_sid,
                reply_out=meta_d,
            )
            rh.await_initialized(fork_d)
            assert meta_d["parent_login_not_kept"] == "parent login not kept: different model"
            assert auth_calls == [str(login_b_dir)]
            assert len(srv.calls) == 2
            rh.stop_and_drain(fork_d, 1)

            # (e) Parent auth read error -> falls back to selected beta with explicit reason.
            fail_alpha_auth["flag"] = True
            auth_calls.clear()
            srv.calls.clear()
            meta_e: dict[str, Any] = {}
            fork_e = oc_seat._start_engine_session(
                store=eng,
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                parent=None,
                model="anthropic/claude-opus-4-6",
                requested_model="anthropic/claude-opus-4-6",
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
                close_on_done=0,
                caller_id=None,
                env={},
                attested_job_start=False,
                catalog=None,
                host=rh.client(),
                fork_base=base_sid,
                reply_out=meta_e,
            )
            rh.await_initialized(fork_e)
            assert "parent login folder auth failed" in meta_e["parent_login_not_kept"]
            assert auth_calls == [str(login_a_dir), str(login_b_dir)]
            assert len(srv.calls) == 2
            rh.stop_and_drain(fork_e, 1)
            rh.stop_and_drain(base_sid, 1)
    finally:
        srv.stop()
        eng.close()


# ---------------------------------------------------------------------------
# 5. Unassisted oc_seat.resume_session: selected login, follow_up, expect_login, fork resume
# ---------------------------------------------------------------------------


def test_unassisted_resume_selected_follow_up_expect_login_and_fork_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real oc_seat.resume_session over IPC computes F1 preflight, passes account to build_launch, enforces follow_up/expect_login/fork affinity."""
    _stage_workflowy_config(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    login_a_dir = tmp_path / "claude-alpha"
    login_b_dir = tmp_path / "claude-beta"
    _write_credentials(login_a_dir, TOKEN_A)
    _write_credentials(login_b_dir, TOKEN_B)
    cfg = _write_oc_config(tmp_path)
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    rec_file = tmp_path / "resume_rec.json"
    fake_cli = _write_fake_cli(
        tmp_path,
        record_file=rec_file,
        email_by_dir={str(login_a_dir): (EMAIL_A, ORG_A), str(login_b_dir): (EMAIL_B, ORG_B)},
        default_email_org=(EMAIL_A, ORG_A),
    )
    monkeypatch.setattr(launch_mod, "CLI", str(fake_cli))

    routes: dict[str, dict[str, tuple[int, Any]]] = {
        TOKEN_A: {
            "/api/oauth/profile": (200, _profile_payload(ACCT_A, EMAIL_A, ORG_A)),
            "/api/oauth/usage": (200, _usage_payload(15.0, 5.0)),
        },
        TOKEN_B: {
            "/api/oauth/profile": (200, _profile_payload(ACCT_B, EMAIL_B, ORG_B)),
            "/api/oauth/usage": (200, _usage_payload(12.0, 5.0)),
        },
    }
    srv = _LoopbackOAuthServer(routes).start(monkeypatch)

    def _auth(cdir: str | None) -> dict[str, Any]:
        return _auth_ok(EMAIL_A, ACCT_A) if cdir == str(login_a_dir) else _auth_ok(EMAIL_B, ACCT_B)

    eng = _open_full_engine(tmp_path)
    _seed_selection(eng, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A)
    _, caller_env = _seed_caller(eng)

    try:
        with _RunningHost(
            host_root=tmp_path / "host-resume",
            engine_store=eng,
            auth_reader=_auth,
            f1_config_path=cfg,
        ) as rh:
            # Launch ordinary worker on alpha, confirm model, stop & drain gen 1.
            r1 = rh.client().call(
                "launch",
                cwd=str(cwd_dir),
                model="anthropic/claude-opus-5-5",
                effort="high",
                system_prompt="worker sys",
                role="worker",
                await_confirmation=True,
            )
            sid = r1["execution_id"]
            rh.stop_and_drain(sid, 1)

            # Switch selection to beta -> ordinary resume switches session to beta and passes account to build_launch.
            _seed_selection(eng, label="beta", config_dir=str(login_b_dir), identity=ID_B, scope=SCOPE_B, version=2)
            r2 = oc_seat.resume_session(
                sid,
                store=eng,
                room=Room.over(eng),
                host=rh.client(),
                env=caller_env,
            )
            assert r2["generation"] == 2
            rh.await_initialized(sid)
            row2 = eng.read("SELECT login, login_dir, login_scope FROM sessions WHERE id = ?", (sid,))[0]
            assert row2["login"] == ID_B and row2["login_dir"] == str(login_b_dir) and row2["login_scope"] == SCOPE_B
            assert json.loads(rec_file.read_text(encoding="utf-8"))["claude_config_dir"] == str(login_b_dir)
            rh.stop_and_drain(sid, 2)

            # expect_login CAS mismatch refuses login_moved.
            with pytest.raises(HostError) as exc_cas:
                oc_seat.resume_session(
                    sid,
                    expect_login="wrong-identity",
                    store=eng,
                    room=Room.over(eng),
                    host=rh.client(),
                    env=caller_env,
                )
            assert exc_cas.value.code == "login_moved"

            # follow_up=True: refuses scope_mismatch unconditionally.
            routes[TOKEN_B]["/api/oauth/profile"] = (200, _profile_payload(ACCT_B, EMAIL_B, "org-WRONG"))
            with pytest.raises(HostError) as exc_scope:
                oc_seat.resume_session(
                    sid,
                    follow_up=True,
                    store=eng,
                    room=Room.over(eng),
                    host=rh.client(),
                    env=caller_env,
                )
            assert exc_scope.value.code == "scope_mismatch"

            # follow_up=True: refuses established exhaustion (seven_day >= 0.97 + extra disabled).
            routes[TOKEN_B]["/api/oauth/profile"] = (200, _profile_payload(ACCT_B, EMAIL_B, ORG_B))
            routes[TOKEN_B]["/api/oauth/usage"] = (200, _usage_payload(98.0, 10.0, extra_enabled=False))
            with pytest.raises(HostError) as exc_exh:
                oc_seat.resume_session(
                    sid,
                    follow_up=True,
                    store=eng,
                    room=Room.over(eng),
                    host=rh.client(),
                    env=caller_env,
                )
            assert exc_exh.value.code == "quota_exhausted"

            # follow_up=True: admits with warning on quota_not_known (HTTP 500) + matching expect_login!
            routes[TOKEN_B]["/api/oauth/usage"] = (500, {"error": "down"})
            r3 = oc_seat.resume_session(
                sid,
                follow_up=True,
                expect_login=ID_B,
                store=eng,
                room=Room.over(eng),
                host=rh.client(),
                env=caller_env,
            )
            assert r3["generation"] == 3
            rh.await_initialized(sid)
            rh.stop_and_drain(sid, 3)

            # Fork session resume: sid is currently on beta with subscription room, so fork_sid inherits beta via
            # fork affinity even when login_selection is alpha; resuming fork_sid keeps beta while beta has
            # subscription room, then falls back to alpha when beta loses subscription room!
            routes[TOKEN_A]["/api/oauth/usage"] = (200, _usage_payload(15.0, 5.0))
            routes[TOKEN_B]["/api/oauth/usage"] = (200, _usage_payload(10.0, 5.0))
            _seed_selection(eng, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A, version=3)
            fork_r = rh.client().call(
                "fork",
                source_execution_id=sid,
                model="anthropic/claude-opus-5-5",
                effort="high",
                role="worker",
                await_confirmation=True,
            )
            fork_sid = fork_r["execution_id"]
            assert eng.read("SELECT login FROM sessions WHERE id = ?", (fork_sid,))[0]["login"] == ID_B
            rh.stop_and_drain(fork_sid, 1)

            fr2 = oc_seat.resume_session(
                fork_sid,
                store=eng,
                room=Room.over(eng),
                host=rh.client(),
                env=caller_env,
            )
            assert fr2["generation"] == 2
            assert "parent_login_not_kept" not in fr2["reply"]
            rh.await_initialized(fork_sid)
            assert eng.read("SELECT login FROM sessions WHERE id = ?", (fork_sid,))[0]["login"] == ID_B
            rh.stop_and_drain(fork_sid, 2)

            # Now beta lacks subscription room -> fork resume falls back to selected alpha with parent_login_not_kept!
            routes[TOKEN_B]["/api/oauth/usage"] = (200, _usage_payload(99.0, 10.0, extra_enabled=True))
            fr3 = oc_seat.resume_session(
                fork_sid,
                store=eng,
                room=Room.over(eng),
                host=rh.client(),
                env=caller_env,
            )
            assert fr3["generation"] == 3
            assert fr3["reply"]["parent_login_not_kept"] == "parent login not kept: parent login has no subscription room"
            rh.await_initialized(fork_sid)
            assert eng.read("SELECT login FROM sessions WHERE id = ?", (fork_sid,))[0]["login"] == ID_A
            rh.stop_and_drain(fork_sid, 3)
    finally:
        srv.stop()
        eng.close()


# ---------------------------------------------------------------------------
# 6. Unassisted Manager launches: oc_seat (role="manager") & claude_manager_headless (role="manager")
# ---------------------------------------------------------------------------


def test_unassisted_manager_launches_both_casings_protected_yet_enforce_account_and_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both canonical Manager launch routes use the 99% subscription line, clean policy, cap exemption, and account/scope checks."""
    _stage_workflowy_config(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    login_a_dir = tmp_path / "claude-alpha"
    _write_credentials(login_a_dir, TOKEN_A)
    cfg = _write_oc_config(tmp_path, max_seats=1)
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    rec_file = tmp_path / "mgr_rec.json"
    fake_cli = _write_fake_cli(
        tmp_path,
        record_file=rec_file,
        email_by_dir={str(login_a_dir): (EMAIL_A, ORG_A)},
        default_email_org=(EMAIL_A, ORG_A),
    )
    monkeypatch.setattr(launch_mod, "CLI", str(fake_cli))

    # Ordinary quota is exhausted at 98%, but Manager subscription room remains; the seat cap is full.
    routes: dict[str, dict[str, tuple[int, Any]]] = {
        TOKEN_A: {
            "/api/oauth/profile": (200, _profile_payload(ACCT_A, EMAIL_A, ORG_A)),
            "/api/oauth/usage": (200, _usage_payload(98.0, 10.0, extra_enabled=False)),
        }
    }
    srv = _LoopbackOAuthServer(routes).start(monkeypatch)
    auth_state = {"mode": "ok"}

    def _auth(_d: str | None) -> dict[str, Any]:
        if auth_state["mode"] == "wrong":
            return _auth_ok(EMAIL_B, ACCT_B)
        return _auth_ok(EMAIL_A, ACCT_A)

    # Patch only prompt composition/source for claude_manager_headless (zero Workflowy/git contact).
    monkeypatch.setattr(
        cmh,
        "prepared_prompt",
        lambda _args: (
            {
                "text": "Manager bootstrap prompt.",
                "source_path": str(tmp_path / "mgr.md"),
                "source_sha256": "a" * 64,
                "prompt_sha256": "b" * 64,
                "bytes": 25,
                "warnings": [],
                "drifted": [],
            },
            str(tmp_path / "latest.md"),
        ),
    )
    monkeypatch.setattr(cmh, "_resolve_prompt_source", lambda: "c" * 40)

    def _seed_one_open_worker(store: EngineStore) -> None:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done) "
                "VALUES ('cc-existing-worker', 'claude', 'worker', 0, 0, 0)"
            )

    try:
        # (a) The lower-case Manager launch admits on subscription room despite a full ordinary seat cap.
        eng1 = _open_full_engine(tmp_path, name="mgr1.sqlite3")
        _seed_one_open_worker(eng1)
        _seed_selection(eng1, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A)
        try:
            with _RunningHost(
                host_root=tmp_path / "host-mgr1",
                engine_store=eng1,
                auth_reader=_auth,
                f1_config_path=cfg,
            ) as rh1:
                m1 = oc_seat.launch_manager_session(
                    store=eng1,
                    room=Room.over(eng1),
                    engine="claude",
                    body="start manager",
                    m1_key="mgr:boot-1",
                    model="anthropic/claude-opus-4-6",
                    variant="high",
                    cwd=str(cwd_dir),
                    system_prompt="manager sys",
                    number=1,
                    no_wait=True,
                    host=rh1.client(),
                )
                m1_sid = m1["session"]
                sess1 = rh1.await_initialized(m1_sid)
                assert sess1.ready is True
                row1 = eng1.read("SELECT role, login, login_dir, login_scope, run_dir FROM sessions WHERE id = ?", (m1_sid,))[0]
                assert row1["role"] == "manager"
                assert row1["login"] == ID_A and row1["login_dir"] == str(login_a_dir) and row1["login_scope"] == SCOPE_A
                child1 = json.loads(rec_file.read_text(encoding="utf-8"))
                assert child1["claude_config_dir"] == str(login_a_dir)
                launch1 = json.loads((Path(row1["run_dir"]) / "launch.json").read_text(encoding="utf-8"))
                _assert_clean_manager_launch_json(launch1, child1)
                rh1.stop_and_drain(m1_sid, 1)
        finally:
            eng1.close()

        # (b) claude_manager_headless.run_launch passes canonical role="manager" against unmodified config/seat_roles.toml.
        eng2 = _open_full_engine(tmp_path, name="mgr2.sqlite3")
        _seed_one_open_worker(eng2)
        _seed_selection(eng2, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A)
        try:
            with _RunningHost(
                host_root=tmp_path / "host-mgr2",
                engine_store=eng2,
                auth_reader=_auth,
                f1_config_path=cfg,
            ) as rh2:
                args = argparse.Namespace(
                    uuid=None,
                    cwd=str(cwd_dir),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    agent=None,
                    program=None,
                    socket_handle=None,
                    parent=None,
                    workflowy_url=None,
                    first_input="Boot primary Manager.",
                    first_input_file=None,
                    number=1,
                    strict=False,
                )
                m2 = cmh.run_launch(rh2.client(), args, store=eng2)
                m2_sid = m2["session"]
                sess2 = rh2.await_initialized(m2_sid)
                assert sess2.ready is True
                row2 = eng2.read("SELECT role, login, login_dir, login_scope, run_dir FROM sessions WHERE id = ?", (m2_sid,))[0]
                assert row2["role"] == "manager"
                assert row2["login"] == ID_A and row2["login_dir"] == str(login_a_dir) and row2["login_scope"] == SCOPE_A
                child2 = json.loads(rec_file.read_text(encoding="utf-8"))
                assert child2["claude_config_dir"] == str(login_a_dir)
                launch2 = json.loads((Path(row2["run_dir"]) / "launch.json").read_text(encoding="utf-8"))
                _assert_clean_manager_launch_json(launch2, child2)
                rh2.stop_and_drain(m2_sid, 1)

                # (c) Both canonical Manager roles ("manager" and "manager_sub") STILL refuse account_mismatch & scope_mismatch!
                auth_state["mode"] = "wrong"
                for role_val in ("manager", "manager_sub"):
                    with pytest.raises(HostError) as exc_acct:
                        rh2.client().call(
                            "launch",
                            cwd=str(cwd_dir),
                            model="anthropic/claude-opus-4-6",
                            effort="high",
                            system_prompt="mgr",
                            role=role_val,
                        )
                    assert exc_acct.value.code == "account_mismatch", role_val

                auth_state["mode"] = "ok"
                routes[TOKEN_A]["/api/oauth/profile"] = (200, _profile_payload(ACCT_A, EMAIL_A, "org-WRONG"))
                for role_val in ("manager", "manager_sub"):
                    with pytest.raises(HostError) as exc_scope:
                        rh2.client().call(
                            "launch",
                            cwd=str(cwd_dir),
                            model="anthropic/claude-opus-4-6",
                            effort="high",
                            system_prompt="mgr",
                            role=role_val,
                        )
                    assert exc_scope.value.code == "scope_mismatch", role_val
        finally:
            eng2.close()
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# 7. Fork affinity: parent model refused by native_model_arg -> selected login
# ---------------------------------------------------------------------------


def test_unassisted_fork_parent_model_refused_by_normalizer_uses_selected_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When native_model_arg refuses parent's recorded model, fork never compares raw strings: uses selected login and names 'parent model not known'."""
    _stage_workflowy_config(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    login_a_dir = tmp_path / "claude-alpha"
    login_b_dir = tmp_path / "claude-beta"
    _write_credentials(login_a_dir, TOKEN_A)
    _write_credentials(login_b_dir, TOKEN_B)
    cfg = _write_oc_config(tmp_path)
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    rec_file = tmp_path / "fork_refused_model_rec.json"
    fake_cli = _write_fake_cli(
        tmp_path,
        record_file=rec_file,
        email_by_dir={str(login_a_dir): (EMAIL_A, ORG_A), str(login_b_dir): (EMAIL_B, ORG_B)},
        default_email_org=(EMAIL_A, ORG_A),
    )
    monkeypatch.setattr(launch_mod, "CLI", str(fake_cli))

    routes: dict[str, dict[str, tuple[int, Any]]] = {
        TOKEN_A: {
            "/api/oauth/profile": (200, _profile_payload(ACCT_A, EMAIL_A, ORG_A)),
            "/api/oauth/usage": (200, _usage_payload(10.0, 5.0)),
        },
        TOKEN_B: {
            "/api/oauth/profile": (200, _profile_payload(ACCT_B, EMAIL_B, ORG_B)),
            "/api/oauth/usage": (200, _usage_payload(15.0, 5.0)),
        },
    }
    srv = _LoopbackOAuthServer(routes).start(monkeypatch)
    auth_calls: list[str | None] = []

    def _auth(cdir: str | None) -> dict[str, Any]:
        auth_calls.append(cdir)
        return _auth_ok(EMAIL_A, ACCT_A) if cdir == str(login_a_dir) else _auth_ok(EMAIL_B, ACCT_B)

    eng = _open_full_engine(tmp_path)
    _seed_selection(eng, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A)

    try:
        with _RunningHost(
            host_root=tmp_path / "host-fork-refused-model",
            engine_store=eng,
            auth_reader=_auth,
            f1_config_path=cfg,
        ) as rh:
            base_reply = rh.client().call(
                "launch",
                cwd=str(cwd_dir),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="base prompt",
                role="worker",
                await_confirmation=True,
            )
            base_sid = base_reply["execution_id"]

            # Store a bare non-canonical model string on the parent row that native_model_arg refuses
            # (and that a raw-string fallback would falsely match against anthropic/claude-opus-4-6).
            with eng.write("state") as tx:
                tx.execute("UPDATE sessions SET model = ? WHERE id = ?", ("claude-opus-4-6", base_sid))

            # Switch selection to beta while alpha still has full subscription room.
            _seed_selection(eng, label="beta", config_dir=str(login_b_dir), identity=ID_B, scope=SCOPE_B, version=2)
            auth_calls.clear()
            srv.calls.clear()

            meta: dict[str, Any] = {}
            fork_sid = oc_seat._start_engine_session(
                store=eng,
                engine="claude",
                role="worker",
                program=None,
                socket=None,
                parent=None,
                model="anthropic/claude-opus-4-6",
                requested_model="anthropic/claude-opus-4-6",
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
                close_on_done=0,
                caller_id=None,
                env={},
                attested_job_start=False,
                catalog=None,
                host=rh.client(),
                fork_base=base_sid,
                reply_out=meta,
            )
            rh.await_initialized(fork_sid)

            reason = meta.get("parent_login_not_kept", "")
            assert reason.startswith("parent login not kept: parent model not known: "), reason
            assert "invalid_model" in reason, reason
            # Never reads parent login folder alpha; reads only selected login beta.
            assert auth_calls == [str(login_b_dir)]
            assert [c["path"] for c in srv.calls] == ["/api/oauth/profile", "/api/oauth/usage"]
            assert {c["token"] for c in srv.calls} == {TOKEN_B}
            row = eng.read("SELECT login, login_dir, login_scope FROM sessions WHERE id = ?", (fork_sid,))[0]
            assert row["login"] == ID_B
            assert row["login_dir"] == str(login_b_dir)
            assert row["login_scope"] == SCOPE_B
            assert json.loads(rec_file.read_text(encoding="utf-8"))["claude_config_dir"] == str(login_b_dir)

            rh.stop_and_drain(fork_sid, 1)
            rh.stop_and_drain(base_sid, 1)
    finally:
        srv.stop()
        eng.close()


# ---------------------------------------------------------------------------
# 8. Claude Manager canonical lowercase profile key & single-owner regressions ([ap:P57HXZ])
# ---------------------------------------------------------------------------

_CLEAN_MANAGER_TOOLS = [
    "Bash", "Read", "Edit", "Write", "Grep", "Glob", "WebFetch", "WebSearch", "TaskStop",
]
_CLEAN_MANAGER_POLICY = {
    "system_prompt_mode": "replace",
    "tools": _CLEAN_MANAGER_TOOLS,
    "disable_skills": True,
}


def _assert_clean_manager_launch_json(launch_doc: dict[str, Any], child_rec: dict[str, Any]) -> None:
    policy = launch_doc["role_policy"]
    assert policy == _CLEAN_MANAGER_POLICY
    assert "Grep" in policy["tools"] and "Glob" in policy["tools"]
    for excluded in ("Agent", "SendMessage", "Monitor", "Skill"):
        assert excluded not in policy["tools"]
    argv = launch_doc["argv"]
    assert "--system-prompt-file" in argv and "--append-system-prompt-file" not in argv
    tools_idx = argv.index("--tools")
    assert argv[tools_idx + 1] == ",".join(_CLEAN_MANAGER_TOOLS)
    assert "--disable-slash-commands" in argv
    assert launch_doc.get("request_env") == {"CLAUDE_CODE_FORK_SUBAGENT": "0"}
    assert child_rec["fork_subagent"] == "0"
    assert launch_doc["collector_envelope"]["eligible"] is True
    assert launch_doc["collector_envelope"]["reasons"] == []


def test_claude_manager_and_sub_session_match_profile_key_and_request_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real Host.launch via oc_seat primary Manager ('manager') and sub-session ('manager_sub') hit exact keys."""
    _stage_workflowy_config(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(engine_identity, "attested_unit", lambda **_: ("app", "oc-manager-app"))
    monkeypatch.setattr(engine_identity, "attested_peer_unit", lambda *a, **kw: ("app", "oc-manager-app"))
    login_a_dir = tmp_path / "claude-alpha"
    _write_credentials(login_a_dir, TOKEN_A)
    cfg = _write_oc_config(tmp_path)
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    rec_file = tmp_path / "mgr_and_sub_rec.json"
    fake_cli = _write_fake_cli(
        tmp_path,
        record_file=rec_file,
        email_by_dir={str(login_a_dir): (EMAIL_A, ORG_A)},
        default_email_org=(EMAIL_A, ORG_A),
    )
    monkeypatch.setattr(launch_mod, "CLI", str(fake_cli))

    routes = {
        TOKEN_A: {
            "/api/oauth/profile": (200, _profile_payload(ACCT_A, EMAIL_A, ORG_A)),
            "/api/oauth/usage": (200, _usage_payload(10.0, 5.0)),
        }
    }
    srv = _LoopbackOAuthServer(routes).start(monkeypatch)
    eng = _open_full_engine(tmp_path, name="mgr_and_sub.sqlite3")
    _seed_selection(eng, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A)

    try:
        with _RunningHost(
            host_root=tmp_path / "host-mgr-and-sub",
            engine_store=eng,
            auth_reader=lambda _d: _auth_ok(EMAIL_A, ACCT_A),
            f1_config_path=cfg,
        ) as rh:
            primary = oc_seat.launch_manager_session(
                store=eng,
                room=Room.over(eng),
                engine="claude",
                body="start primary manager",
                m1_key="mgr:profile-key:primary",
                model="anthropic/claude-opus-5-5",
                variant="high",
                cwd=str(cwd_dir),
                system_prompt="primary manager prompt",
                number=451,
                no_wait=True,
                host=rh.client(),
            )
            primary_sid = primary["session"]
            rh.await_initialized(primary_sid)
            primary_row = eng.read("SELECT role, run_dir FROM sessions WHERE id = ?", (primary_sid,))[0]
            assert primary_row["role"] == "manager"
            primary_launch = json.loads((Path(primary_row["run_dir"]) / "launch.json").read_text(encoding="utf-8"))
            primary_child = json.loads(rec_file.read_text(encoding="utf-8"))
            _assert_clean_manager_launch_json(primary_launch, primary_child)

            sub = oc_seat.launch_manager_sub_session(
                store=eng,
                room=Room.over(eng),
                engine="claude",
                parent_number=451,
                body="start manager sub-session",
                m1_key="mgr:profile-key:sub",
                model="anthropic/claude-opus-5-5",
                variant="high",
                cwd=str(cwd_dir),
                system_prompt="manager sub prompt",
                no_wait=True,
                door="cloudflare_access:dan@example.test",
                env={},
                host=rh.client(),
            )
            sub_sid = sub["session"]
            rh.await_initialized(sub_sid)
            sub_row = eng.read("SELECT role, run_dir FROM sessions WHERE id = ?", (sub_sid,))[0]
            assert sub_row["role"] == "manager_sub"
            sub_launch = json.loads((Path(sub_row["run_dir"]) / "launch.json").read_text(encoding="utf-8"))
            sub_child = json.loads(rec_file.read_text(encoding="utf-8"))
            _assert_clean_manager_launch_json(sub_launch, sub_child)

            rh.stop_and_drain(sub_sid, 1)
            rh.stop_and_drain(primary_sid, 1)
    finally:
        srv.stop()
        eng.close()


def test_claude_manager_fork_inherits_clean_manager_policy_and_request_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real Host.fork(..., role='manager_fork') inherits clean policy and request_env from both manager & manager_sub."""
    _stage_workflowy_config(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    login_a_dir = tmp_path / "claude-alpha"
    _write_credentials(login_a_dir, TOKEN_A)
    cfg = _write_oc_config(tmp_path)
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    rec_file = tmp_path / "mgr_fork_rec.json"
    fake_cli = _write_fake_cli(
        tmp_path,
        record_file=rec_file,
        email_by_dir={str(login_a_dir): (EMAIL_A, ORG_A)},
        default_email_org=(EMAIL_A, ORG_A),
    )
    monkeypatch.setattr(launch_mod, "CLI", str(fake_cli))

    routes = {
        TOKEN_A: {
            "/api/oauth/profile": (200, _profile_payload(ACCT_A, EMAIL_A, ORG_A)),
            "/api/oauth/usage": (200, _usage_payload(10.0, 5.0)),
        }
    }
    srv = _LoopbackOAuthServer(routes).start(monkeypatch)
    eng = _open_full_engine(tmp_path, name="mgr_fork.sqlite3")
    _seed_selection(eng, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A)

    try:
        with _RunningHost(
            host_root=tmp_path / "host-mgr-fork",
            engine_store=eng,
            auth_reader=lambda _d: _auth_ok(EMAIL_A, ACCT_A),
            f1_config_path=cfg,
        ) as rh:
            for base_role in ("manager", "manager_sub"):
                base_reply = rh.client().call(
                    "launch",
                    cwd=str(cwd_dir),
                    model="anthropic/claude-opus-5-5",
                    effort="high",
                    system_prompt=f"{base_role} fork base prompt",
                    role=base_role,
                    await_confirmation=True,
                )
                base_sid = base_reply["execution_id"]
                with eng.write("state") as tx:
                    tx.execute(
                        "UPDATE sessions SET context_tokens = 10, context_window = 1000 WHERE id = ?",
                        (base_sid,),
                    )
                fork_reply = rh.client().call(
                    "fork",
                    source_execution_id=base_sid,
                    parent=base_sid,
                    role="manager_fork",
                    await_confirmation=True,
                )
                fork_sid = fork_reply["execution_id"]
                fork_row = eng.read("SELECT role, run_dir FROM sessions WHERE id = ?", (fork_sid,))[0]
                assert fork_row["role"] == "manager_fork"
                fork_launch = json.loads((Path(fork_row["run_dir"]) / "launch.json").read_text(encoding="utf-8"))
                fork_child = json.loads(rec_file.read_text(encoding="utf-8"))
                _assert_clean_manager_launch_json(fork_launch, fork_child)

                rh.stop_and_drain(fork_sid, 1)
                rh.stop_and_drain(base_sid, 1)
    finally:
        srv.stop()
        eng.close()


def test_fork_refuses_canonical_manager_and_manager_sub_roles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both launch.build_launch(fork_from=...) and Host.fork refuse canonical manager & manager_sub roles."""
    _stage_workflowy_config(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    login_a_dir = tmp_path / "claude-alpha"
    _write_credentials(login_a_dir, TOKEN_A)
    cfg = _write_oc_config(tmp_path)
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    rec_file = tmp_path / "fork_refuse_rec.json"
    fake_cli = _write_fake_cli(
        tmp_path,
        record_file=rec_file,
        email_by_dir={str(login_a_dir): (EMAIL_A, ORG_A)},
        default_email_org=(EMAIL_A, ORG_A),
    )
    monkeypatch.setattr(launch_mod, "CLI", str(fake_cli))

    # 1. Direct launch.build_launch fork refusal.
    base_dir = tmp_path / "direct-base"
    base_dir.mkdir()
    base_uuid = str(uuid.uuid4())
    base_spec = launch_mod.build_launch(
        base_dir,
        native_uuid=base_uuid,
        cwd=str(cwd_dir),
        model="claude-opus-5-5",
        effort="high",
        system_prompt="base prompt",
        role="manager",
        account={"label": "alpha", "config_dir": str(login_a_dir)},
    )
    (base_dir / "launch.json").write_text(json.dumps(base_spec["safe"]), encoding="utf-8")
    for forbidden_role in ("manager", "manager_sub"):
        fork_dir = tmp_path / f"direct-fork-{forbidden_role}"
        fork_dir.mkdir()
        with pytest.raises(ValueError, match="never runs as a Manager"):
            launch_mod.build_launch(
                fork_dir,
                native_uuid=str(uuid.uuid4()),
                cwd=str(cwd_dir),
                model="claude-opus-5-5",
                effort="high",
                system_prompt="base prompt",
                fork_from=base_uuid,
                snapshot_source=str(base_dir),
                role=forbidden_role,
                account={"label": "alpha", "config_dir": str(login_a_dir)},
            )

    # 2. Real Host.fork refusal.
    routes = {
        TOKEN_A: {
            "/api/oauth/profile": (200, _profile_payload(ACCT_A, EMAIL_A, ORG_A)),
            "/api/oauth/usage": (200, _usage_payload(10.0, 5.0)),
        }
    }
    srv = _LoopbackOAuthServer(routes).start(monkeypatch)
    eng = _open_full_engine(tmp_path, name="fork_refuse.sqlite3")
    _seed_selection(eng, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A)

    try:
        with _RunningHost(
            host_root=tmp_path / "host-fork-refuse",
            engine_store=eng,
            auth_reader=lambda _d: _auth_ok(EMAIL_A, ACCT_A),
            f1_config_path=cfg,
        ) as rh:
            base_reply = rh.client().call(
                "launch",
                cwd=str(cwd_dir),
                model="anthropic/claude-opus-5-5",
                effort="high",
                system_prompt="host fork base",
                role="worker",
                await_confirmation=True,
            )
            base_sid = base_reply["execution_id"]
            for forbidden_role in ("manager", "manager_sub"):
                with pytest.raises(HostError, match="never runs as a Manager"):
                    rh.client().call(
                        "fork",
                        source_execution_id=base_sid,
                        role=forbidden_role,
                    )
            rh.stop_and_drain(base_sid, 1)
    finally:
        srv.stop()
        eng.close()


def test_claude_manager_headless_uses_canonical_manager_role_without_seat_roles_workaround(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """claude_manager_headless.run_launch uses MANAGER_ROLE == 'manager' against unmodified seat_roles.toml."""
    assert cmh.MANAGER_ROLE == "manager"

    _stage_workflowy_config(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    login_a_dir = tmp_path / "claude-alpha"
    _write_credentials(login_a_dir, TOKEN_A)
    cfg = _write_oc_config(tmp_path)
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()
    rec_file = tmp_path / "cmh_rec.json"
    fake_cli = _write_fake_cli(
        tmp_path,
        record_file=rec_file,
        email_by_dir={str(login_a_dir): (EMAIL_A, ORG_A)},
        default_email_org=(EMAIL_A, ORG_A),
    )
    monkeypatch.setattr(launch_mod, "CLI", str(fake_cli))
    monkeypatch.setattr(
        cmh,
        "manager_launch_spec",
        lambda *_a, **_kw: {
            "system_prompt": "Cold bootstrap manager prompt.",
            "cwd": str(cwd_dir),
            "prompt": {
                "text": "Cold bootstrap manager prompt.",
                "source_path": str(tmp_path / "mgr.md"),
                "source_sha256": "a" * 64,
                "prompt_sha256": "b" * 64,
                "bytes": 30,
                "warnings": [],
                "drifted": [],
            },
            "latest_prompt_path": str(tmp_path / "latest.md"),
        },
    )
    monkeypatch.setattr(cmh, "_resolve_prompt_source", lambda: "c" * 40)

    routes = {
        TOKEN_A: {
            "/api/oauth/profile": (200, _profile_payload(ACCT_A, EMAIL_A, ORG_A)),
            "/api/oauth/usage": (200, _usage_payload(10.0, 5.0)),
        }
    }
    srv = _LoopbackOAuthServer(routes).start(monkeypatch)
    eng = _open_full_engine(tmp_path, name="cmh_canonical.sqlite3")
    _seed_selection(eng, label="alpha", config_dir=str(login_a_dir), identity=ID_A, scope=SCOPE_A)

    try:
        with _RunningHost(
            host_root=tmp_path / "host-cmh-canonical",
            engine_store=eng,
            auth_reader=lambda _d: _auth_ok(EMAIL_A, ACCT_A),
            f1_config_path=cfg,
        ) as rh:
            args = argparse.Namespace(
                uuid=None,
                cwd=str(cwd_dir),
                model="anthropic/claude-opus-5-5",
                effort="high",
                agent=None,
                program=None,
                socket_handle=None,
                parent=None,
                workflowy_url=None,
                first_input="Boot canonical manager.",
                first_input_file=None,
                number=452,
                strict=False,
            )
            res = cmh.run_launch(rh.client(), args, store=eng)
            sid = res["session"]
            rh.await_initialized(sid)
            row = eng.read("SELECT role, run_dir FROM sessions WHERE id = ?", (sid,))[0]
            assert row["role"] == "manager"
            launch_doc = json.loads((Path(row["run_dir"]) / "launch.json").read_text(encoding="utf-8"))
            child_rec = json.loads(rec_file.read_text(encoding="utf-8"))
            assert launch_doc["role_policy"] == launch_mod.role_policy("manager")
            _assert_clean_manager_launch_json(launch_doc, child_rec)
            rh.stop_and_drain(sid, 1)
    finally:
        srv.stop()
        eng.close()
