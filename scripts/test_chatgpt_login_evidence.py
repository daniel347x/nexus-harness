"""Offline tests for rebuilt chatgpt_accounts.login_evidence on R11 Room.proxy_exchanges_by_account."""
from __future__ import annotations

import json
import pytest

import chatgpt_accounts as accounts
import oc_chatgpt_accounts as cli
from engine.proxy import schema as proxy_schema
from engine.proxy.store import ProxyStore
from engine.room import Room
from engine.store import Store


class LocalNativeStub:
    """In-file public /api/integration test double (replaces deleted test_chatgpt_readiness.Native)."""

    def __init__(self, active: str = "cred_work") -> None:
        self.active = active
        self.calls: list[tuple[str, str]] = []

    def get(self, route: str) -> list[dict]:
        assert route == "/api/integration"
        self.calls.append(("GET", route))
        rows = [
            {"type": "credential", "id": "cred_work", "label": "Work", "method": "oauth"},
            {"type": "credential", "id": "cred_personal", "label": "Personal", "method": "oauth"},
        ]
        if self.active == "cred_personal":
            rows.reverse()
        return [{"id": "openai", "name": "OpenAI", "connections": rows}]


def _write_registry(
    tmp_path,
    personal_id: str | None = "cred_personal",
    work_id: str | None = "cred_work",
    *,
    personal_chatgpt_id: str | None = None,
    work_chatgpt_id: str | None = None,
):
    path = tmp_path / "chatgpt-accounts.json"
    personal = {"codex_home": str(tmp_path / "personal-codex"), "opencode_credential_id": personal_id}
    work = {"codex_home": str(tmp_path / "work-codex"), "opencode_credential_id": work_id}
    if personal_chatgpt_id is not None:
        personal["chatgpt_account_id"] = personal_chatgpt_id
    if work_chatgpt_id is not None:
        work["chatgpt_account_id"] = work_chatgpt_id
    path.write_text(json.dumps({"personal": personal, "work": work}), encoding="utf-8")
    return path


def _by_label(payload: dict) -> dict[str, dict]:
    return {row["label"]: row for row in payload["accounts"]}


def test_login_evidence_reads_r11_proxy_exchanges_and_keeps_three_facts_separate(tmp_path):
    reg = _write_registry(tmp_path)
    (tmp_path / "work-codex").mkdir()
    (tmp_path / "work-codex/auth.json").write_text("{}", encoding="utf-8")

    store = Store.memory()
    proxy_schema.ensure(store)
    ProxyStore.record_forwarded(
        store,
        exchange_id="ep1:1:1",
        session_id="ses_1",
        route="openai",
        requested_model="openai/gpt-6.2-sol",
        wire_account_id="cred_work",
        wire_account_kind="opencode_credential_id",
        forwarded_at=1700000000.0,
    )
    ProxyStore.complete_exchange(
        store,
        exchange_id="ep1:1:1",
        http_status=200,
        stream_outcome="normal_end",
        response_model="gpt-6.2-sol",
        ended_at=1700000005.0,
    )
    ProxyStore.record_forwarded(
        store,
        exchange_id="ep1:2:1",
        session_id="ses_1",
        route="openai",
        requested_model="openai/gpt-6.2-sol",
        wire_account_id="cred_work",
        wire_account_kind="opencode_credential_id",
        forwarded_at=1700000010.0,
    )
    ProxyStore.fail_exchange(
        store,
        exchange_id="ep1:2:1",
        error_type="ConnectionResetError",
        ended_at=1700000012.0,
    )

    native = LocalNativeStub("cred_work")
    payload = accounts.login_evidence(reg, get=native.get, store=store, now=1700500000.0)
    try:
        assert payload["status"] == "ok"
        assert payload["live_active"]["known"] is True
        assert payload["live_active"]["credential_id"] == "cred_work"
        assert payload["inference_usability"] == "not_known"
        assert payload["evidence_kind"] == "sent_and_answered"
        assert "never proves" in payload["codex_quota_note"].lower()

        rows = _by_label(payload)
        work = rows["work"]
        assert work["active"] is True
        assert work["codex_auth_present"] is True
        assert work["inference_usability"] == "not_known"
        assert work["status"] == "ok"
        assert work["last_completed"] == {
            "exchange_id": "ep1:1:1",
            "http_status": 200,
            "stream_outcome": "normal_end",
            "requested_model": "openai/gpt-6.2-sol",
            "response_model": "gpt-6.2-sol",
            "ended_at": "2023-11-14T22:13:25.000000Z",
            "wire_account_kind": "opencode_credential_id",
            "evidence_kind": "sent_and_answered",
        }
        assert work["last_failed"] == {
            "exchange_id": "ep1:2:1",
            "error_type": "ConnectionResetError",
            "requested_model": "openai/gpt-6.2-sol",
            "ended_at": "2023-11-14T22:13:32.000000Z",
            "wire_account_kind": "opencode_credential_id",
            "evidence_kind": "sent_and_answered",
        }
        # Zero age-threshold labels even 500,000s later
        dumped = json.dumps(payload)
        for forbidden in ("stale", "recent_success", "unverified", "chatgpt_login_observations"):
            assert forbidden not in dumped

        personal = rows["personal"]
        assert personal["active"] is False
        assert personal["chatgpt_account_id_declared"] is False
        assert personal["status"] == "not_known"
        assert personal["reason"] == "chatgpt_account_id_not_declared"
        assert personal["last_completed"] is None and personal["last_failed"] is None
    finally:
        store.close()


def test_login_evidence_unknown_coverage_and_unreadable_live_active(tmp_path):
    reg = _write_registry(tmp_path, personal_id=None)
    store = Store.memory()  # proxy_exchanges table NOT ensured -> Room returns unknown_coverage
    try:
        payload = accounts.login_evidence(
            reg,
            get=lambda *a, **k: (_ for _ in ()).throw(ConnectionRefusedError("down")),
            room=Room.over(store),
        )
        assert payload["status"] == "not_known"
        assert payload["live_active"]["known"] is False
        assert payload["live_active"]["status"] == "not_known"
        assert "ConnectionRefusedError" in payload["live_active"]["detail"]
        assert payload["exchange_store"]["status"] == "not_known"
        assert "unknown_coverage" in (payload["exchange_store"]["reason"] or "")

        rows = _by_label(payload)
        assert rows["personal"]["reason"] == "no_account_identity_declared"
        assert rows["work"]["status"] == "not_known"
        assert "unknown_coverage" in (rows["work"]["reason"] or "")
    finally:
        store.close()


def test_login_evidence_propagates_registry_errors_loudly(tmp_path):
    with pytest.raises(accounts.RegistryError):
        accounts.login_evidence(tmp_path / "missing.json", get=LocalNativeStub().get)

    bad = tmp_path / "bad.json"
    bad.write_text("{invalid", encoding="utf-8")
    with pytest.raises(accounts.RegistryError):
        accounts.login_evidence(bad, get=LocalNativeStub().get)


def test_cli_status_reports_live_selection_and_r11_evidence_without_probing(tmp_path, monkeypatch, capsys):
    reg = _write_registry(tmp_path)
    store = Store.memory()
    proxy_schema.ensure(store)
    native = LocalNativeStub("cred_work")
    monkeypatch.setattr(accounts, "registry_path", lambda: reg)
    monkeypatch.setattr(accounts, "_public_integrations", lambda route, timeout=None: native.get(route))
    monkeypatch.setattr(accounts, "_open_default_room", lambda: (None, Room.over(store), None))
    try:
        rc = cli.main(["status", "--json"])
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is True
        assert "login not probed" in out["detail"]
        assert out["active"]["credential_id"] == "cred_work"
        assert out["login_evidence"]["evidence_kind"] == "sent_and_answered"
        assert all(method == "GET" for method, _ in native.calls)
    finally:
        store.close()


def test_login_evidence_e2e_joins_real_proxy_extract_wire_account_and_separates_kinds(tmp_path):
    """WO-7 F7: real proxy._extract_wire_account('openai', ...) -> ProxyStore -> Room -> login_evidence with kind separation."""
    import importlib.util
    from pathlib import Path

    proxy_path = Path(__file__).resolve().parent.parent / "proxy" / "oc_payload_proxy.py"
    spec = importlib.util.spec_from_file_location("oc_payload_proxy_wo7_test", proxy_path)
    assert spec is not None and spec.loader is not None
    proxy_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(proxy_mod)

    wire_id, wire_kind = proxy_mod._extract_wire_account(
        "openai",
        {"chatgpt-account-id": "acct_org_work_42", "x-opencode-credential-id": "cred_work"},
    )
    assert (wire_id, wire_kind) == ("acct_org_work_42", "chatgpt_account_id")

    reg = _write_registry(
        tmp_path,
        personal_id="cred_personal",
        work_id="cred_work",
        personal_chatgpt_id="acct_org_personal_01",
        work_chatgpt_id="acct_org_work_42",
    )
    store = Store.memory()
    proxy_schema.ensure(store)
    ProxyStore.record_forwarded(
        store,
        exchange_id="ep_real:1:1",
        session_id="ses_real",
        route="openai",
        requested_model="openai/gpt-6.2-sol",
        wire_account_id=wire_id,
        wire_account_kind=wire_kind,
        forwarded_at=1700000100.0,
    )
    ProxyStore.complete_exchange(
        store,
        exchange_id="ep_real:1:1",
        http_status=200,
        stream_outcome="normal_end",
        response_model="gpt-6.2-sol",
        ended_at=1700000104.0,
    )
    ProxyStore.record_forwarded(
        store,
        exchange_id="ep_real:2:1",
        session_id="ses_real",
        route="openai",
        requested_model="openai/gpt-6.2-sol",
        wire_account_id=wire_id,
        wire_account_kind=wire_kind,
        forwarded_at=1700000110.0,
    )
    ProxyStore.fail_exchange(
        store,
        exchange_id="ep_real:2:1",
        error_type="TimeoutError",
        ended_at=1700000112.0,
    )
    # Cross-kind collision guard: a row using personal's chatgpt_account_id string but WRONG wire_account_kind MUST NOT match!
    ProxyStore.record_forwarded(
        store,
        exchange_id="ep_wrong_kind:1:1",
        session_id="ses_other",
        route="openai",
        requested_model="openai/gpt-6.2-sol",
        wire_account_id="acct_org_personal_01",
        wire_account_kind="opencode_credential_id",
        forwarded_at=1700000120.0,
    )
    ProxyStore.complete_exchange(
        store,
        exchange_id="ep_wrong_kind:1:1",
        http_status=200,
        stream_outcome="normal_end",
        response_model="gpt-6.2-sol",
        ended_at=1700000125.0,
    )

    try:
        payload = accounts.login_evidence(reg, get=LocalNativeStub("cred_work").get, store=store)
        rows = _by_label(payload)
        work = rows["work"]
        assert work["status"] == "ok"
        assert work["chatgpt_account_id_declared"] is True
        assert work["last_completed"]["exchange_id"] == "ep_real:1:1"
        assert work["last_completed"]["wire_account_kind"] == "chatgpt_account_id"
        assert work["last_failed"]["exchange_id"] == "ep_real:2:1"
        assert work["last_failed"]["wire_account_kind"] == "chatgpt_account_id"

        # Personal declared chatgpt_account_id='acct_org_personal_01'; opencode_credential_id row with same id string is ignored.
        personal = rows["personal"]
        assert personal["chatgpt_account_id_declared"] is True
        assert personal["status"] == "not_known"
        assert personal["reason"] == "no_proxy_exchanges_recorded"
        assert personal["last_completed"] is None
    finally:
        store.close()


def test_login_evidence_paginates_past_200_rows_via_next_cursor_and_fails_loudly_on_missing_cursor(tmp_path):
    """WO-7 F14: >200 completed rows on page 1 still find an older failed row on page 2 via next_cursor."""
    reg = _write_registry(
        tmp_path,
        personal_id=None,
        work_id="cred_work",
        work_chatgpt_id="acct_paged_work",
    )
    store = Store.memory()
    proxy_schema.ensure(store)
    # 1 older failed exchange (lands on page 2 after 205 newer completed rows)
    ProxyStore.record_forwarded(
        store,
        exchange_id="ep_page:fail:1",
        session_id="ses_p",
        route="openai",
        requested_model="openai/gpt-6.2-sol",
        wire_account_id="acct_paged_work",
        wire_account_kind="chatgpt_account_id",
        forwarded_at=1700000000.0,
    )
    ProxyStore.fail_exchange(
        store,
        exchange_id="ep_page:fail:1",
        error_type="ConnectionError",
        ended_at=1700000001.0,
    )
    for i in range(1, 206):
        eid = f"ep_page:ok:{i}"
        ts = 1700000100.0 + i
        ProxyStore.record_forwarded(
            store,
            exchange_id=eid,
            session_id="ses_p",
            route="openai",
            requested_model="openai/gpt-6.2-sol",
            wire_account_id="acct_paged_work",
            wire_account_kind="chatgpt_account_id",
            forwarded_at=ts,
        )
        ProxyStore.complete_exchange(
            store,
            exchange_id=eid,
            http_status=200,
            stream_outcome="normal_end",
            response_model="gpt-6.2-sol",
            ended_at=ts + 0.5,
        )

    try:
        payload = accounts.login_evidence(reg, get=LocalNativeStub("cred_work").get, store=store)
        work = _by_label(payload)["work"]
        assert work["status"] == "ok"
        assert work["last_completed"]["exchange_id"] == "ep_page:ok:205"
        assert work["last_failed"]["exchange_id"] == "ep_page:fail:1"
        assert work["last_failed"]["error_type"] == "ConnectionError"
        assert work["last_failed"]["wire_account_kind"] == "chatgpt_account_id"
    finally:
        store.close()

    # Broken Room pagination envelope (has_more=True with missing next_cursor) fails loudly instead of truncating.
    class _BrokenPaginationRoom:
        def proxy_exchanges_by_account(
            self,
            wire_account_id: str,
            *,
            wire_account_kind: str | None = None,
            states: tuple[str, ...] | None = None,
            limit: int = 200,
            cursor: str | None = None,
            tx: object = None,
        ):
            del wire_account_id, limit, cursor, tx
            row = {
                "exchange_id": "ep:1:1",
                "state": "completed",
                "http_status": 200,
                "stream_outcome": "normal_end",
                "requested_model": "openai/gpt-6.2-sol",
                "response_model": "gpt-6.2-sol",
                "ended_at": "2026-12-15T00:00:00.000000Z",
                "wire_account_kind": "chatgpt_account_id",
            }
            matches = (
                (wire_account_kind is None or row["wire_account_kind"] == wire_account_kind)
                and (states is None or row["state"] in set(states))
            )
            return {
                "ok": True,
                "items": [row] if matches else [],
                "has_more": True,
                "next_cursor": None,
            }

    with pytest.raises(RuntimeError, match="next_cursor"):
        accounts.login_evidence(reg, get=LocalNativeStub("cred_work").get, room=_BrokenPaginationRoom())
