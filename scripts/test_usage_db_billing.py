"""Payer retirement preserves recorded billing history and leaves new call billing columns null.

Proves:
- OpenCode calls supply no billing keys, even when a session has one proxy account.
- Deleted `ingest_billing` / `billing-identity` hook text stays absent from `usage_db_sources`
  and `usage_db_report`.
- The report counts calls recorded with a login and never splits by it.
"""
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

import usage_db_report as report_mod
import usage_db_sources as sources_mod
import usage_db_store as store_mod

T0_MS = 1_800_000_000_000


def _room_items_answer(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "ok": True,
        "as_of": T0_MS / 1000.0,
        "items": items,
        "has_more": False,
        "next_cursor": None,
        "data": {"count": len(items), "items": items},
        "error": None,
    }


def _room_error_answer(code: str, message: str = "") -> dict[str, Any]:
    return {
        "ok": False,
        "code": code,
        "message": message or code,
        "as_of": T0_MS / 1000.0,
        "data": None,
        "items": None,
        "has_more": False,
        "next_cursor": None,
        "error": {"code": code, "message": message or code},
    }


class _BillingRoomDouble:
    def __init__(self, proxy_by_session: dict[str, list[dict[str, Any]]]) -> None:
        self.proxy_by_session = proxy_by_session

    def purge(self, sid: str) -> dict[str, Any]:
        return _room_error_answer("not_found", f"not purged: {sid}")

    def proxy_exchanges(
        self,
        sid: str,
        *,
        wire_account_kind: str | None = None,
        states: tuple[str, ...] | None = None,
        refusal_statuses: tuple[int, ...] | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        del tx
        rows = list(self.proxy_by_session.get(sid, []))
        if wire_account_kind is not None:
            rows = [row for row in rows if row.get("wire_account_kind") == wire_account_kind]
        if states is not None:
            wanted = set(states)
            rows = [row for row in rows if row.get("state") in wanted]
        if refusal_statuses is not None:
            statuses = set(refusal_statuses)
            rows = [
                row for row in rows
                if (row.get("http_status") is not None and row.get("http_status") in statuses)
                or row.get("state") == "failed"
            ]
        return _room_items_answer(rows)


def _transport_for(sessions: dict[str, list[dict[str, Any]]]):
    def request(path: str) -> tuple[int, Any]:
        parsed = urlsplit(path)
        parts = parsed.path.strip("/").split("/")
        # /api/session/<sid>[/message[/<mid>]]
        sid = parts[2]
        msgs = sessions[sid]
        if len(parts) == 3:
            return 200, {"data": {"id": sid, "fork": False, "time": {"created": T0_MS}}}
        if len(parts) == 4 and parts[3] == "message":
            qs = parse_qs(parsed.query)
            cur = qs.get("cursor", [None])[0]
            start = 0 if cur is None else len(msgs)
            page = msgs[start:]
            nxt = f"after:{page[-1]['id']}" if page else cur
            return 200, {"data": page, "cursor": {"next": nxt} if nxt else {}}
        if len(parts) == 5 and parts[3] == "message":
            mid = parts[4]
            found = next((m for m in msgs if m["id"] == mid), None)
            return (200, {"data": found}) if found else (404, {"message": "not found"})
        return 404, {"message": f"unknown path {path}"}

    return request


def _assistant_msg(mid: str, offset_ms: int, provider: str, model_id: str) -> dict[str, Any]:
    created = T0_MS + offset_ms
    return {
        "id": mid,
        "type": "assistant",
        "model": {"providerID": provider, "id": model_id, "variant": "high"},
        "tokens": {"input": 100, "output": 40, "reasoning": 0, "cache": {"read": 500, "write": 0}},
        "finish": "stop",
        "time": {"created": created, "completed": created + 1000},
        "parts": [],
    }


def test_ingested_calls_have_no_payer_whatever_proxy_login(tmp_path: Path) -> None:
    """New calls have null billing columns, irrespective of proxy login or provider."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        with db:
            db.executemany(
                "INSERT INTO ingest_sessions (session_id, engine, discovered_at) VALUES (?,?,?)",
                [
                    ("ses-gpt", "opencode", T0_MS / 1000.0),
                    ("ses-ambig", "opencode", T0_MS / 1000.0),
                    ("ses-other", "opencode", T0_MS / 1000.0),
                ],
            )
        sessions = {
            "ses-gpt": [
                _assistant_msg("m-openai", 0, "openai", "gpt-5.6-luna"),
                _assistant_msg("m-xai", 5_000, "xai", "grok-4"),
                _assistant_msg("m-or", 10_000, "openrouter", "deepseek/deepseek-v4.1"),
                {"id": "idle-1", "type": "idle", "outcome": "completed", "time": {"created": T0_MS + 15_000}},
            ],
            "ses-ambig": [
                _assistant_msg("m-ambig", 0, "openai", "gpt-5.6-luna"),
                {"id": "idle-2", "type": "idle", "outcome": "completed", "time": {"created": T0_MS + 5_000}},
            ],
            "ses-other": [
                _assistant_msg("m-no-r11", 0, "openai", "gpt-5.6-luna"),
                {"id": "idle-3", "type": "idle", "outcome": "completed", "time": {"created": T0_MS + 5_000}},
            ],
        }
        room = _BillingRoomDouble(
            {
                "ses-gpt": [
                    {
                        "exchange_id": "ex-1",
                        "wire_account_kind": "chatgpt_account_id",
                        "wire_account_id": "acct-personal",
                        "route": "openai",
                    }
                ],
                "ses-ambig": [
                    {
                        "exchange_id": "ex-2",
                        "wire_account_kind": "chatgpt_account_id",
                        "wire_account_id": "acct-personal",
                        "route": "openai",
                    },
                    {
                        "exchange_id": "ex-3",
                        "wire_account_kind": "chatgpt_account_id",
                        "wire_account_id": "acct-work",
                        "route": "openai",
                    },
                ],
                "ses-other": [],
            }
        )
        sources_mod.ingest_opencode(db, room, request=_transport_for(sessions))

        rows = {
            r["message_id"]: tuple(r)[1:]
            for r in db.execute(
                "SELECT message_id,billing_account,billing_evidence,billing_provider,"
                "billing_account_label,billing_account_kind FROM calls"
            ).fetchall()
        }
        assert set(rows) == {"m-openai", "m-xai", "m-or", "m-ambig", "m-no-r11"}
        assert all(row == (None,) * 5 for row in rows.values())
    finally:
        db.close()


def test_billing_identity_hook_removed_from_sources_and_report() -> None:
    """Deleted ingest_billing and billing-identity hook prose are gone from sources and report."""
    assert not hasattr(sources_mod, "ingest_billing")
    assert not hasattr(sources_mod, "BILLING")
    assert "billing-identity" not in inspect.getsource(sources_mod)
    assert "billing-identity" not in inspect.getsource(report_mod)


def test_report_keeps_recorded_account_rows_whole_and_offers_no_login_split(tmp_path: Path) -> None:
    """Calls recorded with a login still count in every total; the report neither filters nor groups by that login."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        with db:
            for number, account in enumerate(("acct-personal", "acct-work")):
                store_mod.upsert_call(db, {
                    "id": f"opencode:m{number}", "session_id": "s1", "timestamp": T0_MS / 1000.0 + number,
                    "provider": "openai", "model": "gpt-5.6-luna", "usage_known": 1, "is_final": 1,
                    "input_uncached": 100, "output": 20, "source": "opencode", "service_tier": "standard",
                    "billing_account": account, "billing_evidence": "R11 proxy_exchanges chatgpt_account_id",
                })
        since, until = T0_MS / 1000.0 - 10, T0_MS / 1000.0 + 10
        report = report_mod.make_report(db, since, until)
        assert [(pool["provider"], pool["round_trips"]) for pool in report["pools"]] == [("openai", 2)]
        assert "billing_account" not in report["pools"][0] and "unknown_billing_calls" not in report["coverage"]
        with pytest.raises(TypeError):
            report_mod.make_report(db, since, until, account="acct-personal")
    finally:
        db.close()
