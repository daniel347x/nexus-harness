"""The refusal log (usage_db_refusals): one row per refusal event in the usage ledger, loaded
incrementally from the proxy's request log, OpenCode's stored error parts and the Claude quota
guard's journal; kinds by the provider's own code, the fold of a refusal two sources saw, the
seat-failed derivation, and the report's cut by pool, kind and hour."""
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage_db_refusals as refusals  # noqa: E402
import oc_backend  # noqa: E402
from usage_db_report import refusals_cut, render, make_report  # noqa: E402
from usage_db_store import connect  # noqa: E402

T0 = time.time() - 3600.0


def line(exchange_id, at, route, status, session=None, coarse=None, code=None, retries=None, **extra):
    row = {"ts": time.strftime("%Y%m%dT%H%M%S000", time.localtime(at)), "observed_at_ms": int(at * 1000),
           "method": "POST", "path": "/x", "status": status, "route": route, "schema": 2,
           "exchange_id": exchange_id, "model": "m-1", "session": session, "proxy_attempt": 1 + len(retries or [])}
    if coarse:
        row[{"kimi": "kimi_429", "zai": "zai_429", "go": "go_refusal"}[route]] = coarse
    if code:
        row["refusal_code"] = code
    if retries:
        row["retries"] = retries
    row.update(extra)
    return row


class Classification(unittest.TestCase):
    def test_codes_decide(self):
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, "1308", "Usage limit reached for 5 hour"), "window_used_up")
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, "1313", "fair usage"), "risk_control")
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, "1302", None), "concurrency")
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, "1305", None), "capacity")
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, "1316", None), "window_used_up")
        self.assertEqual(refusals.classify_refusal("kimi-code-plan-global", 429, None, "You've reached your concurrent request limit"), "risk_control")
        self.assertEqual(refusals.classify_refusal("kimi-code-plan-global", 429, None, "We're receiving too many requests"), "concurrency")
        self.assertEqual(refusals.classify_refusal("kimi-code-plan-global", 429, None, "The engine is currently overloaded"), "capacity")
        self.assertEqual(refusals.classify_refusal("opencode-go", 400, "cell_at_capacity", "the cell is at capacity; retry shortly"), "capacity")
        self.assertEqual(refusals.classify_refusal("opencode-go", 400, "GoUsageLimitError", "Subscription quota exceeded"), "window_used_up")
        self.assertEqual(refusals.classify_refusal("xai", 402, None, "quota exceeded"), "window_used_up")
        self.assertEqual(refusals.classify_refusal("openai", 429, "subscription_sharing_usage_limit_exceeded", None), "window_used_up")
        self.assertEqual(refusals.classify_refusal("openai", 200, "cyber_policy", "flagged for risk"), "risk_control")
        self.assertEqual(refusals.classify_refusal("anthropic", 429, None, "rate_limit_error"), "concurrency")

    def test_unknowns_are_other_and_statuses_fall_back(self):
        # A z.ai code the CAST does not classify (no balance, wrong plan) is other, not a guess.
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, "1113", "Insufficient balance"), "other")
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, "1311", None), "other")
        # The proxy's coarse kind decides when the code was lost; the status decides when nothing else did.
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, None, None, "account_limit"), "window_used_up")
        self.assertEqual(refusals.classify_refusal("zai-coding-plan", 429, None, None, "transient"), "concurrency")
        self.assertEqual(refusals.classify_refusal("openrouter", 401, None, None), "auth")
        self.assertEqual(refusals.classify_refusal("openrouter", 402, None, None), "window_used_up")
        self.assertEqual(refusals.classify_refusal("openrouter", 429, None, None), "concurrency")
        self.assertEqual(refusals.classify_refusal("openrouter", 500, None, "boom"), "other")

    def test_error_part_filter(self):
        # Transport, aborts, invalid requests and plain 5xx are not refusals; statuses and markers are.
        self.assertFalse(refusals.is_refusal_error("provider.transport", 200, "ECONNRESET"))
        self.assertFalse(refusals.is_refusal_error("aborted", None, "Step interrupted"))
        self.assertFalse(refusals.is_refusal_error("provider.invalid-request", 400, "string too long"))
        self.assertFalse(refusals.is_refusal_error("provider.invalid-request", 400, '{"code":"1261","message":"Prompt exceeds max length"}'))
        self.assertFalse(refusals.is_refusal_error("provider.internal", 500, '{"error":"boom"}'))
        self.assertTrue(refusals.is_refusal_error("provider.quota", 429, '{"code":"1308"}'))
        self.assertTrue(refusals.is_refusal_error("provider.invalid-request", 200, '{"error":{"code":"cyber_policy"}}'))
        self.assertTrue(refusals.is_refusal_error("provider.invalid-request", 400, "the cell is at capacity"))

    def test_provider_code_extraction(self):
        self.assertEqual(refusals.provider_code_of('{"error":{"code":"1308","message":"x"}}'), "1308")
        self.assertEqual(refusals.provider_code_of('{"error":{"code":1113,"message":"x"}}'), "1113")
        self.assertEqual(refusals.provider_code_of('Upstream request failed: [prefill_cap_refused] at capacity'), "prefill_cap_refused")
        self.assertEqual(refusals.provider_code_of('{"type":"GoUsageLimitError","message":"x"}'), "GoUsageLimitError")
        self.assertIsNone(refusals.provider_code_of('{"error":{"message":"plain"}}'))


class ProxyLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = connect(root / "ledger.sqlite")
        self.log = root / "requests.jsonl"

    def test_refusals_recovered_and_passed(self):
        rows = [
            line("ex-stop", T0, "zai", 429, session="ses_a", coarse="account_limit", code="1313"),            # stop sign passed
            line("ex-transient", T0 + 60, "zai", 200, session="ses_a", coarse="transient", code="1302",
                 retries=[{"status": 429, "error": None, "wait_s": 5.0, "proxy_attempt": 1}]),                # recovered
            line("ex-ok", T0 + 120, "openai", 200, session="ses_a"),                                          # not a refusal
            line("ex-auth", T0 + 180, "kimi", 401, session="ses_b"),                                          # status refusal
        ]
        self.log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        receipt = refusals.ingest_proxy_log(self.db, self.log, T0 - 600, T0 + 600)
        self.assertEqual(receipt["events"], 3)
        table = {r["id"]: dict(r) for r in self.db.execute("SELECT * FROM refusals")}
        self.assertEqual(table["proxy:ex-stop"]["kind"], "risk_control")
        self.assertEqual(table["proxy:ex-stop"]["account"], "main")
        self.assertEqual(table["proxy:ex-stop"]["http_status"], 429)
        self.assertEqual(table["proxy:ex-transient"]["retried"], 1)
        self.assertEqual(table["proxy:ex-transient"]["retry_wait_s"], 5.0)
        self.assertEqual(table["proxy:ex-transient"]["kind"], "concurrency")
        self.assertEqual(table["proxy:ex-auth"]["kind"], "auth")
        self.assertNotIn("proxy:ex-ok", table)

    def test_cursor_rotation_and_idempotence(self):
        self.log.write_text(json.dumps(line("ex-1", T0, "zai", 429, session="ses_a", coarse="account_limit", code="1308")) + "\n", encoding="utf-8")
        refusals.ingest_proxy_log(self.db, self.log, T0 - 600, T0 + 600)
        # Rotation renames what we read into the .1 slot and a new refusal lands in a new file.
        self.log.replace(self.log.with_suffix(".jsonl.1"))
        self.log.write_text(json.dumps(line("ex-2", T0 + 60, "go", 429, session="ses_a", coarse="account_limit", code="GoUsageLimitError")) + "\n", encoding="utf-8")
        refusals.ingest_proxy_log(self.db, self.log, T0 - 600, T0 + 600)
        ids = {r["id"] for r in self.db.execute("SELECT id FROM refusals")}
        self.assertEqual(ids, {"proxy:ex-1", "proxy:ex-2"})
        # A re-read of both files adds nothing.
        refusals.ingest_proxy_log(self.db, self.log, T0 - 600, T0 + 600)
        self.assertEqual(self.db.execute("SELECT count(*) FROM refusals").fetchone()[0], 2)

    def test_since_bounds_what_is_staged(self):
        self.log.write_text("".join(json.dumps(r) + "\n" for r in (
            line("ex-old", T0 - 3600, "zai", 429, session="ses_a", coarse="account_limit", code="1308"),
            line("ex-new", T0, "zai", 429, session="ses_a", coarse="account_limit", code="1310"))), encoding="utf-8")
        refusals.ingest_proxy_log(self.db, self.log, T0 - 600, T0 + 600)
        self.assertEqual([r["id"] for r in self.db.execute("SELECT id FROM refusals")], ["proxy:ex-new"])


class ErrorParts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = connect(root / "ledger.sqlite")
        self.src = root / "oc.sqlite"
        sdb = sqlite3.connect(self.src)
        sdb.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, seq INTEGER, time_created INTEGER,"
                    " time_updated INTEGER, type TEXT, data TEXT)")
        sdb.execute("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)", (
            "msg_refusal", "ses_a", 3, int((T0 + 0.4) * 1000), int((T0 + 0.4) * 1000), "assistant", json.dumps({
                "model": {"providerID": "zai-coding-plan", "id": "glm-5.3"}, "finish": "error",
                "error": {"type": "provider.quota", "status": 429, "message": "Usage limit reached for 5 hour",
                          "response": {"body": '{"error":{"code":"1308","message":"Usage limit reached for 5 hour"}}'}}})))
        sdb.execute("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)", (
            "msg_bug", "ses_a", 4, int((T0 + 30) * 1000), int((T0 + 30) * 1000), "assistant", json.dumps({
                "model": {"providerID": "openai", "id": "gpt-6.1-sol"}, "finish": "error",
                "error": {"type": "provider.invalid-request", "status": 400, "message": "string too long"}})))
        sdb.execute("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)", (
            "msg_reset", "ses_a", 5, int((T0 + 60) * 1000), int((T0 + 60) * 1000), "assistant", json.dumps({
                "model": {"providerID": "openai", "id": "gpt-6.1-sol"}, "finish": "error",
                "error": {"type": "provider.transport", "status": 200, "message": "ECONNRESET"}})))
        sdb.commit()
        sdb.close()

    def test_only_refusals_land_with_their_code(self):
        receipt = refusals.ingest_error_parts(self.db, self.src, T0 - 600, T0 + 600)
        self.assertEqual(receipt["events"], 1)
        row = dict(self.db.execute("SELECT * FROM refusals").fetchone())
        self.assertEqual(row["id"], "opencode:msg_refusal")
        self.assertEqual(row["provider_code"], "1308")
        self.assertEqual(row["kind"], "window_used_up")
        self.assertEqual(row["account"], "main")
        self.assertEqual(row["route"], "zai")

    def test_folds_into_the_proxy_row(self):
        proxy = Path(self.tmp.name) / "requests.jsonl"
        proxy.write_text(json.dumps(line("ex-fold", T0, "zai", 429, session="ses_a", coarse="account_limit")) + "\n", encoding="utf-8")
        refusals.ingest_proxy_log(self.db, proxy, T0 - 600, T0 + 600)
        receipt = refusals.ingest_error_parts(self.db, self.src, T0 - 600, T0 + 600)
        self.assertEqual(receipt["folded_into_proxy"], 1)
        rows = [dict(r) for r in self.db.execute("SELECT * FROM refusals")]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "proxy:ex-fold")
        self.assertEqual(rows[0]["provider_code"], "1308")
        self.assertEqual(rows[0]["kind"], "window_used_up")
        self.assertEqual(rows[0]["source"], "proxy+opencode")
        self.assertIn("Usage limit reached", rows[0]["detail"])

    def test_xai_statusless_spending_limit_reingests_after_rules_change(self):
        from usage_db_store import state_put
        sdb = sqlite3.connect(self.src)
        body = json.dumps({
            "error": {
                "message": "gRPC error: You have run out of credits or need a Grok subscription.",
                "type": "api_error",
                "code": "personal-team-blocked:spending-limit",
            }
        })
        sdb.execute("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)", (
            "msg_xai_limit", "ses_xai", 1, int((T0 + 10) * 1000), int((T0 + 10) * 1000), "assistant", json.dumps({
                "model": {"providerID": "xai", "id": "grok-4.7"}, "finish": "error",
                "error": {"type": "provider.internal", "message": "personal-team-blocked:spending-limit: gRPC error",
                          "response": {"body": body}}})))
        sdb.commit()
        sdb.close()
        # Simulate a cursor that already scanned past T0+10 under older rules (no rules fingerprint).
        state_put(self.db, "refusals-errors:" + str(self.src), {"since": T0 - 86400, "until": T0 + 3600})
        receipt = refusals.ingest_error_parts(self.db, self.src, T0 - 600, T0 + 3600)
        self.assertEqual(receipt["events"], 2)
        xai = dict(self.db.execute("SELECT * FROM refusals WHERE id='opencode:msg_xai_limit'").fetchone())
        self.assertEqual(xai["provider"], "xai")
        self.assertIsNone(xai["http_status"])
        self.assertEqual(xai["provider_code"], "personal-team-blocked:spending-limit")
        self.assertEqual(xai["kind"], "window_used_up")
        self.assertEqual(xai["model"], "grok-4.7")
        # Re-running with the same rules fingerprint stays incremental and idempotent.
        receipt2 = refusals.ingest_error_parts(self.db, self.src, T0 - 600, T0 + 3600)
        self.assertEqual(receipt2.get("events", 0), 0)
        # Re-scanning an earlier window after a narrow post-upgrade timer build still backfills.
        state_put(self.db, "refusals-errors:" + str(self.src), {
            "since": T0 + 1000, "until": T0 + 3600,
            "rules": refusals.provider_table.refusal_rules_fingerprint(),
        })
        self.db.execute("DELETE FROM refusals WHERE id='opencode:msg_xai_limit'")
        receipt3 = refusals.ingest_error_parts(self.db, self.src, T0 - 600, T0 + 3600)
        self.assertEqual(receipt3["events"], 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM refusals WHERE provider='xai' AND kind='window_used_up'").fetchone()[0], 1)


class GuardJournal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = connect(root / "ledger.sqlite")
        self.journal = root / "seat-refusals.jsonl"

    def test_quota_and_seat_cap_rows(self):
        entries = [
            {"ts": T0, "kind": "claude_guard", "reason": "quota", "detail": "Max quota high: 97%",
             "account": "personal", "role": "worker", "follow_up": False},
            {"ts": T0 + 30, "kind": "claude_guard", "reason": "seat_cap", "detail": "Claude seat cap: 5 busy",
             "account": "personal", "role": "helper", "busy_seats": 5},
        ]
        self.journal.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
        receipt = refusals.ingest_guard_journal(self.db, self.journal, T0 - 600, T0 + 600)
        self.assertEqual(receipt["events"], 2)
        rows = [dict(r) for r in self.db.execute("SELECT * FROM refusals ORDER BY timestamp")]
        self.assertEqual([r["reason"] for r in rows], ["quota", "seat_cap"])
        for row in rows:
            self.assertEqual(row["kind"], "claude_guard")
            self.assertEqual(row["provider"], "anthropic")
            self.assertIsNone(row["session_id"])
        # The cursor: a second pass adds nothing; an appended line lands.
        refusals.ingest_guard_journal(self.db, self.journal, T0 - 600, T0 + 600)
        with self.journal.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"ts": T0 + 90, "kind": "claude_guard", "reason": "quota", "detail": "again",
                                     "account": "personal"}) + "\n")
        refusals.ingest_guard_journal(self.db, self.journal, T0 - 600, T0 + 600)
        self.assertEqual(self.db.execute("SELECT count(*) FROM refusals").fetchone()[0], 3)

    def test_missing_journal_is_a_status(self):
        receipt = refusals.ingest_guard_journal(self.db, self.journal, T0 - 600, T0 + 600)
        self.assertIn("status", receipt)

    def test_guard_writer_appends_and_never_raises(self):
        import os
        journal = Path(self.tmp.name) / "j" / "seat-refusals.jsonl"
        old = oc_backend.GUARD_JOURNAL
        oc_backend.GUARD_JOURNAL = journal
        pytest_mark = os.environ.pop("PYTEST_CURRENT_TEST", None)   # the writer skips the suite's runs; this test is about the writer
        try:
            oc_backend.journal_guard_refusal("quota", "Max quota high: 97%", role="worker", account={"label": "personal"})
            oc_backend.journal_guard_refusal("seat_cap", "cap", role="helper", busy_seats=5)
            rows = [json.loads(l) for l in journal.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([r["reason"] for r in rows], ["quota", "seat_cap"])
            self.assertEqual(rows[0]["account"], "personal")
            self.assertEqual(rows[1]["busy_seats"], 5)
            # A failed write must not mask the refusal: the function returns quietly.
            oc_backend.GUARD_JOURNAL = Path(self.tmp.name) / "gone" / "locked.jsonl"
            oc_backend.journal_guard_refusal("quota", "x")
        finally:
            if pytest_mark is not None:
                os.environ["PYTEST_CURRENT_TEST"] = pytest_mark
            oc_backend.GUARD_JOURNAL = old


class Ledger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = connect(root / "ledger.sqlite")
        self.proxy = root / "requests.jsonl"
        self.journal = root / "seat-refusals.jsonl"
        self.src = root / "oc.sqlite"

    def _sources(self):
        self.proxy.write_text("".join(json.dumps(r) + "\n" for r in (
            line("ex-end", T0, "zai", 429, session="ses_a", coarse="account_limit", code="1308"),
            line("ex-alive", T0 + 30, "zai", 429, session="ses_b", coarse="account_limit", code="1308"))), encoding="utf-8")
        self.journal.write_text(json.dumps({"ts": T0 + 60, "kind": "claude_guard", "reason": "quota", "detail": "97%",
                                            "account": "personal"}) + "\n", encoding="utf-8")
        sdb = sqlite3.connect(self.src)
        sdb.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, seq INTEGER, time_created INTEGER,"
                    " time_updated INTEGER, type TEXT, data TEXT)")
        sdb.commit()
        sdb.close()

    def test_full_pass_seat_failed_and_idempotence(self):
        self._sources()
        # ses_a dies at the refusal; ses_b calls again later.
        for cid, sid, at in (("c1", "ses_a", T0), ("c2", "ses_b", T0 + 30), ("c3", "ses_b", T0 + 600)):
            self.db.execute("INSERT INTO calls (id, session_id, timestamp, source) VALUES (?,?,?, 'opencode')", (cid, sid, at))
        receipt = refusals.ingest_refusals(self.db, self.proxy, self.journal, self.src, T0 - 600, T0 + 700)
        self.assertEqual(receipt["total"], 3)
        table = {r["id"]: dict(r) for r in self.db.execute("SELECT * FROM refusals")}
        self.assertEqual(table["proxy:ex-end"]["seat_failed"], 1)
        self.assertEqual(table["proxy:ex-alive"]["seat_failed"], 0)
        self.assertIsNone(table[[k for k in table if k.startswith("guard:")][0]]["seat_failed"])
        before = {r["id"]: dict(r) for r in self.db.execute("SELECT * FROM refusals")}
        refusals.ingest_refusals(self.db, self.proxy, self.journal, self.src, T0 - 600, T0 + 700)
        after = {r["id"]: dict(r) for r in self.db.execute("SELECT * FROM refusals")}
        self.assertEqual(before, after)

    def test_report_cut_and_render(self):
        self.test_full_pass_seat_failed_and_idempotence()
        cut = refusals_cut(self.db, T0 - 600, T0 + 700)
        self.assertEqual(cut["total"], 3)
        pools = {(r["provider"], r["account"]): r for r in cut["by_pool"]}
        self.assertEqual(pools[("zai-coding-plan", "main")]["refusals"], 2)
        self.assertEqual(pools[("zai-coding-plan", "main")]["seat_failed"], 1)
        self.assertEqual(pools[("anthropic", "personal")]["by_kind"], {"claude_guard": 1})
        self.assertEqual(cut["by_kind"], {"claude_guard": 1, "window_used_up": 2})
        self.assertTrue(cut["by_hour"])
        report = make_report(self.db, T0 - 600, T0 + 700, hours=168)
        self.assertEqual(report["refusals"]["total"], 3)
        text = render(report, detail=False)
        self.assertIn("## Refusals", text)
        self.assertIn("zai-coding-plan / main", text)

    def test_missing_sources_are_statuses(self):
        receipt = refusals.ingest_refusals(self.db, self.tmp.name + "/nope.jsonl", self.tmp.name + "/nope2.jsonl",
                                           self.tmp.name + "/nope.sqlite", T0 - 600, T0 + 600)
        self.assertIn("status", receipt["proxy"])
        self.assertIn("status", receipt["guard"])
        self.assertIn("status", receipt["opencode_errors"])


if __name__ == "__main__":
    unittest.main()
