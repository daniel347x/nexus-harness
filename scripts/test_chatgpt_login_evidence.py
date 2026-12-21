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


def test_login_evidence_selects_newest_completed_and_failed_with_limit_one_and_typed_room_errors(tmp_path):
    """A35: >200 completed rows still yield the newest completed and failed rows via exact limit=1 queries."""
    reg = _write_registry(
        tmp_path,
        personal_id=None,
        work_id="cred_work",
        work_chatgpt_id="acct_paged_work",
    )
    store = Store.memory()
    proxy_schema.ensure(store)
    # 1 older failed exchange beneath 205 newer completed rows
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

    # A35: account evidence asks each exact wire kind and state with limit=1, never paging history.
    completed_row = {
        "exchange_id": "ep_fake:newest:ok",
        "state": "completed",
        "http_status": 200,
        "stream_outcome": "normal_end",
        "requested_model": "openai/gpt-6.2-sol",
        "response_model": "gpt-6.2-sol",
        "ended_at": "2026-12-15T00:00:05.000000Z",
        "wire_account_kind": "chatgpt_account_id",
    }
    failed_row = {
        "exchange_id": "ep_fake:newest:failed",
        "state": "failed",
        "error_type": "ConnectionError",
        "requested_model": "openai/gpt-6.2-sol",
        "ended_at": "2026-12-15T00:00:01.000000Z",
        "wire_account_kind": "chatgpt_account_id",
    }

    class _SelectedAccountRoom:
        def __init__(self, rows_by_lookup, *, error=None):
            self.rows_by_lookup = rows_by_lookup
            self.error = error
            self.calls = []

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
            del tx
            self.calls.append((wire_account_id, wire_account_kind, states, limit, cursor))
            if self.error is not None:
                code, message = self.error
                return {
                    "ok": False,
                    "code": code,
                    "message": message,
                    "as_of": 1_800_000_000.0,
                    "data": None,
                    "items": None,
                    "has_more": False,
                    "next_cursor": None,
                    "error": {"code": code, "message": message},
                }
            rows = [
                dict(row)
                for row in self.rows_by_lookup.get((wire_account_id, wire_account_kind), [])
                if states is None or row.get("state") in set(states)
            ]
            return {
                "ok": True,
                "as_of": 1_800_000_000.0,
                "items": rows,
                # The consumer does not page history: a malformed history cursor is irrelevant.
                "has_more": True,
                "next_cursor": None,
                "data": {"count": len(rows), "items": rows},
                "error": None,
            }

    expected_calls = [
        ("acct_paged_work", "chatgpt_account_id", ("completed",), 1, None),
        ("acct_paged_work", "chatgpt_account_id", ("failed",), 1, None),
        ("cred_work", "opencode_credential_id", ("completed",), 1, None),
        ("cred_work", "opencode_credential_id", ("failed",), 1, None),
    ]

    room = _SelectedAccountRoom({("acct_paged_work", "chatgpt_account_id"): [completed_row, failed_row]})
    work = _by_label(accounts.login_evidence(reg, get=LocalNativeStub("cred_work").get, room=room))["work"]
    assert room.calls == expected_calls
    assert work["status"] == "ok" and work["reason"] is None
    assert work["last_completed"] == {
        "exchange_id": "ep_fake:newest:ok",
        "http_status": 200,
        "stream_outcome": "normal_end",
        "requested_model": "openai/gpt-6.2-sol",
        "response_model": "gpt-6.2-sol",
        "ended_at": "2026-12-15T00:00:05.000000Z",
        "wire_account_kind": "chatgpt_account_id",
        "evidence_kind": "sent_and_answered",
    }
    assert work["last_failed"] == {
        "exchange_id": "ep_fake:newest:failed",
        "error_type": "ConnectionError",
        "requested_model": "openai/gpt-6.2-sol",
        "ended_at": "2026-12-15T00:00:01.000000Z",
        "wire_account_kind": "chatgpt_account_id",
        "evidence_kind": "sent_and_answered",
    }

    # A missing failed state is reported honestly as None, never invented from the completed row.
    room_missing = _SelectedAccountRoom({("acct_paged_work", "chatgpt_account_id"): [completed_row]})
    missing = _by_label(accounts.login_evidence(reg, get=LocalNativeStub("cred_work").get, room=room_missing))["work"]
    assert room_missing.calls == expected_calls
    assert missing["status"] == "ok"
    assert missing["last_completed"]["exchange_id"] == "ep_fake:newest:ok"
    assert missing["last_failed"] is None

    # No rows at all remains an explicit missing-record answer.
    room_empty = _SelectedAccountRoom({})
    empty = _by_label(accounts.login_evidence(reg, get=LocalNativeStub("cred_work").get, room=room_empty))["work"]
    assert room_empty.calls == expected_calls
    assert empty["status"] == "not_known" and empty["reason"] == "no_proxy_exchanges_recorded"
    assert empty["last_completed"] is None and empty["last_failed"] is None

    # Actual not-ok Room answers still fail the evidence as not_known and stop reading.
    room_error = _SelectedAccountRoom({}, error=("boom", "fixture failure"))
    errored = _by_label(accounts.login_evidence(reg, get=LocalNativeStub("cred_work").get, room=room_error))["work"]
    assert room_error.calls == [expected_calls[0]]
    assert errored["status"] == "not_known"
    assert errored["reason"] == "boom: fixture failure"
    assert errored["last_completed"] is None and errored["last_failed"] is None
