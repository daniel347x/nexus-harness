"""Offline evidence from the real ledger build and bounded account status reader."""
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest

import chatgpt_accounts as accounts
import oc_chatgpt_accounts as cli
import oc_client
import oc_claude_usage
import oc_usage_db
import usage_db_claude
import usage_db_phases
import usage_db_quota
import usage_db_turns
from test_chatgpt_readiness import Native
from test_usage_db_billing import T0, message, record
from test_usage_db_refusals import line
from usage_db_store import connect

MODEL = "gpt-6.2-sol"


class EvidenceRig:
    def __init__(self, root, monkeypatch):
        self.args = SimpleNamespace(program=None, host_db=root / "host.sqlite", projects_root=root / "projects",
                                    opencode_db=root / "opencode.sqlite", tap=root / "tap.jsonl",
                                    billing=root / "billing", proxy_log=root / "proxy.jsonl",
                                    guard_journal=root / "guard.jsonl")
        self.args.billing.mkdir()
        self.ledger = root / "ledger.sqlite"
        self.registry = root / "accounts.json"
        self.native = Native()
        self.reads = []
        self.meter_samples = 0
        self.configure("cred_personal")
        monkeypatch.setenv(accounts.REGISTRY_ENV, str(self.registry))
        monkeypatch.setenv("OC_USAGE_DB", str(self.ledger))
        monkeypatch.setenv("OC_SUBSCRIPTIONS", str(root / "missing-subscriptions.json"))
        monkeypatch.setattr(oc_client, "oc_raw", self.forbidden)
        monkeypatch.setattr(oc_client, "oc_call", self.native.call)
        monkeypatch.setattr(oc_claude_usage, "read_host", lambda path, *, since: [])
        monkeypatch.setattr(usage_db_claude, "ingest_claude", lambda *a: {})
        monkeypatch.setattr(oc_usage_db, "classify_sessions", lambda *a: {})
        monkeypatch.setattr(usage_db_turns, "ingest_turns", lambda *a: {})
        monkeypatch.setattr(usage_db_turns, "reclass", lambda **kw: 0)
        monkeypatch.setattr(usage_db_phases, "stamp_phases", lambda *a: {})
        monkeypatch.setattr(usage_db_quota, "import_history", lambda *a: {})
        monkeypatch.setattr(usage_db_quota, "sample", self.fake_meter)
        monkeypatch.setattr(oc_usage_db, "seed_prices", lambda *a: None)
        monkeypatch.setattr(oc_usage_db, "price_calls", lambda *a: None)
        with closing(sqlite3.connect(self.args.opencode_db)) as source:
            source.execute("""CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, seq INTEGER,
                           time_created INTEGER, time_updated INTEGER, type TEXT, data TEXT)""")
            source.execute("CREATE INDEX messages_by_time ON session_message(time_created)")

    @staticmethod
    def forbidden(*a, **kw):
        pytest.fail("uninjected native transport")

    def fake_meter(self, db):
        self.meter_samples += 1
        return {"fixture": "No quota request"}

    def configure(self, personal_id):
        self.registry.write_text(json.dumps({
            "personal": {"codex_home": str(self.registry.parent / "personal-codex"),
                         "opencode_credential_id": personal_id},
            "work": {"codex_home": str(self.registry.parent / "work-codex"),
                     "opencode_credential_id": "cred_work"},
        }))

    def event(self, mid, start, *, session="ses_synthetic", finish=None, error=None, end=None, model=MODEL):
        at = T0 + start
        data = message(at, "openai")
        data["model"]["id"] = model
        if finish == "idle":
            data = {"outcome": "failed", "error": error, "time": {"created": at}}
        else:
            data["time"]["completed"] = T0 + (end if end is not None else start + 1000)
            if error is not None:
                data.update(error=error, finish="error", tokens=None)
            elif finish == "pending":
                data.update(finish=None, tokens=None)
                data["time"].pop("completed")
            elif finish:
                data["finish"] = finish
        with closing(sqlite3.connect(self.args.opencode_db)) as source, source:
            source.execute("INSERT OR REPLACE INTO session_message VALUES (?,?,?,?,?,?,?)",
                           (mid, session, start, at, at, "idle" if finish == "idle" else "assistant", json.dumps(data)))

    def hook(self, offset, account, *, session="ses_synthetic", model=MODEL, **kw):
        at = T0 + offset
        day = datetime.fromtimestamp(at / 1000, timezone.utc).date()
        facts = dict(credential_id="cred_" + account, model=f"openai/{model}#high", method="oauth", pid=14)
        with (self.args.billing / f"{day}.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record(at, "openai", session=session, **(facts | kw))) + "\n")

    def build(self, *, since=-60, until=30):
        with closing(connect(self.ledger)) as ledger:
            return oc_usage_db.build(ledger, self.args, T0 / 1000 + since, T0 / 1000 + until)

    def status(self, *, seconds=60, get=None):
        return accounts.login_evidence(self.registry, get=get or self.get, db_path=self.ledger, now=T0 / 1000 + seconds)

    def get(self, route, timeout):
        assert route == "/api/integration"
        self.reads.append((route, timeout))
        return self.native.call("GET", route, timeout=timeout)


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    return EvidenceRig(tmp_path, monkeypatch)


def rows(payload):
    return {r["label"]: r for r in payload["accounts"]}


def test_build_and_status_give_qualified_success_only_for_the_sampled_row(evidence, capsys):
    evidence.event("msg_work", 1000, end=2200)
    evidence.hook(990, "work")
    evidence.event("msg_unsampled", 5000)
    receipt = evidence.build()
    assert receipt["quota"] == {"fixture": "No quota request"}
    assert cli.main(["status", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["proof"]["probed"] is False and output["proof"]["answer"] is None
    assert "login not probed" in output["detail"]
    assert "login_evidence" in output
    evidence_payload = evidence.status()
    by_label = rows(evidence_payload)
    success = by_label["work"]["last_success"]
    assert success == {"at": "2026-11-06T21:20:02.200Z", "age_seconds": 57, "category": "success",
                       "source": "opencode_completion_with_billing_sample", "model": MODEL}
    assert by_label["work"]["active"] is True and by_label["work"]["state"] == "recent_success"
    assert by_label["personal"]["active"] is False and by_label["personal"]["state"] == "unverified"
    assert by_label["personal"]["last_success"] is None
    assert not any(row["warning"] for row in by_label.values())
    assert not any(part in json.dumps(output["login_evidence"]) for part in (
        "cred_", "ses_", "msg_", "codex", str(evidence.ledger), "/service-default"))
    assert all(method == "GET" for method, *_ in evidence.native.calls)
    assert evidence.native.active == "cred_work" and evidence.meter_samples == 1
    assert rows(evidence.status(seconds=86403))["work"]["state"] == "stale"


def test_crossed_attempts_with_distinct_starts_do_not_attribute_success(evidence):
    evidence.hook(990, "personal")
    evidence.event("msg_first", 1000, end=8000)
    # Work's sample and full turn fall inside the earlier personal attempt, not after it.
    evidence.hook(2490, "work")
    evidence.event("msg_second", 2500, end=3500)
    evidence.build()
    by_label = rows(evidence.status())
    assert by_label["personal"]["last_success"] is None and by_label["work"]["last_success"] is None
    assert all(row["state"] == "unverified" and not row["warning"] for row in by_label.values())
    with closing(connect(evidence.ledger)) as db:
        assert dict(db.execute("SELECT id, billing_account FROM calls")) == {
            "opencode:msg_first": "personal", "opencode:msg_second": "work"}


def test_pending_earlier_attempt_is_not_a_free_window(evidence):
    evidence.hook(990, "personal")
    evidence.event("msg_pending", 1000, finish="pending")
    evidence.hook(2490, "work")
    evidence.event("msg_work", 2500, end=3500)
    evidence.build()
    assert rows(evidence.status())["work"]["last_success"] is None
    # The actual end becomes available later. It shows the attempts did not overlap.
    evidence.event("msg_pending", 1000, end=2000)
    evidence.build(until=40)
    assert rows(evidence.status())["work"]["last_success"]["at"].endswith("03.500Z")


def test_late_interleaved_retry_retracts_provisional_success_without_rewriting_billing(evidence):
    evidence.hook(995, "work")
    evidence.event("msg_previous", 1000)
    evidence.hook(4985, "work")
    evidence.hook(4985, "work")
    evidence.event("msg_retry", 5000)
    evidence.build()
    assert rows(evidence.status())["work"]["last_success"]["at"].endswith("06.000Z")
    # A different attempt's hook record arrives later on disk, but its source clock
    # was inside the same step window. It must not win by order or change the prior bill.
    evidence.hook(4999, "personal")
    evidence.build(until=45)
    by_label = rows(evidence.status())
    assert by_label["work"]["last_success"]["at"].endswith("02.000Z")
    assert by_label["personal"]["last_success"] is None
    with closing(connect(evidence.ledger)) as db:
        assert db.execute("SELECT billing_account FROM calls WHERE id='opencode:msg_retry'").fetchone()[0] == "work"


def test_pre_request_refresh_and_folded_rejection_never_name_the_selected_row(evidence):
    secret = "RAW PRIVATE ERROR FROM FIXTURE"
    # Native resolve can fail before any assistant step or model.request hook.
    evidence.event("idl_refresh", 100, finish="idle", error={"type": "provider.auth", "message": secret})
    evidence.hook(490, "personal")
    rejected = {"type": "provider.auth", "status": 403, "message": secret,
                "response": {"body": json.dumps({"error": {"code": "subscription_sharing_invalid_user"}})}}
    evidence.event("msg_rejected", 500, error=rejected, end=2000)
    evidence.hook(2490, "work")
    evidence.event("msg_done", 2500)
    evidence.args.proxy_log.write_text(json.dumps(line("proxy-test", T0 / 1000 + .7, "openai", 403,
                                                      session="ses_synthetic")) + "\n")
    evidence.build()
    payload = evidence.status()
    assert payload["unscoped_authorization"] == {
        "at": "2026-11-06T21:20:00.100Z", "age_seconds": 59, "category": "authorization_provider_unknown",
        "source": "opencode_execution", "model": None,
    }
    assert [obs["category"] for obs in payload["unattributed_failures"]] == ["authentication_rejected"]
    assert payload["unattributed_failures"][0]["at"].endswith("02.000Z")
    assert all(row["last_confirmed_auth_failure"] is None and not row["warning"] for row in rows(payload).values())
    assert rows(payload)["work"]["last_success"] is not None
    assert secret not in json.dumps(payload)
    with closing(connect(evidence.ledger)) as db:
        assert [tuple(row) for row in db.execute("SELECT id,source,kind,account FROM refusals")] == [
            ("proxy:proxy-test", "proxy+opencode", "auth", None)]
        assert [tuple(row) for row in db.execute("SELECT id,billing_account FROM calls ORDER BY timestamp")] == [
            ("opencode:msg_rejected", "personal"), ("opencode:msg_done", "work")]


@pytest.mark.parametrize(("kind", "status", "code", "category"), [
    ("provider.auth", None, None, "authorization_without_http"),
    ("provider.auth", 401, None, "http_401"),
    ("provider.auth", 403, None, "http_403"),
    ("provider.auth", 400, "invalid_grant", "grant_rejected"),
    ("provider.auth", 403, "subscription_sharing_user_not_eligible", "entitlement_rejected"),
    ("provider.chatgpt-limit", 403, "subscription_sharing_usage_limit_exceeded", "quota"),
    ("provider.auth", 403, "subscription_sharing_workplace_individual_usage_limit_exceeded", "quota"),
    ("aborted", None, None, "cancelled"),
    ("provider.transport", None, None, "transport"),
    ("provider.internal", 503, None, None),
])
def test_native_failure_categories_do_not_inherit_status_taxonomy(evidence, kind, status, code, category):
    error = {"type": kind, "message": "Private body and headers", "status": status}
    if code:
        error["response"] = {"body": json.dumps({"code": code})}
    evidence.hook(990, "work")
    evidence.event("msg_categorized", 1000, error=error, model="unsupported-private-model")
    evidence.build()
    payload = evidence.status()
    expected = [] if category is None else [{"at": "2026-11-06T21:20:02.000Z", "age_seconds": 58,
                                            "category": category, "source": "opencode_native", "model": None}]
    assert payload["unattributed_failures"] == expected
    assert rows(payload)["work"]["state"] == "unverified" and not rows(payload)["work"]["warning"]


def test_delayed_and_older_builds_preserve_observation_clocks_and_watermark(evidence):
    evidence.event("msg_newer", 10000)
    evidence.build(until=20)
    assert rows(evidence.status())["work"]["last_success"] is None
    evidence.hook(9990, "work")
    evidence.event("msg_older", -20000, session="ses_older")
    evidence.hook(-20010, "work", session="ses_older")
    evidence.build(until=40)
    payload = evidence.status()
    assert payload["through"]["age_seconds"] == 20
    assert rows(payload)["work"]["last_success"]["age_seconds"] == 49
    evidence.build(until=5)
    assert evidence.status() == payload
    assert rows(evidence.status(seconds=86411))["work"]["state"] == "stale"


def test_completed_row_beyond_build_cutoff_is_not_shown_early(evidence):
    evidence.hook(990, "work")
    evidence.event("msg_work", 1000, end=25000)
    evidence.event("msg_transport", 10000, end=27000, session="ses_second",
                   error={"type": "provider.transport"})
    evidence.build(until=20)
    before = evidence.status()
    assert rows(before)["work"]["last_success"] is None and before["unattributed_failures"] == []
    evidence.build(until=30)
    after = evidence.status()
    assert rows(after)["work"]["last_success"]["at"].endswith("25.000Z")
    assert after["unattributed_failures"][0]["at"].endswith("27.000Z")


def test_replacement_does_not_inherit_label_evidence(evidence):
    evidence.hook(990, "personal")
    evidence.event("msg_personal", 1000, finish="tool-calls")
    evidence.build()
    assert rows(evidence.status())["personal"]["last_success"] is not None
    evidence.configure("cred_third")  # registered label now points at another saved OAuth row
    assert rows(evidence.status())["personal"]["state"] == "unverified"
    evidence.configure("cred_removed")
    assert rows(evidence.status())["personal"]["state"] == "unknown"
    evidence.registry.write_text("{invalid")
    payload = evidence.status()
    assert payload["accounts"] == [] and payload["mapping"] == "invalid"


def test_status_missing_old_or_unreadable_sources_stay_unknown(evidence):
    assert evidence.status()["state"] == "unavailable" and not evidence.reads
    with closing(connect(evidence.ledger)):
        pass
    assert evidence.status()["state"] == "unavailable" and not evidence.reads
    evidence.build()
    unavailable = evidence.status(get=lambda *a, **kw: None)
    assert unavailable["state"] == "available" and all(row["state"] == "unknown" for row in unavailable["accounts"])
    evidence.registry.unlink()
    missing = evidence.status()
    assert missing["accounts"] == [] and missing["mapping"] == "missing"


def test_catalog_error_keeps_the_legacy_verdict_beside_passive_evidence(evidence, monkeypatch, capsys):
    evidence.event("msg_work", 1000)
    evidence.hook(990, "work")
    evidence.build()
    # An unreadable catalog result does not make the passive block a new verdict.
    def broken_catalog(method, route, body=None, timeout=10):
        if route.startswith("/api/model"):
            raise OSError("host read failed")
        return evidence.native.call(method, route, body, timeout)
    monkeypatch.setattr(oc_client, "oc_call", broken_catalog)
    assert cli.main(["status", "--json"]) == 1
    output = json.loads(capsys.readouterr().out)
    assert not output["ok"] and "host read failed" not in output["detail"]
    assert rows(output["login_evidence"])["work"]["last_success"] is not None


def test_public_reader_uses_indexed_readonly_evidence_only(evidence, monkeypatch):
    evidence.hook(990, "work")
    evidence.event("msg_work", 1000)
    evidence.build()
    raw_connect = sqlite3.connect
    reads, plans, blocked = set(), [], []

    def inspect(database, **kw):
        assert database.endswith("?mode=ro") and kw == {"uri": True, "timeout": 0}
        db = raw_connect(database, **kw)

        def allow(action, arg, *_):
            if action == sqlite3.SQLITE_READ:
                reads.add(arg)
                if arg in {"state", "chatgpt_login_observations"}:
                    return sqlite3.SQLITE_OK
            if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION):
                return sqlite3.SQLITE_OK
            blocked.append((action, arg))
            return sqlite3.SQLITE_DENY

        def check_query(query):
            if query.startswith("SELECT"):
                with closing(raw_connect(database, **kw)) as plan_db:
                    plans.extend(row[3] for row in plan_db.execute("EXPLAIN QUERY PLAN " + query))

        db.set_authorizer(allow)
        db.set_trace_callback(check_query)
        return db

    monkeypatch.setattr(sqlite3, "connect", inspect)
    payload = evidence.status()
    assert rows(payload)["work"]["state"] == "recent_success" and payload["state"] == "available"
    assert reads == {"state", "chatgpt_login_observations"} and not blocked
    assert len(plans) == 13 and all("SEARCH" in step for step in plans)
    assert sum("chatgpt_login_latest" in step for step in plans) == 12
    assert evidence.reads == [("/api/integration", 2)]
