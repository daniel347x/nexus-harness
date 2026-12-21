"""Locked 9d tests for first-class ChatGPT login observations (usage_db_login.py).

Covers the three locked test IDs from 16-s16-X4XSGN.md:356:
- test_success_and_refusal_from_proxy_records
- test_prehttp_auth_failure_credential_not_known
- test_no_sample_window_or_prose_category
"""
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest

import usage_db_login as login_mod
import usage_db_store as store_mod


def _room_items_answer(items: list[dict[str, Any]], *, more: bool = False, cursor: str | None = None) -> dict[str, Any]:
    """Exact Room._answer(items=...) envelope shape (scripts/engine/room.py:955-964)."""
    return {
        "ok": True,
        "as_of": 1_800_000_000.0,
        "items": items,
        "has_more": bool(more),
        "next_cursor": cursor,
        "data": {"count": len(items), "items": items},
        "error": None,
    }


class _ProxyRoomDouble:
    """Explicit test-named Room double answering R11 proxy_exchanges strictly in Room._answer shape."""

    def __init__(
        self,
        *,
        by_session: dict[str, list[dict[str, Any]]] | None = None,
        by_account: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        self._by_session = by_session or {}
        self._by_account = by_account or {}

    def proxy_exchanges(
        self,
        session_id: str,
        *,
        wire_account_kind: str | None = None,
        states: tuple[str, ...] | None = None,
        refusal_statuses: tuple[int, ...] | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        del tx
        rows = list(self._by_session.get(session_id, []))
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

    def proxy_exchanges_by_account(
        self,
        wire_account_id: str,
        *,
        wire_account_kind: str | None = None,
        states: tuple[str, ...] | None = None,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        del limit, cursor, tx
        rows = list(self._by_account.get(wire_account_id, []))
        if wire_account_kind is not None:
            rows = [row for row in rows if row.get("wire_account_kind") == wire_account_kind]
        if states is not None:
            wanted = set(states)
            rows = [row for row in rows if row.get("state") in wanted]
        return _room_items_answer(rows)


def test_success_and_refusal_from_proxy_records(tmp_path: Path) -> None:
    """R11 proxy_exchanges rows fold strictly from declared wire fields into chatgpt_login_observations."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        public_model = sorted(login_mod.public_models())[0]
        room = _ProxyRoomDouble(
            by_session={
                "ses-1": [
                    {
                        "exchange_id": "ex-ok",
                        "wire_account_kind": "chatgpt_account_id",
                        "wire_account_id": "acct-alpha",
                        "route": "openai",
                        "requested_model": f"openai/{public_model}",
                        "response_model": public_model,
                        "state": "completed",
                        "http_status": 200,
                        "stream_outcome": "normal_end",
                        "error_type": None,
                        "ended_at": 1_800_000_100.0,
                        "forwarded_at": 1_800_000_090.0,
                    },
                    {
                        "exchange_id": "ex-401",
                        "wire_account_kind": "chatgpt_account_id",
                        "wire_account_id": "acct-beta",
                        "route": "openai",
                        "requested_model": public_model,
                        "response_model": None,
                        "state": "completed",
                        "http_status": 401,
                        "stream_outcome": None,
                        "error_type": None,
                        "ended_at": 1_800_000_200.0,
                        "forwarded_at": 1_800_000_195.0,
                    },
                    {
                        "exchange_id": "ex-failed-typed",
                        "wire_account_kind": "chatgpt_account_id",
                        "wire_account_id": "acct-beta",
                        "route": "openai",
                        "requested_model": "not-a-catalog-model",
                        "response_model": None,
                        "state": "failed",
                        "http_status": None,
                        "stream_outcome": None,
                        "error_type": "upstream_timeout",
                        "ended_at": None,
                        "forwarded_at": 1_800_000_300.0,
                    },
                    {
                        "exchange_id": "ex-untyped-failed",
                        "wire_account_kind": "chatgpt_account_id",
                        "wire_account_id": "acct-beta",
                        "route": "openai",
                        "requested_model": public_model,
                        "response_model": None,
                        "state": "failed",
                        "http_status": None,
                        "stream_outcome": None,
                        "error_type": "unknown",
                        "ended_at": 1_800_000_350.0,
                        "forwarded_at": 1_800_000_340.0,
                    },
                    {
                        "exchange_id": "ex-ignored-claude",
                        "wire_account_kind": "anthropic_org_id",
                        "wire_account_id": "org-claude",
                        "route": "anthropic",
                        "requested_model": "claude-opus-4-7",
                        "response_model": "claude-opus-4-7",
                        "state": "completed",
                        "http_status": 200,
                        "stream_outcome": "normal_end",
                        "ended_at": 1_800_000_400.0,
                    },
                    {
                        "exchange_id": "ex-in-flight",
                        "wire_account_kind": "chatgpt_account_id",
                        "wire_account_id": "acct-alpha",
                        "route": "openai",
                        "requested_model": public_model,
                        "state": "forwarded",
                        "http_status": None,
                        "forwarded_at": 1_800_000_450.0,
                    },
                ],
            },
            by_account={
                "acct-gamma": [
                    {
                        "exchange_id": "ex-acct-429",
                        "wire_account_kind": "chatgpt_account_id",
                        "wire_account_id": "acct-gamma",
                        "route": "openai",
                        "requested_model": public_model,
                        "state": "completed",
                        "http_status": 429,
                        "stream_outcome": None,
                        "ended_at": 1_800_000_500.0,
                    }
                ]
            },
        )

        with db:
            receipt = login_mod.ingest_proxy_login_observations(
                db, room, sessions=["ses-1"], accounts=["acct-gamma"], until=1_800_000_600.0
            )
        assert receipt["rows"] == 5
        assert receipt["changed"] == 5

        rows = {
            r["call_id"]: dict(r)
            for r in db.execute("SELECT * FROM chatgpt_login_observations").fetchall()
        }
        assert set(rows) == {
            "proxy:ex-ok",
            "proxy:ex-401",
            "proxy:ex-failed-typed",
            "proxy:ex-untyped-failed",
            "proxy:ex-acct-429",
        }
        assert rows["proxy:ex-ok"]["credential_id"] == "acct-alpha"
        assert rows["proxy:ex-ok"]["category"] == "success"
        assert rows["proxy:ex-ok"]["model"] == public_model

        assert rows["proxy:ex-401"]["credential_id"] == "acct-beta"
        assert rows["proxy:ex-401"]["category"] == "http_401"
        assert rows["proxy:ex-401"]["model"] == public_model

        assert rows["proxy:ex-failed-typed"]["category"] == "upstream_timeout"
        assert rows["proxy:ex-failed-typed"]["model"] is None  # not in chatgpt_public_models()

        assert rows["proxy:ex-untyped-failed"]["category"] == login_mod.CATEGORY_NOT_KNOWN

        assert rows["proxy:ex-acct-429"]["credential_id"] == "acct-gamma"
        assert rows["proxy:ex-acct-429"]["category"] == "http_429"

        # BUILD_KEY advances in the committing transaction.
        assert store_mod.state_get(db, login_mod.BUILD_KEY) == pytest.approx(1_800_000_600.0)
    finally:
        db.close()


def test_prehttp_auth_failure_credential_not_known(tmp_path: Path) -> None:
    """OpenCode assistant/idle records with typed provider.auth and status=None record credential_id=None."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        public_model = sorted(login_mod.public_models())[0]
        messages = [
            {
                "id": "msg-auth-prehttp",
                "type": "assistant",
                "time": {"created": 1_800_001_000_000},
                "model": {"id": public_model},
                "error": {"type": "provider.auth", "status": None, "message": "refresh token invalid"},
            },
            {
                "id": "msg-idle-prehttp",
                "type": "idle",
                "outcome": "failed",
                "time": {"created": 1_800_001_050_000},
                "model": public_model,
                "error": {"type": "provider.auth", "status": None},
            },
            {
                # HTTP-level error (status != None) belongs to R11 proxy_exchanges, not unscoped auth.
                "id": "msg-auth-http-401",
                "type": "assistant",
                "time": {"created": 1_800_001_100_000},
                "model": {"id": public_model},
                "error": {"type": "provider.auth", "status": 401},
            },
            {
                # Non-auth error is ignored.
                "id": "msg-rate-limit",
                "type": "assistant",
                "time": {"created": 1_800_001_200_000},
                "model": {"id": public_model},
                "error": {"type": "provider.rate_limit", "status": None},
            },
        ]
        with db:
            changed = login_mod.record_unscoped_authorizations(db, messages)
        assert changed == 2

        rows = {
            r["call_id"]: dict(r)
            for r in db.execute("SELECT * FROM chatgpt_login_observations").fetchall()
        }
        assert set(rows) == {"opencode:msg-auth-prehttp", "opencode:msg-idle-prehttp"}
        for row in rows.values():
            assert row["credential_id"] is None
            assert row["category"] == login_mod.UNSCOPED_AUTH_CATEGORY
            assert row["model"] == public_model
    finally:
        db.close()


def test_no_sample_window_or_prose_category() -> None:
    """Deleted 5-second sampling window, prose regex classifier, and opencode.db SQL stay gone."""
    for removed in (
        "record_sampled_login_success",
        "_failure_category",
        "FAILURE_CATEGORIES",
        "CREDENTIAL_ID",
    ):
        assert not hasattr(login_mod, removed), f"legacy symbol {removed} must be deleted"
    source = inspect.getsource(login_mod)
    assert "opencode.db" not in source
    assert "sqlite3" not in source
    assert "5000" not in source
    # Untyped proxy errors must map to "not known", never prose regexes.
    assert login_mod._proxy_category(
        {"state": "failed", "error_type": None, "detail": "token expired unauthorized 401"}
    ) == login_mod.CATEGORY_NOT_KNOWN
