"""The refusal ledger (usage_db_refusals): classification and first-class F4 Room.refusals + R11 proxy_exchanges ingest."""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage_db_refusals as refusals  # noqa: E402
from usage_db_report import refusals_cut  # noqa: E402
from usage_db_store import connect, state_get  # noqa: E402

T0 = 1_795_000_000.0
AT = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(T0))


class Room:
    """A strict Room double: F4 refusals keyset pages and R11 proxy_exchanges, in Room._answer shape."""

    def __init__(self, refusal_rows=None, proxies=None, *, refusals_error=None, proxy_error=None, limit_reply=None):
        self.refusal_rows = list(refusal_rows or [])
        self.proxies = dict(proxies or {})
        self.refusals_error = refusals_error
        self.proxy_error = proxy_error
        self.limit_reply = limit_reply
        self.calls = []

    def refusals(self, since_id=0, limit=200):
        self.calls.append(("refusals", since_id, limit))
        if self.limit_reply is not None:
            return self.limit_reply
        if self.refusals_error:
            code, message = self.refusals_error
            return {"ok": False, "code": code, "message": message, "as_of": T0, "data": None, "items": None,
                    "has_more": False, "next_cursor": None, "error": {"code": code, "message": message}}
        pending = [row for row in self.refusal_rows if int(row["id"]) > int(since_id)]
        page, more = pending[:limit], len(pending) > limit
        cursor = f"id:{page[-1]['id']}" if page else None
        return {"ok": True, "as_of": T0, "items": page, "has_more": more, "next_cursor": cursor,
                "data": {"count": len(page), "items": page}, "error": None}

    def proxy_exchanges(self, session_id, *, wire_account_kind=None, states=None, refusal_statuses=None, tx=None):
        del tx
        self.calls.append(("proxy_exchanges", session_id))
        if self.proxy_error:
            code, message = self.proxy_error
            return {"ok": False, "code": code, "message": message, "as_of": T0, "data": None, "items": None,
                    "has_more": False, "next_cursor": None, "error": {"code": code, "message": message}}
        items = list(self.proxies.get(session_id, []))
        if wire_account_kind is not None:
            items = [row for row in items if row.get("wire_account_kind") == wire_account_kind]
        if states is not None:
            wanted_states = set(states)
            items = [row for row in items if row.get("state") in wanted_states]
        if refusal_statuses is not None:
            statuses = set(refusal_statuses)
            items = [
                row for row in items
                if (row.get("http_status") is not None and row.get("http_status") in statuses)
                or row.get("state") == "failed"
            ]
        return {"ok": True, "as_of": T0, "items": items, "has_more": False, "next_cursor": None,
                "data": {"count": len(items), "items": items}, "error": None}


class Unavailable:
    pass


def room_refusal(ident, *, at=AT, code="1308", act="start_refused", provider="zai-coding-plan",
                 session="ses_a", model="glm-5.3", login="main", detail="Usage limit reached"):
    return {"id": ident, "at": at, "provider": provider, "code": code, "act": act,
            "detail": detail, "session": session, "model": model, "login": login}


def proxy_row(exchange_id, *, status=429, route="zai", state="completed", ended_at=AT,
              error_type=None, stream_outcome=None, wire_account_id=None, response_model=None,
              requested_model="glm-5.3", session_id=None):
    return {"exchange_id": exchange_id, "http_status": status, "route": route, "state": state,
            "ended_at": ended_at, "forwarded_at": ended_at, "error_type": error_type,
            "stream_outcome": stream_outcome, "wire_account_id": wire_account_id,
            "response_model": response_model, "requested_model": requested_model,
            "session_id": session_id}


class Classification(unittest.TestCase):
    def test_codes_decide(self):
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, "1308", "Usage limit reached for 5 hour"), "window_used_up")
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, "1313", "fair usage"), "risk_control")
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, "1302", None), "concurrency")
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, "1305", None), "capacity")
        self.assertEqual(refusals.classify_refusal("kimi-code-plan-global", 429, None, "You've reached your concurrent request limit"), "risk_control")
        self.assertEqual(refusals.classify_refusal("kimi-code-plan-global", 429, None, "The engine is currently overloaded"), "capacity")
        self.assertEqual(refusals.classify_refusal("opencode-go", 400, "cell_at_capacity", "the cell is at capacity; retry shortly"), "capacity")
        self.assertEqual(refusals.classify_refusal("opencode-go", 400, "GoUsageLimitError", "Subscription quota exceeded"), "window_used_up")
        self.assertEqual(refusals.classify_refusal("xai", 402, None, "quota exceeded"), "window_used_up")
        self.assertEqual(refusals.classify_refusal("openai", 429, "subscription_sharing_usage_limit_exceeded", None), "window_used_up")
        self.assertEqual(refusals.classify_refusal("openai", 200, "cyber_policy", "flagged for risk"), "risk_control")
        self.assertEqual(refusals.classify_refusal("anthropic", 429, None, "rate_limit_error"), "concurrency")

    def test_unknowns_are_other_and_statuses_fall_back(self):
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, "1113", "Insufficient balance"), "other")
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, None, None, "account_limit"), "window_used_up")
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, None, None, "transient"), "concurrency")
        self.assertEqual(refusals.classify_refusal("openrouter", 401, None, None), "auth")
        self.assertEqual(refusals.classify_refusal("openrouter", 402, None, None), "window_used_up")
        self.assertEqual(refusals.classify_refusal("openrouter", 500, None, "boom"), "other")

    def test_error_part_filter_and_provider_code(self):
        self.assertFalse(refusals.is_refusal_error("provider.transport", 200, "ECONNRESET"))
        self.assertFalse(refusals.is_refusal_error("aborted", None, "Step interrupted"))
        self.assertFalse(refusals.is_refusal_error("provider.invalid-request", 400, "string too long"))
        self.assertTrue(refusals.is_refusal_error("provider.quota", 429, '{"code":"1308"}'))
        self.assertTrue(refusals.is_refusal_error("provider.invalid-request", 200, '{"error":{"code":"cyber_policy"}}'))
        self.assertEqual(refusals.provider_code_of('{"error":{"code":"1308","message":"x"}}'), "1308")
        self.assertEqual(refusals.provider_code_of('{"type":"GoUsageLimitError","message":"x"}'), "GoUsageLimitError")
        self.assertIsNone(refusals.provider_code_of('{"error":{"message":"plain"}}'))


class RoomRefusals(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.db = connect(Path(self.tmp.name) / "ledger.sqlite")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_keyset_pages_land_once_and_advance_the_cursor(self):
        room = Room([room_refusal(1), room_refusal(2, code="1313", provider="kimi-code-plan-global")])
        receipt = refusals.ingest_refusals(self.db, room, limit=1)
        self.assertEqual((receipt["room"]["events"], receipt["room"]["pages"]), (2, 2))
        rows = {r["id"]: dict(r) for r in self.db.execute("SELECT * FROM refusals ORDER BY id")}
        self.assertEqual(set(rows), {"room:1", "room:2"})
        self.assertEqual((rows["room:1"]["kind"], rows["room:1"]["source"]), ("1308", "room_refusals"))
        self.assertEqual((rows["room:1"]["account"], rows["room:1"]["session_id"]), ("main", "ses_a"))
        self.assertEqual(rows["room:2"]["provider"], "kimi-code-plan-global")
        self.assertEqual(state_get(self.db, "refusals:last_id"), 2)
        again = refusals.ingest_refusals(self.db, room, limit=1)
        self.assertEqual(again["room"]["events"], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM refusals").fetchone()[0], 2)

    def test_a_refusal_without_a_usable_clock_is_skipped(self):
        receipt = refusals.ingest_refusals(self.db, Room([room_refusal(1, at="not a time")]))
        self.assertEqual(receipt["room"]["events"], 0)
        self.assertIsNone(state_get(self.db, "refusals:last_id"))

    def test_an_absent_program_is_empty_and_a_real_room_error_raises(self):
        receipt = refusals.ingest_refusals(self.db, Room(refusals_error=("not_found", "no refusals coverage")))
        self.assertEqual(receipt["room"]["events"], 0)
        with self.assertRaises(RuntimeError):
            refusals.ingest_refusals(self.db, Room(refusals_error=("boom", "fixture failure")))
        with self.assertRaises(RuntimeError):
            refusals.ingest_refusals(self.db, Room(limit_reply={"ok": True, "items": "not-a-list",
                                                               "has_more": False, "next_cursor": None}))


class ProxyExchanges(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.db = connect(Path(self.tmp.name) / "ledger.sqlite")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_only_refusal_statuses_and_failed_streams_land(self):
        room = Room(proxies={"ses_a": [
            proxy_row("ex-429", status=429, route="zai", error_type="rate_limit_error"),
            proxy_row("ex-402", status=402, route="openrouter"),
            proxy_row("ex-503", status=503, route="openai"),
            proxy_row("ex-failed", status=200, route="kimi", state="failed", stream_outcome="stream_reset"),
            proxy_row("ex-ok", status=200, route="openai"),
        ]})
        receipt = refusals.ingest_refusals(self.db, room, sessions=("ses_a",))
        self.assertEqual(receipt["proxy"]["events"], 4)
        rows = {r["id"]: dict(r) for r in self.db.execute("SELECT * FROM refusals ORDER BY id")}
        self.assertEqual(set(rows), {"proxy:ex-429", "proxy:ex-402", "proxy:ex-503", "proxy:ex-failed"})
        self.assertEqual(rows["proxy:ex-429"]["provider"], refusals.ROUTE_PROVIDER["zai"])
        self.assertEqual((rows["proxy:ex-429"]["http_status"], rows["proxy:ex-429"]["source"]),
                         (429, "proxy_exchanges"))
        self.assertEqual(rows["proxy:ex-402"]["kind"], "window_used_up")
        self.assertEqual(rows["proxy:ex-503"]["kind"], "http_503")
        self.assertEqual(rows["proxy:ex-failed"]["kind"], "failed")
        self.assertEqual(rows["proxy:ex-failed"]["reason"], "stream_reset")
        self.assertIn("ses_a", rows["proxy:ex-429"]["session_id"])
        self.assertIn("status=429", rows["proxy:ex-429"]["detail"])

    def test_proxy_account_and_model_are_the_declared_wire_fields(self):
        room = Room(proxies={"ses_b": [proxy_row("ex-wire", status=429, route="openai",
                                                 wire_account_id="acct-1", response_model="gpt-6.1-sol")]})
        refusals.ingest_refusals(self.db, room, sessions=("ses_b",))
        row = dict(self.db.execute("SELECT * FROM refusals").fetchone())
        self.assertEqual((row["account"], row["model"]), ("acct-1", "gpt-6.1-sol"))

    def test_proxy_exchanges_errors_and_missing_rooms_are_statuses(self):
        with self.assertRaises(RuntimeError):
            refusals.ingest_refusals(self.db, Room(proxy_error=("boom", "fixture")), sessions=("ses_a",))
        missing = refusals.ingest_refusals(self.db, None)
        self.assertIn("status", missing["room"])
        self.assertIn("status", missing["proxy"])
        bare = refusals.ingest_refusals(self.db, Unavailable(), sessions=("ses_a",))
        self.assertIn("status", bare["room"])
        self.assertIn("status", bare["proxy"])


class Cut(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.db = connect(Path(self.tmp.name) / "ledger.sqlite")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_until_mark_and_the_report_cut(self):
        room = Room([room_refusal(1)], proxies={"ses_a": [proxy_row("ex-1", status=429, route="zai",
                                                               wire_account_id="main")]})
        receipt = refusals.ingest_refusals(self.db, room, sessions=("ses_a",), until=T0)
        self.assertEqual(receipt["events"], 2)
        self.assertEqual(state_get(self.db, "refusals:until"), T0)
        cut = refusals_cut(self.db, T0 - 600, T0 + 600)
        self.assertEqual(cut["total"], 2)
        pools = {(r["provider"], r["account"]): r for r in cut["by_pool"]}
        self.assertEqual(pools[("zai-coding-plan", "main")]["refusals"], 2)
        self.assertTrue(cut["by_hour"])


if __name__ == "__main__":
    unittest.main()
