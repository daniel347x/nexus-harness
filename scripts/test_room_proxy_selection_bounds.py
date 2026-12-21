"""A34–A35: proxy consumers select typed candidates at Room before materializing exchanges."""
import pytest

from test_room_session_selection_bounds import session_world
from engine.proxy.schema import ensure as ensure_proxy
import usage_db_store
import usage_db_login
import usage_db_refusals
import chatgpt_accounts


@pytest.fixture
def proxy_world(session_world):
    room, _ = session_world
    ensure_proxy(room.store)
    with room.store.write("proxy") as tx:
        def insert(eid, kind, state, status=None):
            tx.execute("INSERT INTO proxy_exchanges(exchange_id, session_id, route, wire_account_id, "
                       "wire_account_kind, state, http_status, stream_outcome, error_type, forwarded_at, ended_at) "
                       "VALUES (?, 'selected', 'openai', 'account', ?, ?, ?, ?, ?, "
                       "'2026-01-01T00:00:00Z', ?)",
                       (eid, kind, state, status, "normal_end" if state == "completed" else None,
                        "unknown" if state == "failed" else None,
                        None if state == "forwarded" else "2026-01-01T00:00:01Z"))
        for n in range(5000):
            insert(f"noise-{n:05}", "opencode_credential_id" if n % 2 else "chatgpt_account_id",
                   "completed" if n % 2 else "forwarded", 200 if n % 2 else None)
        for n in range(205):
            insert(f"success-{n:03}", "chatgpt_account_id", "completed", 200)
        insert("failed", "chatgpt_account_id", "failed")
        insert("refusal", "opencode_credential_id", "completed", 429)
    return room


@pytest.mark.parametrize("consumer", ["refusals", "login_session", "login_account", "evidence", "evidence_no_failed"])
def test_proxy_consumer_selects_its_typed_population(proxy_world, monkeypatch, consumer):
    room = proxy_world
    if consumer == "evidence_no_failed":
        with room.store.write("proxy") as tx:
            tx.execute("DELETE FROM proxy_exchanges WHERE exchange_id = 'failed'")
    received, plans = [], []
    sql_read = room._sql_read

    def sql(statement, args=(), **kwargs):
        if "FROM proxy_exchanges INDEXED BY" in statement:
            plans.extend(row["detail"] for row in sql_read("EXPLAIN QUERY PLAN " + statement, args, **kwargs))
            rows = sql_read(statement, args, **kwargs)
            received.extend(dict(row) for row in rows)
            return rows
        return sql_read(statement, args, **kwargs)

    monkeypatch.setattr(room, "_sql_read", sql)
    if consumer.startswith("evidence"):
        status, reason, completed, failed = chatgpt_accounts._account_exchange_evidence(
            room, "account", expected_kind="chatgpt_account_id")
        assert status == "ok" and reason is None
        assert completed["exchange_id"] == "success-204"
        assert (failed["exchange_id"] if failed else None) == ("failed" if consumer == "evidence" else None)
        assert len(received) <= 4
        assert all(row["wire_account_kind"] == "chatgpt_account_id" for row in received)
    else:
        db = usage_db_store.connect(":memory:")
        try:
            if consumer == "refusals":
                result = usage_db_refusals._ingest_proxy_exchanges_refusals(db, room, ["selected"])
                assert result["events"] == 2
                assert {row["id"] for row in db.execute("SELECT id FROM refusals")} == {"proxy:failed", "proxy:refusal"}
                assert {row["exchange_id"] for row in received} == {"failed", "refusal"}
            else:
                result = usage_db_login.ingest_proxy_login_observations(
                    db, room, sessions=["selected"] if consumer == "login_session" else (),
                    accounts=["account"] if consumer == "login_account" else ())
                assert result["rows"] == result["changed"] == 206
                assert len(db.execute("SELECT call_id FROM chatgpt_login_observations").fetchall()) == 206
                assert all(row["wire_account_kind"] == "chatgpt_account_id" and row["state"] != "forwarded"
                           for row in received)
                assert len(received) <= 207
        finally:
            db.close()
    access = [plan for plan in plans if "proxy_exchanges " in plan]
    assert access and all("proxy_exchanges_account_idx" in plan or "proxy_exchanges_session_idx" in plan
                          for plan in access)
