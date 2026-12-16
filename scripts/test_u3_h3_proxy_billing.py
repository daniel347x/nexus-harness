"""Real-boundary tests for Unit 3 H3: F3 R11/H8 proxy_exchanges store, Room readers, proxy writer, and 9d seam."""
from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
import sys
import threading
import tomllib
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
PROXY_DIR = ROOT / "proxy"
for _p in (str(SCRIPTS), str(PROXY_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from engine import identity
from engine.proxy import (
    PROXY_RETENTION_KEY,
    PROXY_SCHEMA,
    SCHEMA_NAME,
    ProxyConfigError,
    ProxyStore,
    complete_exchange,
    ensure as ensure_proxy_schema,
    fail_exchange,
    prune_older_than,
    read_proxy_retention_days,
    record_forwarded,
    utc_now_iso,
)
from engine.room import Room
from engine.state import StateRefused, cutover, schema as state_schema
from engine.store import MODULES, SCHEMA_CODE_VERSIONS, Store, StoreError
import stream_observation as obs

_PROXY_SPEC = importlib.util.spec_from_file_location("oc_payload_proxy_u3h3", PROXY_DIR / "oc_payload_proxy.py")
proxy = importlib.util.module_from_spec(_PROXY_SPEC)
_PROXY_SPEC.loader.exec_module(proxy)


class _ScriptedUpstream:
    """Real loopback HTTP server with scripted per-attempt responses (status, headers, body chunks)."""

    def __init__(self, responses: list[dict[str, Any]]):
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                idx = len(outer.requests)
                outer.requests.append({
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": raw,
                })
                spec = outer.responses[min(idx, len(outer.responses) - 1)]
                code = int(spec.get("status", 200))
                hdrs = dict(spec.get("headers") or {})
                chunks = spec.get("chunks")
                body = spec.get("body", b"")
                self.send_response(code)
                for k, v in hdrs.items():
                    self.send_header(k, v)
                if chunks is not None:
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for part in chunks:
                        self.wfile.write(f"{len(part):X}\r\n".encode() + part + b"\r\n")
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                else:
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    if body:
                        self.wfile.write(body)
                        self.wfile.flush()

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.origin = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


def _patch_route(monkeypatch: pytest.MonkeyPatch, route_name: str, origin: str) -> None:
    real = proxy.route

    def patched(path: str):
        name, real_origin, upstream_path = real(path)
        return (name, origin, upstream_path) if name == route_name else (name, real_origin, upstream_path)

    monkeypatch.setattr(proxy, "route", patched)


def _start_proxy_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    store: Store | None,
    store_required: bool = True,
    retry_overrides: dict[str, Any] | None = None,
) -> tuple[str, Any, Any]:
    cfg = dict(proxy.FEATURES["retry"], initial_s=0.02, max_wait_s=0.05, max_retry_after_s=0.05)
    if retry_overrides:
        cfg.update(retry_overrides)
    monkeypatch.setitem(proxy.FEATURES, "retry", cfg)
    monkeypatch.setitem(proxy.FEATURES, "log_summary", False)
    observer = obs.ObservationStore(tmp_path / "obs").start()
    monkeypatch.setattr(proxy, "OBSERVATION", observer)
    srv = proxy.HandoffServer(("127.0.0.1", 0), proxy.Relay)
    srv.observation_store = observer
    srv.proxy_exchange_store = store
    srv.proxy_exchange_store_required = store_required
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}", srv, observer


def _post(url: str, body: bytes, headers: dict[str, str] | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


# ------------------------------------------------------------------------------------ C1 proofs


def test_c1_schema_checks_defaults_fks_triggers_and_module_isolation() -> None:
    """proxy_exchanges enforces exact 13 columns, all locked CHECKs, zero defaults/FKs/triggers, and single-module isolation."""
    assert SCHEMA_NAME == "proxy"
    assert "proxy" in MODULES
    assert SCHEMA_CODE_VERSIONS["proxy"] == (1, "kept")

    store = Store.memory()
    try:
        state_schema.ensure(store)
        assert ensure_proxy_schema(store) == 1

        cols = list(store.db.execute("PRAGMA table_info(proxy_exchanges)").fetchall())
        assert [c["name"] for c in cols] == [
            "exchange_id",
            "session_id",
            "route",
            "requested_model",
            "response_model",
            "wire_account_id",
            "wire_account_kind",
            "state",
            "http_status",
            "stream_outcome",
            "error_type",
            "forwarded_at",
            "ended_at",
        ]
        assert all(c["dflt_value"] is None for c in cols), "zero SQL defaults permitted"
        assert list(store.db.execute("PRAGMA foreign_key_list(proxy_exchanges)").fetchall()) == []
        triggers = [
            r["name"]
            for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='proxy_exchanges'")
        ]
        assert triggers == []
        indexes = {
            r["name"]
            for r in store.db.execute("PRAGMA index_list(proxy_exchanges)").fetchall()
            if not r["name"].startswith("sqlite_")
        }
        assert indexes == {
            "proxy_exchanges_session_idx",
            "proxy_exchanges_account_idx",
            "proxy_exchanges_retention_idx",
        }

        # Single-module write isolation both ways.
        with pytest.raises(StoreError):
            with store.write("state") as tx:
                tx.execute(
                    "INSERT INTO proxy_exchanges VALUES ('x',NULL,'openai',NULL,NULL,NULL,NULL,'forwarded',NULL,NULL,NULL,'2026-12-15T00:00:00.000000Z',NULL)"
                )
        with pytest.raises(StoreError):
            with store.write("proxy") as tx:
                tx.execute("DELETE FROM programs")

        # Direct SQL CHECK constraint proofs.
        bad_rows = [
            # wire_account_id without kind
            ("c1", None, "openai", None, None, "acct-1", None, "forwarded", None, None, None, "2026-12-15T00:00:00.000000Z", None),
            # wire_account_kind without id
            ("c2", None, "openai", None, None, None, "chatgpt_account_id", "forwarded", None, None, None, "2026-12-15T00:00:00.000000Z", None),
            # disallowed wire_account_kind
            ("c3", None, "openai", None, None, "a", "xai_key", "forwarded", None, None, None, "2026-12-15T00:00:00.000000Z", None),
            # disallowed state
            ("c4", None, "openai", None, None, None, None, "pending", None, None, None, "2026-12-15T00:00:00.000000Z", None),
            # forwarded with ended_at
            ("c5", None, "openai", None, None, None, None, "forwarded", None, None, None, "2026-12-15T00:00:00.000000Z", "2026-12-15T00:00:01.000000Z"),
            # completed without http_status
            ("c6", None, "openai", None, None, None, None, "completed", None, "normal_end", None, "2026-12-15T00:00:00.000000Z", "2026-12-15T00:00:01.000000Z"),
            # completed without stream_outcome
            ("c7", None, "openai", None, None, None, None, "completed", 200, None, None, "2026-12-15T00:00:00.000000Z", "2026-12-15T00:00:01.000000Z"),
            # completed with bad stream_outcome
            ("c8", None, "openai", None, None, None, None, "completed", 200, "timeout", None, "2026-12-15T00:00:00.000000Z", "2026-12-15T00:00:01.000000Z"),
            # failed without error_type
            ("c9", None, "openai", None, None, None, None, "failed", None, None, None, "2026-12-15T00:00:00.000000Z", "2026-12-15T00:00:01.000000Z"),
            # failed with http_status
            ("c10", None, "openai", None, None, None, None, "failed", 502, None, "OSError", "2026-12-15T00:00:00.000000Z", "2026-12-15T00:00:01.000000Z"),
        ]
        for row in bad_rows:
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("proxy") as tx:
                    tx.execute("INSERT INTO proxy_exchanges VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
    finally:
        store.close()


def test_c1_cutover_7a_and_field_ownership_declarations(tmp_path: Path) -> None:
    """cutover.apply_7a installs 'proxy' schema, and field_ownership.toml declares job:oc-payload-proxy + 13 field rows."""
    db_path = tmp_path / "engine.sqlite3"
    receipt = cutover.apply_7a(db_path)
    assert receipt["versions"]["proxy"] == 1
    assert any(name == "proxy" for name, _ in cutover.KEPT_SCHEMA_ENSURERS)

    toml_path = ROOT / "config" / "field_ownership.toml"
    data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    actors = identity.load_non_session_actors(toml_path)
    assert actors["oc-payload-proxy.service"] == {
        "id": "job:oc-payload-proxy",
        "kind": "job",
        "unit": "oc-payload-proxy.service",
        "acts": [],
    }
    proxy_units = [u for u in data["units"] if u.get("unit") == "oc-payload-proxy.service"]
    assert len(proxy_units) == 1, "oc-payload-proxy.service [[units]] row must not be duplicated"

    proxy_fields = [f for f in data["fields"] if f.get("table") == "proxy_exchanges"]
    assert len(proxy_fields) == 13
    assert all(f["block"] == "engine.proxy.proxy_exchanges" for f in proxy_fields)
    assert all(f["owner_script"] == "engine.proxy.store.ProxyStore" for f in proxy_fields)


def test_c1_proxy_store_cas_and_fail_closed_bounded_prune(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ProxyStore enforces INSERT-only (no replace), strict CAS, fail-closed retention config, and indexed bounded prune."""
    store = Store.memory()
    try:
        ensure_proxy_schema(store)
        row = record_forwarded(
            store,
            exchange_id="e-aaaa:1:1",
            session_id="ses_a",
            route="openai",
            requested_model="openai/gpt-5",
            wire_account_id="acct-1",
            wire_account_kind="chatgpt_account_id",
            forwarded_at=1_700_000_000.0,
        )
        assert row["state"] == "forwarded" and row["ended_at"] is None

        # Duplicate exchange_id fails loudly (never INSERT OR REPLACE).
        with pytest.raises(sqlite3.IntegrityError):
            record_forwarded(store, exchange_id="e-aaaa:1:1", route="openai", forwarded_at=1_700_000_001.0)

        # Sentinel "-" for absent session_id is refused.
        with pytest.raises(ValueError, match="'-'"):
            record_forwarded(store, exchange_id="e-aaaa:1:2", session_id="-", route="openai")

        done = complete_exchange(
            store,
            exchange_id="e-aaaa:1:1",
            http_status=200,
            stream_outcome="normal_end",
            response_model="gpt-5-2026-08",
            ended_at=1_700_000_005.0,
        )
        assert done["state"] == "completed" and done["http_status"] == 200 and done["response_model"] == "gpt-5-2026-08"

        # Second CAS transition is refused loudly.
        with pytest.raises(StateRefused) as err_dup:
            complete_exchange(store, exchange_id="e-aaaa:1:1", http_status=200, stream_outcome="normal_end")
        assert err_dup.value.code == "invalid_transition"

        with pytest.raises(StateRefused) as err_missing:
            fail_exchange(store, exchange_id="e-missing:1:1", error_type="ConnectionRefusedError")
        assert err_missing.value.code == "not_found"

        # Fail-closed retention config (missing file, missing key, invalid values).
        missing_cfg = tmp_path / "missing.json"
        with pytest.raises(ProxyConfigError) as e_miss:
            read_proxy_retention_days(config_path=missing_cfg)
        assert e_miss.value.code == "config_file_missing"

        bad_cfg = tmp_path / "oc_config.json"
        bad_cfg.write_text(json.dumps({}), encoding="utf-8")
        with pytest.raises(ProxyConfigError) as e_key:
            prune_older_than(store, config_path=bad_cfg, now=1_700_000_000.0)
        assert e_key.value.code == "config_key_missing"

        for bad_val in (0, -5, True, "30", 1.5, None):
            bad_cfg.write_text(json.dumps({PROXY_RETENTION_KEY: bad_val}), encoding="utf-8")
            with pytest.raises(ProxyConfigError) as e_inv:
                prune_older_than(store, config_path=bad_cfg, now=1_700_000_000.0)
            assert e_inv.value.code == "config_key_invalid"

        # Valid retention config: seed 3 old rows (2 completed + 1 orphaned forwarded) and 1 recent row.
        good_cfg = tmp_path / "good_oc_config.json"
        good_cfg.write_text(json.dumps({PROXY_RETENTION_KEY: 10}), encoding="utf-8")
        day = 86400.0
        now_ts = 1_700_000_000.0 + 30 * day

        record_forwarded(store, exchange_id="e-old:2:1", route="anthropic", forwarded_at=now_ts - 20 * day)
        fail_exchange(store, exchange_id="e-old:2:1", error_type="ConnectionResetError", ended_at=now_ts - 15 * day)
        # Orphaned forwarded row aged by forwarded_at via COALESCE(ended_at, forwarded_at).
        record_forwarded(store, exchange_id="e-old:3:1", route="openai", forwarded_at=now_ts - 12 * day)
        # Recent row (must survive).
        record_forwarded(store, exchange_id="e-new:1:1", route="openai", forwarded_at=now_ts - 2 * day)
        complete_exchange(store, exchange_id="e-new:1:1", http_status=200, stream_outcome="normal_end", ended_at=now_ts - 1 * day)

        # Attested actor refusal on wrong unit, acceptance on job:oc-engine-retention.
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-payload-proxy"))
        with pytest.raises(StateRefused) as e_auth:
            ProxyStore.prune_older_than(store, config_path=good_cfg, now=now_ts, attested_actor=True)
        assert e_auth.value.code == "no_authority"

        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-retention"))
        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        step1 = ProxyStore.prune_older_than(store, config_path=good_cfg, now=now_ts, delete_limit=2, attested_actor=True)
        assert step1["deleted"] == 2 and step1["exhausted"] is False and step1["cursor"] is not None
        step2 = ProxyStore.prune_older_than(
            store, config_path=good_cfg, now=now_ts, after=step1["cursor"], delete_limit=2, attested_actor=True
        )
        store.db.set_trace_callback(None)
        assert step2["deleted"] == 1 and step2["exhausted"] is True and step2["cursor"] is None
        assert step2["retention_days"] == 10

        remaining = [r["exchange_id"] for r in store.read("SELECT exchange_id FROM proxy_exchanges")]
        assert remaining == ["e-new:1:1"]

        select_sqls = [q for q in traced if "proxy_exchanges" in q and q.lstrip().upper().startswith("SELECT")]
        assert select_sqls
        for q in select_sqls:
            plan = [r["detail"] for r in store.db.execute("EXPLAIN QUERY PLAN " + q).fetchall()]
            assert any("proxy_exchanges_retention_idx" in d for d in plan), plan
            assert not any("TEMP B-TREE" in d for d in plan), plan
    finally:
        store.close()


def test_c1_room_readers_absent_table_and_keyset_pagination() -> None:
    """Room.proxy_exchanges* return unknown_coverage on absent table, full session list, and newest-first keyset pages."""
    empty_store = Store.memory()
    try:
        empty_room = Room.over(empty_store)
        r_sess = empty_room.proxy_exchanges("ses_absent")
        r_acct = empty_room.proxy_exchanges_by_account("acct-absent")
        assert r_sess["ok"] is False and r_sess["code"] == "unknown_coverage"
        assert r_acct["ok"] is False and r_acct["code"] == "unknown_coverage"
    finally:
        empty_store.close()

    store = Store.memory()
    try:
        ensure_proxy_schema(store)
        for i in range(5):
            eid = f"e-pg:{i:02d}:1"
            record_forwarded(
                store,
                exchange_id=eid,
                session_id="ses_all",
                route="openai",
                requested_model="openai/gpt-5",
                wire_account_id="acct-page",
                wire_account_kind="chatgpt_account_id",
                forwarded_at=1_700_000_000.0 + i,
            )
            if i < 3:
                complete_exchange(
                    store,
                    exchange_id=eid,
                    http_status=200,
                    stream_outcome="normal_end",
                    ended_at=1_700_001_000.0 + i,
                )
        room = Room.over(store)
        # Session reader returns EVERY row, never truncated.
        sess_res = room.proxy_exchanges("ses_all")
        assert sess_res["ok"] is True and sess_res["has_more"] is False and sess_res["next_cursor"] is None
        assert [r["exchange_id"] for r in sess_res["items"]] == [f"e-pg:{i:02d}:1" for i in range(5)]

        # Account reader supports one positional argument (9d usage_db_login call shape) and limit<=500.
        default_res = room.proxy_exchanges_by_account("acct-page")
        assert default_res["ok"] is True and len(default_res["items"]) == 5
        assert room.proxy_exchanges_by_account("acct-page", limit=501)["code"] == "invalid_argument"

        # Keyset page across completed (newest first) AND NULL ended_at (forwarded) rows with zero skips/dupes.
        seen: list[str] = []
        cursor = None
        while True:
            page = room.proxy_exchanges_by_account("acct-page", limit=2, cursor=cursor)
            assert page["ok"] is True
            for item in page["items"]:
                assert "_rowid" not in item
                seen.append(item["exchange_id"])
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        assert seen == ["e-pg:02:1", "e-pg:01:1", "e-pg:00:1", "e-pg:04:1", "e-pg:03:1"]
    finally:
        store.close()


# ------------------------------------------------------------------------------------ C2 proofs


def test_c2_live_proxy_retries_models_wire_identity_and_header_strip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """In-process proxy writes one row per attempt, truthful retried stream_outcome, models, NULL session, and wire identity."""
    db_path = tmp_path / "engine.sqlite3"
    store = Store.open(db_path, create=True)
    ensure_proxy_schema(store)
    upstream = _ScriptedUpstream([
        # Attempt 1: 429 with short clean-EOF JSON error body -> retried, stream_outcome='normal_end'
        {"status": 429, "headers": {"Content-Type": "application/json"}, "body": b'{"error":"busy"}'},
        # Attempt 2: 200 SSE carrying response.model -> stream_outcome='normal_end'
        {
            "status": 200,
            "headers": {"Content-Type": "text/event-stream"},
            "chunks": [
                b'data: {"type":"response.created","response":{"model":"gpt-5-live-2026"}}\n\n',
                b"data: [DONE]\n\n",
            ],
        },
        # Call 2 attempt 1: 429 with >2000B body (truncated by 2000B peek) -> stream_outcome='unknown'
        {"status": 429, "headers": {"Content-Type": "text/plain"}, "body": b"X" * 4096},
        # Call 2 attempt 2: 200 JSON response with top-level model
        {"status": 200, "headers": {"Content-Type": "application/json"}, "body": b'{"model":"claude-sonnet-4-6"}'},
        # Call 3: openrouter route with x-opencode-credential-id (must be stripped upstream, not invalid observe metadata!)
        {"status": 200, "headers": {"Content-Type": "application/json"}, "body": b'{"model":"deepseek/ds-41"}'},
        # Call 4: anthropic route without credential header or session header -> NULL session_id, NULL wire_account_*
        {"status": 200, "headers": {"Content-Type": "application/json"}, "body": b"{}"},
    ])
    _patch_route(monkeypatch, "openai", upstream.origin)
    _patch_route(monkeypatch, "anthropic", upstream.origin)
    _patch_route(monkeypatch, "openrouter", upstream.origin)

    base, srv, observer = _start_proxy_server(monkeypatch, tmp_path, store=store)
    try:
        # 1. OpenAI ChatGPT OAuth call: 429 retry + 200 SSE.
        code1, _ = _post(
            f"{base}/openai/v1/responses",
            json.dumps({"model": "gpt-5"}).encode(),
            headers={"x-opencode-session-id": "ses_oauth", "chatgpt-account-id": "acct-chatgpt-1"},
        )
        assert code1 == 200
        assert upstream.requests[0]["headers"].get("chatgpt-account-id") == "acct-chatgpt-1"

        # 2. Anthropic call with large 429 body (>2000B -> unknown) then 200 JSON.
        code2, _ = _post(
            f"{base}/anthropic/v1/messages",
            json.dumps({"model": "claude-sonnet-4-6"}).encode(),
            headers={"x-opencode-session-id": "ses_trunc"},
        )
        assert code2 == 200

        # 3. OpenRouter call with x-opencode-credential-id (stripped upstream, request_metadata stays 'missing').
        code3, _ = _post(
            f"{base}/openrouter/v1/chat/completions",
            json.dumps({"model": "deepseek/ds-41"}).encode(),
            headers={
                "x-opencode-session-id": "ses_cred",
                "x-opencode-credential-id": "cred-oc-9",
                "authorization": "Bearer sk-secret-never-stored",
            },
        )
        assert code3 == 200
        assert "x-opencode-credential-id" not in upstream.requests[4]["headers"]
        assert obs.request_metadata({"x-opencode-credential-id": "cred-oc-9"})["request_metadata"] == "missing"

        # 4. Anthropic call with NO session header and NO account header (only Authorization secret).
        code4, _ = _post(
            f"{base}/anthropic/v1/messages",
            b"{}",
            headers={"authorization": "Bearer sk-anthropic-secret"},
        )
        assert code4 == 200

        room = Room.over(store)
        oauth_rows = room.proxy_exchanges("ses_oauth")["items"]
        assert len(oauth_rows) == 2
        assert oauth_rows[0]["exchange_id"].endswith(":1") and oauth_rows[1]["exchange_id"].endswith(":2")
        assert oauth_rows[0]["http_status"] == 429 and oauth_rows[0]["stream_outcome"] == "normal_end"
        assert oauth_rows[1]["http_status"] == 200 and oauth_rows[1]["stream_outcome"] == "normal_end"
        assert oauth_rows[1]["requested_model"] == "openai/gpt-5"
        assert oauth_rows[1]["response_model"] == "gpt-5-live-2026"
        assert oauth_rows[1]["wire_account_id"] == "acct-chatgpt-1"
        assert oauth_rows[1]["wire_account_kind"] == "chatgpt_account_id"

        trunc_rows = room.proxy_exchanges("ses_trunc")["items"]
        assert len(trunc_rows) == 2
        assert trunc_rows[0]["http_status"] == 429 and trunc_rows[0]["stream_outcome"] == "unknown"
        assert trunc_rows[1]["http_status"] == 200 and trunc_rows[1]["response_model"] == "claude-sonnet-4-6"

        cred_rows = room.proxy_exchanges("ses_cred")["items"]
        assert len(cred_rows) == 1
        assert cred_rows[0]["wire_account_id"] == "cred-oc-9"
        assert cred_rows[0]["wire_account_kind"] == "opencode_credential_id"
        assert cred_rows[0]["requested_model"] == "openrouter/deepseek/ds-41"

        null_rows = [dict(r) for r in store.read("SELECT * FROM proxy_exchanges WHERE session_id IS NULL")]
        assert len(null_rows) == 1
        assert null_rows[0]["session_id"] is None
        assert null_rows[0]["requested_model"] is None
        assert null_rows[0]["wire_account_id"] is None
        assert null_rows[0]["wire_account_kind"] is None
    finally:
        srv.shutdown()
        srv.server_close()
        observer.finish()
        upstream.close()
        store.close()


def test_c2_connect_failure_records_failed_and_write_failure_never_blocks_relay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Pre-status connect error CAS-fails the attempt; R11 SQLite write error logs stderr+status counter and relays 200 OK."""
    # Part 1: Pre-status connect failure -> state='failed', error_type populated.
    db_ok = tmp_path / "ok.sqlite3"
    store_ok = Store.open(db_ok, create=True)
    ensure_proxy_schema(store_ok)
    # Grab an unused loopback port so connection fails immediately.
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    dead_port = sock.getsockname()[1]
    sock.close()
    _patch_route(monkeypatch, "anthropic", f"http://127.0.0.1:{dead_port}")
    base1, srv1, obs1 = _start_proxy_server(monkeypatch, tmp_path / "p1", store=store_ok, retry_overrides={"enabled": False})
    try:
        code, _ = _post(f"{base1}/anthropic/v1/messages", b'{"model":"claude-opus-5-5"}', headers={"x-opencode-session-id": "ses_fail"})
        assert code == 502
        rows = Room.over(store_ok).proxy_exchanges("ses_fail")["items"]
        assert len(rows) == 1
        assert rows[0]["state"] == "failed"
        assert rows[0]["error_type"]
        assert rows[0]["http_status"] is None and rows[0]["stream_outcome"] is None and rows[0]["ended_at"] is not None
    finally:
        srv1.shutdown()
        srv1.server_close()
        obs1.finish()
        store_ok.close()

    # Part 2: Hot-path R11 write failure (store missing proxy_exchanges table) -> relays 200 OK, stderr + status counter, no buffer.
    db_bad = tmp_path / "no_proxy_table.sqlite3"
    store_bad = Store.open(db_bad, create=True)  # deliberately NOT calling ensure_proxy_schema
    upstream = _ScriptedUpstream([{"status": 200, "headers": {"Content-Type": "application/json"}, "body": b'{"model":"ok"}'}])
    _patch_route(monkeypatch, "openai", upstream.origin)
    base2, srv2, obs2 = _start_proxy_server(monkeypatch, tmp_path / "p2", store=store_bad)
    try:
        code, body = _post(f"{base2}/openai/v1/responses", b'{"model":"gpt-5"}', headers={"x-opencode-session-id": "ses_werr"})
        assert code == 200 and body == b'{"model":"ok"}'
        err_text = capsys.readouterr().err
        assert "R11 proxy_exchanges record_forwarded failed" in err_text
        with urllib.request.urlopen(f"{base2}/_proxy/status", timeout=5) as st_resp:
            status = json.load(st_resp)
        assert status["proxy_exchange_write_error"] >= 1
        assert "proxy_exchange_write_error" in status["observation"]["coverage"]
        # Ensure schema later: zero buffered rows replay!
        ensure_proxy_schema(store_bad)
        assert Room.over(store_bad).proxy_exchanges("ses_werr")["items"] == []
    finally:
        srv2.shutdown()
        srv2.server_close()
        obs2.finish()
        upstream.close()
        store_bad.close()


def test_c2_single_form_unique_epoch_across_supervisor_restarts(tmp_path: Path) -> None:
    """Two separate _ProxyControl starts mint distinct single-form e-<uuid4 hex> epochs with no ':' and recorded created_at."""
    state_dir = tmp_path / "state"
    engine_db = tmp_path / "engine.sqlite3"
    store = Store.open(engine_db, create=True)
    ensure_proxy_schema(store)
    store.close()

    epochs: list[str] = []
    for idx in range(2):
        ctrl = proxy._ProxyControl(
            bind="127.0.0.1",
            port=0,
            state_dir=state_dir,
            engine_db=engine_db,
            invocation_id=f"inv-restart-{idx}",
            notify=lambda _m: None,
            entry_resolver=lambda _r: PROXY_DIR / "oc_payload_proxy.py",
            use_source_entry=False,
        )
        try:
            assert ctrl.start() is True
            assert ctrl.active is not None
            ep = ctrl.active.epoch
            assert re.fullmatch(r"e-[0-9a-f]{32}", ep), f"unexpected epoch format: {ep!r}"
            assert ":" not in ep
            rec = json.loads((state_dir / "supervisor.json").read_text(encoding="utf-8"))
            assert rec["workers"][0]["epoch"] == ep
            assert isinstance(rec["workers"][0]["created_at"], str) and rec["workers"][0]["created_at"].endswith("Z")
            epochs.append(ep)
        finally:
            if ctrl.active is not None:
                ctrl.active.proc.terminate()
                ctrl.active.proc.wait(timeout=5)
            ctrl.close()
    assert len(set(epochs)) == 2


def test_c2_wave21_9d_usage_db_login_and_refusals_round_trip(tmp_path: Path) -> None:
    """Wave 21 9d consumers (usage_db_login and usage_db_refusals) read real Room.over(store) R11 proxy_exchanges rows cleanly."""
    import usage_db_login
    import usage_db_refusals
    import usage_db_store

    store = Store.memory()
    usage_db = usage_db_store.connect(":memory:")
    try:
        ensure_proxy_schema(store)

        # Pick one live ChatGPT public model from the real catalog.
        pub_model = sorted(usage_db_login.public_models())[0]
        record_forwarded(
            store,
            exchange_id="e-9d:1:1",
            session_id="ses_9d",
            route="openai",
            requested_model=f"openai/{pub_model}",
            wire_account_id="acct-9d",
            wire_account_kind="chatgpt_account_id",
            forwarded_at=1_765_000_000.0,
        )
        complete_exchange(
            store,
            exchange_id="e-9d:1:1",
            http_status=200,
            stream_outcome="normal_end",
            response_model=pub_model,
            ended_at=1_765_000_005.0,
        )
        record_forwarded(
            store,
            exchange_id="e-9d:2:1",
            session_id="ses_9d",
            route="openai",
            requested_model=f"openai/{pub_model}",
            wire_account_id="acct-9d",
            wire_account_kind="chatgpt_account_id",
            forwarded_at=1_765_000_010.0,
        )
        complete_exchange(
            store,
            exchange_id="e-9d:2:1",
            http_status=429,
            stream_outcome="normal_end",
            ended_at=1_765_000_011.0,
        )

        room = Room.over(store)
        login_res = usage_db_login.ingest_proxy_login_observations(
            usage_db, room, sessions=["ses_9d"], accounts=["acct-9d"]
        )
        assert login_res["rows"] == 2 and login_res["changed"] == 2
        obs_rows = {
            r["call_id"]: (r["credential_id"], r["category"], r["model"])
            for r in usage_db.execute("SELECT call_id, credential_id, category, model FROM chatgpt_login_observations")
        }
        assert obs_rows["proxy:e-9d:1:1"] == ("acct-9d", "success", pub_model)
        assert obs_rows["proxy:e-9d:2:1"] == ("acct-9d", "http_429", pub_model)

        ref_res = usage_db_refusals._ingest_proxy_exchanges_refusals(usage_db, room, ["ses_9d"])
        assert ref_res["events"] == 1
        ref_row = dict(usage_db.execute("SELECT id, provider, account, http_status, source FROM refusals").fetchone())
        assert ref_row == {
            "id": "proxy:e-9d:2:1",
            "provider": "openai",
            "account": "acct-9d",
            "http_status": 429,
            "source": "proxy_exchanges",
        }
    finally:
        usage_db.close()
        store.close()
