"""Billing attribution in v7 usage ledger (rebuilt after [ap:HAOAN5] deleted billing-identity hook).

Proves:
- OpenCode ChatGPT OAuth calls carry billing_account strictly from R11 Room.proxy_exchanges
  (`wire_account_kind == 'chatgpt_account_id'`) when unambiguous.
- Non-ChatGPT OpenCode calls (and ChatGPT calls with zero or ambiguous R11 rows) stay
  `billing_account = None`, `billing_evidence = 'not recorded'`.
- Deleted `ingest_billing` / `billing-identity` hook text stays absent from `usage_db_sources`
  and `usage_db_report`.
- Report `account_terms` and `where_clause` still filter cleanly by recorded account.
"""
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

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

    def proxy_exchanges(self, sid: str) -> dict[str, Any]:
        return _room_items_answer(list(self.proxy_by_session.get(sid, [])))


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


def test_r11_chatgpt_attribution_and_non_chatgpt_not_recorded(tmp_path: Path) -> None:
    """ChatGPT OAuth calls take wire_account_id from R11 proxy_exchanges; other routes record 'not recorded'."""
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
            r["message_id"]: (r["billing_account"], r["billing_evidence"])
            for r in db.execute("SELECT message_id, billing_account, billing_evidence FROM calls").fetchall()
        }
        assert rows["m-openai"] == ("acct-personal", "R11 proxy_exchanges chatgpt_account_id")
        # Non-ChatGPT OpenCode calls stay None / NOT_PERSISTED ('Historical account is not recorded').
        assert rows["m-xai"] == (None, sources_mod.NOT_PERSISTED)
        assert rows["m-or"] == (None, sources_mod.NOT_PERSISTED)
        # Ambiguous or absent R11 rows stay None / NOT_PERSISTED (never guessed).
        assert rows["m-ambig"] == (None, sources_mod.NOT_PERSISTED)
        assert rows["m-no-r11"] == (None, sources_mod.NOT_PERSISTED)
    finally:
        db.close()


def test_billing_identity_hook_removed_from_sources_and_report() -> None:
    """Deleted ingest_billing and billing-identity hook prose are gone from sources and report."""
    assert not hasattr(sources_mod, "ingest_billing")
    assert not hasattr(sources_mod, "BILLING")
    assert "billing-identity" not in inspect.getsource(sources_mod)
    assert "billing-identity" not in inspect.getsource(report_mod)


def test_report_account_filter_matches_recorded_r11_account(tmp_path: Path) -> None:
    """where_clause / account_terms filter calls cleanly by recorded billing_account."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        with db:
            store_mod.upsert_call(db, {
                "id": "opencode:m1", "session_id": "s1", "timestamp": T0_MS / 1000.0,
                "provider": "openai", "model": "gpt-5.6-luna", "usage_known": 1,
                "input_uncached": 100, "output": 20, "source": "opencode",
                "billing_account": "acct-personal", "billing_evidence": "R11 proxy_exchanges chatgpt_account_id",
            })
            store_mod.upsert_call(db, {
                "id": "opencode:m2", "session_id": "s1", "timestamp": T0_MS / 1000.0 + 1,
                "provider": "openai", "model": "gpt-5.6-luna", "usage_known": 1,
                "input_uncached": 200, "output": 30, "source": "opencode",
                "billing_account": "acct-work", "billing_evidence": "R11 proxy_exchanges chatgpt_account_id",
            })
        assert ("billing_account_label", "acct-personal") in report_mod.account_terms("acct-personal")
        where, params = report_mod.where_clause(T0_MS / 1000.0 - 10, T0_MS / 1000.0 + 10, account="acct-personal")
        matched = [r["id"] for r in db.execute(f"SELECT id FROM calls c WHERE {where}", params).fetchall()]
        assert matched == ["opencode:m1"]
    finally:
        db.close()
