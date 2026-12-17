"""Offline stateless tests for Grok's direct usage meter and R19 explicit refresh."""
import json
from pathlib import Path

import pytest

import oc_usage_api as api
import oc_usage_grok as grok

NOW = 1_796_250_000.0
ACCESS_TOKEN = "xai-oauth-fixture-secret"

GROK_BODY = {
    "config": {
        "creditUsagePercent": 34.2,
        "billingPeriodStart": "2026-12-01T00:00:00Z",
        "billingPeriodEnd": "2026-12-08T00:00:00Z",
        "isUnifiedBillingUser": True,
        "topUpMethod": "none",
        "prepaidBalance": {"val": "0"},
        "productUsage": [{"product": "cli", "usagePercent": 34.2}],
    }
}


def _cred_get(expires_ms=int((NOW + 3600) * 1000), active_oauth=True):
    def get(route):
        assert route in {"/api/integration", "/api/credential"}
        if route == "/api/integration":
            conns = [{"id": "cred_xai_oauth", "type": "credential", "label": "Grok Sub", "method": "oauth"}]
            if not active_oauth:
                conns.insert(0, {"id": "cred_xai_api", "type": "credential", "label": "API", "method": "key"})
            return [{"id": "xai", "connections": conns}]
        return [{
            "id": "cred_xai_oauth",
            "integrationID": "xai",
            "active": active_oauth,
            "value": {"type": "oauth", "access": ACCESS_TOKEN, "expires": expires_ms},
        }]
    return get


def test_grok_direct_read_coarse_ceiling_and_no_main_or_secret_leak():
    seen = []

    def fetch(url, headers):
        seen.append((url, headers))
        return GROK_BODY

    reading = grok.grok_usage(fetch=fetch, credential_get=_cred_get(), now=NOW)
    assert reading["ok"] is True and reading["status"] == "ok"
    assert reading["id"] == "grok:cred_xai_oauth"
    assert reading["account"]["label"] is None and reading["account"]["identity"] == "cred_xai_oauth"
    win = reading["windows"][0]
    assert win["percent_used"] == 35 and win["remaining"] == 65
    assert seen[0][0] == grok.GROK_USAGE_URL
    assert seen[0][1]["Authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert seen[0][1]["X-XAI-Token-Auth"] == "xai-grok-cli"
    rendered = "\n".join(grok.render_grok(reading))
    assert "cred_xai_oauth" in rendered and "main" not in rendered and ACCESS_TOKEN not in rendered
    assert ACCESS_TOKEN not in json.dumps(reading)


def test_grok_expired_or_rejected_token_returns_auth_needed_with_renew_hint_no_wake():
    expired = grok.grok_usage(
        fetch=lambda *a: pytest.fail("expired token must not fetch"),
        credential_get=_cred_get(expires_ms=int((NOW - 10) * 1000)),
        now=NOW,
    )
    assert expired["ok"] is False and expired["status"] == "auth_needed" and expired["stale"] is False
    assert "--provider grok --renew" in expired["error"]

    rejected = grok.grok_usage(
        fetch=lambda *a: (_ for _ in ()).throw(api.UsageHTTPError(401)),
        credential_get=_cred_get(),
        now=NOW,
    )
    assert rejected["ok"] is False and rejected["status"] == "auth_needed"
    assert "--provider grok --renew" in rejected["error"]


def test_grok_refresh_fails_closed_when_check_in_s_absent_from_seat_roles_toml(tmp_path):
    # Private seat_roles.toml omitting "oc_usage_grok.refresh" fails closed (zero code default).
    missing_toml = tmp_path / "seat_roles_missing.toml"
    missing_toml.write_text("[check_in_s]\nworker = 3600\n", encoding="utf-8")
    called = []
    with pytest.raises(api.ProviderError, match="grok_refresh_check_in_s_not_configured"):
        grok.refresh(
            seat_roles_path=missing_toml,
            dispatch=lambda **kw: called.append(kw),
            fetch=lambda *a: pytest.fail("must not read when check_in_s missing"),
        )
    assert called == []

    # Invalid boolean / non-positive value also fails closed.
    bad_toml = tmp_path / "seat_roles.toml"
    bad_toml.write_text('[check_in_s]\nworker = 3600\n"oc_usage_grok.refresh" = 0\n', encoding="utf-8")
    with pytest.raises(api.ProviderError, match="grok_refresh_check_in_s_not_configured"):
        grok.refresh(seat_roles_path=bad_toml, dispatch=lambda **kw: called.append(kw))
    assert called == []


def test_grok_refresh_reads_declared_check_in_s_from_repo_seat_roles_toml():
    # Desk D-922 / DR-20261216-124 declares [check_in_s]."oc_usage_grok.refresh" = 300 in config/seat_roles.toml.
    value = grok._refresh_check_in_s()
    assert type(value) is int and value == 300


def test_grok_refresh_dispatches_one_rowed_worker_without_close_on_done_then_reads_live(tmp_path):
    roles = tmp_path / "seat_roles.toml"
    roles.write_text('[check_in_s]\n"oc_usage_grok.refresh" = 600\n', encoding="utf-8")
    calls = []

    def fake_dispatch(**kwargs):
        calls.append(kwargs)
        return {"session": "ses_grok_refresh_1", "message_id": 42, "key": kwargs["m1_key"], "deduped": False}

    res = grok.refresh(
        seat_roles_path=roles,
        dispatch=fake_dispatch,
        fetch=lambda u, h: GROK_BODY,
        credential_get=_cred_get(),
        now=NOW,
    )
    assert len(calls) == 1
    d = calls[0]
    assert d["engine"] == "opencode"
    assert d["role"] == "worker"
    assert d["program"] is None and d["socket"] is None
    assert d["model"] == grok.REFRESH_MODEL and d["requested_model"] == grok.REFRESH_MODEL
    assert d["close_on_done"] == 0
    assert d["no_wait"] is True
    assert d["check_in_s"] == 600
    assert d["dispatch_args"] == {"launcher": "oc_usage_grok.refresh", "check_in_s": 600}
    assert d["body"] == grok.REFRESH_PROMPT
    assert res["ok"] is True
    assert res["dispatched_session"] == "ses_grok_refresh_1"
    assert res["m1_id"] == 42
    assert res["check_in_s"] == 600
    assert res["reading"]["ok"] is True and res["reading"]["windows"][0]["percent_used"] == 35


def test_grok_usage_uses_no_hardcoded_local_http_timeout(monkeypatch):
    import oc_client

    cred_rows = _cred_get()
    seen_urlopen: list[dict] = []
    seen_timeouts: list[object] = []
    base_url = "http://127.0.0.1:4096"

    class _Resp:
        def __init__(self, payload: bytes, status: int = 200):
            self._payload = payload
            self.status = status

        def read(self, _n: int = -1) -> bytes:
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    def fake_urlopen(req, timeout="UNSET"):
        assert req.full_url.startswith(base_url + "/")
        route = req.full_url[len(base_url):]
        seen_urlopen.append({"url": req.full_url, "route": route, "timeout": timeout})
        payload = json.dumps({"data": cred_rows(route)}).encode("utf-8")
        return _Resp(payload, status=200)

    class _Opener:
        def open(self, _req, timeout=None):
            seen_timeouts.append(timeout)
            return _Resp(json.dumps(GROK_BODY).encode("utf-8"))

    monkeypatch.setattr(oc_client, "auth_header", lambda **_kw: "Basic b3BlbmNvZGU6dGVzdA==")
    monkeypatch.setattr(oc_client, "_base_url", lambda **_kw: base_url)
    monkeypatch.setattr(oc_client.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(api.urllib.request, "build_opener", lambda *a: _Opener())

    reading = grok.grok_usage(now=NOW)
    assert reading["ok"] is True and reading["windows"][0]["percent_used"] == 35
    assert [(row["route"], row["timeout"]) for row in seen_urlopen] == [
        ("/api/integration", "UNSET"),
        ("/api/credential", "UNSET"),
    ]
    assert all(row["timeout"] == "UNSET" for row in seen_urlopen)
    assert seen_timeouts == [None]


def test_grok_refresh_threads_check_in_s_into_tx1_deadline_ring(tmp_path, monkeypatch):
    """WO-13: real-store refresh writes deadline:<S>:1 at started_at + 600 (not worker=3600)."""
    import oc_backend
    import oc_client
    import oc_seat
    from engine.alloc.store import Allocator
    from engine.login import schema as login_schema
    from engine.purge import schema as purge_schema
    from engine.room import Room
    from engine.state import schema as state_schema
    from engine.store import Store
    from engine.supervision import schema as supervision_schema

    roles = tmp_path / "seat_roles.toml"
    roles.write_text('[check_in_s]\nworker = 3600\n"oc_usage_grok.refresh" = 600\n', encoding="utf-8")

    store = Store.memory()
    state_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    Allocator(store)
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, seat, seat_number, holds_seat, covered_seq, started_at)
               VALUES ('ses_mgr', 'opencode', 'manager', 'freestanding', 0, 'role:primary', 1, 1, 0, 100.0)"""
        )
    room = Room.over(store)

    created_ids = iter(["ses_grok_real_1", "ses_grok_real_2"])
    monkeypatch.setattr(oc_client, "oc_create_session", lambda **kw: {"id": next(created_ids)})

    try:
        # 1. Explicit now=NOW: deadline ring until == started_at + 600 (distinct from worker=3600).
        res = grok.refresh(
            store=store,
            room=room,
            seat_roles_path=roles,
            fetch=lambda u, h: GROK_BODY,
            credential_get=_cred_get(),
            env={"OPENCODE_SESSION_ID": "ses_mgr"},
            now=NOW,
        )
        assert res["ok"] is True
        assert res["dispatched_session"] == "ses_grok_real_1"
        assert res["check_in_s"] == 600

        srow = store.read("SELECT started_at, role, close_on_done, requested_model FROM sessions WHERE id = ?", ("ses_grok_real_1",))[0]
        assert srow["started_at"] == pytest.approx(NOW)
        assert srow["role"] == "worker" and srow["close_on_done"] == 0
        assert srow["requested_model"] == grok.REFRESH_MODEL

        sup = store.read("SELECT deadline_n, deadline_id FROM session_supervision WHERE session = ?", ("ses_grok_real_1",))[0]
        assert sup["deadline_n"] == 1 and sup["deadline_id"] is not None

        ring = store.read("SELECT key, kind, \"to\", wake FROM messages WHERE id = ?", (sup["deadline_id"],))[0]
        assert ring["key"] == "deadline:ses_grok_real_1:1"
        assert ring["kind"] == "ring" and ring["to"] == "role:inbox"
        assert ring["wake"].startswith("at:")
        ring_until = float(ring["wake"][3:])
        assert ring_until == pytest.approx(srow["started_at"] + 600.0)
        assert ring_until != pytest.approx(srow["started_at"] + 3600.0)

        # 2. now=None: birth timestamp and start_args["until"] share the same clock read (zero drift).
        res2 = grok.refresh(
            store=store,
            room=room,
            seat_roles_path=roles,
            fetch=lambda u, h: GROK_BODY,
            credential_get=_cred_get(),
            env={"OPENCODE_SESSION_ID": "ses_mgr"},
        )
        assert res2["dispatched_session"] == "ses_grok_real_2"
        srow2 = store.read("SELECT started_at FROM sessions WHERE id = ?", ("ses_grok_real_2",))[0]
        sup2 = store.read("SELECT deadline_id FROM session_supervision WHERE session = ?", ("ses_grok_real_2",))[0]
        ring2 = store.read("SELECT wake FROM messages WHERE id = ?", (sup2["deadline_id"],))[0]
        assert float(ring2["wake"][3:]) == pytest.approx(srow2["started_at"] + 600.0)

        # 3. Invalid until/check_in_s combinations refuse loudly before any write.
        with pytest.raises(oc_backend.SeatError) as exc_both:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="opencode",
                role="worker",
                program=None,
                socket=None,
                body="ok",
                m1_key="grok-invalid-both",
                until=NOW + 100.0,
                check_in_s=600,
                env={"OPENCODE_SESSION_ID": "ses_mgr"},
            )
        assert exc_both.value.code == "invalid_argument"
    finally:
        store.close()
