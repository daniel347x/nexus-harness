"""Option B contracts with inert provider, admission, frame and cache evidence."""
from copy import deepcopy
import json
import sqlite3
from types import SimpleNamespace

import pytest

import oc_backend as backend
import oc_claude
import oc_subscriptions as subscriptions
import oc_usage as usage
from claude_headless import accounts, annual_enrollment, host


NOW = 1_800_000_000
RESET = NOW + 86400
REVISION = "a" * 32
BINDING = {"mode": "annual_oauth", "label": "third", "revision": REVISION}
ACCOUNT = {"label": "third", "identity": "routing-identity", "epoch": 7, "config_dir": "/fixture/private"}
STAMP = {key: ACCOUNT[key] for key in ("label", "identity", "epoch")}
SETTINGS = {"claude_quota_seven_day": .97, "claude_max_seats": 5}
LAPSED = {"label": "third", "state": "expired", "usable_for_new_work": False, "warning": "Renew the monthly sign-in",
          "message": "The monthly sign-in lapsed"}
THIRD = subscriptions.Account("claude", "third", "claude:third", True, None, ({"kind": "enrolled"},), {}, "enrolled")


def unexpected(*args, **kwargs):
    pytest.fail("The fixture encountered unexpected provider, native or renewal I/O")


@pytest.fixture
def offline(monkeypatch, tmp_path):
    def no_login(label):
        raise backend.SeatError("no enrolled native Max login currently holds " + label)

    monkeypatch.setattr(backend, "connect", unexpected)
    monkeypatch.setattr(backend, "account_for_label", no_login)
    monkeypatch.setattr(backend, "journal_guard_refusal", lambda *a, **k: None)
    monkeypatch.setattr(accounts, "known_login_expiry", lambda *a, **k: None)
    monkeypatch.setattr(accounts, "login_rows", lambda **kw: [{**ACCOUNT, "login": LAPSED, "auth": {},
                                                             "email": "fixture@example.invalid"}])
    monkeypatch.setattr(annual_enrollment, "status", lambda label: {
        "label": label, "phase": "stored", "revision": REVISION} if label == "third" else {})
    monkeypatch.setattr(usage, "CLAUDE_CACHE_DIR", tmp_path)
    monkeypatch.setattr(usage, "claude_usage", unexpected)
    monkeypatch.setattr(usage, "trigger_claude_renewal", unexpected)
    monkeypatch.setenv("OC_USAGE_DB", str(tmp_path / "absent.sqlite"))


@pytest.fixture
def frame(monkeypatch):
    """Project a native event on a matching, initialized annual generation."""
    def project(*, label="third", revision=REVISION, at=NOW - 6, cursor=1, percent=97, reset=RESET,
                event_fields=None, **extra):
        sid = f"01234567-89ab-cdef-0123-{cursor:012x}"
        routed = {**ACCOUNT, "label": label}
        row = {"generation": 2, "execution_id": "cc-" + sid, "native_uuid": sid, "account": routed, "state": "ready",
               "annual_initialize": {"accepted": True},
               "credential_binding": {**BINDING, "label": label, "revision": revision,
                                      "identity": "independently-observed-vendor-identity", "config_dir": "/fixture/private"}}
        info = {"status": "allowed_warning", "rateLimitType": "seven_day",
                "unifiedWindows": {"seven_day": {"utilization": percent / 100, "resetsAt": reset}},
                "unprojected": "DO-NOT-EMIT", **extra}
        owner = SimpleNamespace(sid=row["native_uuid"], generation=row["generation"], record=row, update=row.update)
        event = {"type": "rate_limit_event", "session_id": sid, "rate_limit_info": info, **(event_fields or {})}
        with monkeypatch.context() as patch:
            patch.setattr(host, "time", SimpleNamespace(time=lambda: at))
            host.NativeSession.project(owner, event, "", f"fixture:{cursor}")
        return row

    return project


def test_lapsed_named_read_reaches_annual_frame_without_monthly_io(offline, frame):
    row = frame(overageStatus="allowed")
    assert row["last_rate_limit_generation"] == row["generation"] == 2
    assert row["last_rate_limit_account"] == row["account"]
    assert row["last_rate_limit_at"] == NOW - 6 and row["last_rate_limit_cursor"] == "fixture:1"
    raw, legacy_line = usage.account_usage("third", now=NOW, rows=[row])
    assert raw["ok"] is True and raw["account"]["label"] == "third"
    norm = subscriptions.normalize_claude(THIRD, raw, subscriptions.Context(now=NOW))
    assert raw["login"]["warning"] == LAPSED["warning"] and legacy_line is None
    assert raw["observed_at"] == norm["observed_at"] == NOW - 6
    assert raw["age_seconds"] == norm["age_seconds"] == 6
    assert raw["windows"][0]["percent"] == norm["windows"][0]["percent_used"] == 97
    assert raw["reset_credits"] is norm["banked_resets"] is None
    assert norm["balances"] == [] and norm["capabilities"]["at_limit"] == "unknown"
    assert norm["provider_data"]["credential_binding"] == BINDING
    assert norm["provider_data"]["native_overage"]["state"] == "allowed"
    assert norm["provider_data"]["native_quota"]["generation"] == 2
    public = json.dumps([raw, norm])
    assert not any(secret in public for secret in ("/fixture/private", "DO-NOT-EMIT", "independently-observed"))


def test_exact_generation_account_and_revision_match_precedes_clock_order(offline, frame):
    wrong = [frame(label="work", at=NOW - 1), frame(revision="b" * 32, at=NOW - 1),
             frame(at=NOW + 1)]
    wrong_gen, wrong_account, missing, old_mode = [frame(at=NOW - 1) for _ in range(4)]
    wrong_gen["last_rate_limit_generation"] = 1
    wrong_account["last_rate_limit_account"] = {**ACCOUNT, "epoch": 5}
    missing.pop("last_rate_limit_generation")
    old_mode["credential_binding"]["mode"] = "stored_oauth"
    wrong.extend([wrong_gen, wrong_account, missing, old_mode])
    snap = backend.quota_snapshot(wrong, NOW, account=ACCOUNT, credential_binding=BINDING)
    assert not snap["known"] and snap["native_overage"]["state"] == "unknown"
    rows = [frame(at=NOW - 7, cursor=99), frame(cursor=2), frame(cursor=3, percent=42), *wrong]
    snap = backend.quota_snapshot(rows, NOW, account=ACCOUNT, credential_binding=BINDING)
    assert snap["windows"]["seven_day"]["utilization"] == .42 and snap["cursor"] == "fixture:3"


@pytest.mark.parametrize("event_fields", [
    {"session_id": "fedcba98-7654-3210-fedc-0123456789ab"},
    {"parent_tool_use_id": "fixture-agent"},
    {"isSidechain": True},
])
def test_annual_projection_ignores_foreign_and_child_rate_frames(offline, frame, event_fields):
    excluded = frame(at=NOW - 1, cursor=2, percent=99, event_fields=event_fields)
    assert not any(key.startswith("last_rate_limit_") for key in excluded)
    snap = backend.quota_snapshot([frame(percent=42), excluded], NOW, account=ACCOUNT, credential_binding=BINDING)
    assert snap["windows"]["seven_day"]["utilization"] == .42
    assert snap["as_of"] == NOW - 6 and snap["cursor"] == "fixture:1"


def test_replaced_and_positively_failed_revisions_never_supply_observer_quota(offline, frame, monkeypatch):
    rows = [frame()]
    monkeypatch.setattr(annual_enrollment, "status", lambda label: {
        "phase": "stored", "label": label, "revision": "b" * 32})
    reading, _ = usage.account_usage("third", now=NOW, rows=rows)
    assert not reading["ok"] and "native_quota" not in reading
    monkeypatch.setattr(annual_enrollment, "status", lambda label: {
        "phase": "stored", "label": label, "revision": REVISION})
    monkeypatch.setattr(accounts, "known_login_expiry", lambda binding: "annual_credential_expired"
                        if binding["revision"] == REVISION else None)
    assert backend.annual_meter_binding("third", lambda: rows) is None
    assert backend.quota_snapshot(rows, NOW, account=ACCOUNT, credential_binding=BINDING)["known"] is False


@pytest.mark.parametrize(("extra", "state"), [
    ({"overageStatus": "allowed_warning", "isUsingOverage": False, "overageResetsAt": RESET * 1000}, "allowed"),
    ({"overageStatus": "rejected", "overageDisabledReason": "out_of_credits", "isUsingOverage": True}, "rejected"),
    ({"overageStatus": "unexpected_status", "isUsingOverage": True}, "unknown"),
    ({"overageStatus": "allowed", "overageResetsAt": NOW}, "unknown"),
    ({}, "unknown"),
])
def test_native_overage_reports_state_without_dollars_or_inference(offline, frame, extra, state):
    reading, _ = usage.account_usage("third", now=NOW, rows=[frame(**extra)])
    evidence = reading["native_overage"]
    assert evidence["state"] == state and evidence["observed_at"] == NOW - 6
    assert evidence["isUsingOverage"] is extra.get("isUsingOverage")
    assert reading["extra_usage"] is reading["extra_usage_enabled"] is None


@pytest.mark.parametrize(("at", "reset"), [(NOW - 120, RESET), (NOW - 6, NOW), (NOW - 6, None)])
def test_stale_elapsed_or_missing_reset_never_becomes_zero_or_room(offline, frame, at, reset):
    reading, _ = usage.account_usage("third", now=NOW, rows=[frame(at=at, reset=reset, percent=99)])
    assert not reading["ok"] and reading["observed_at"] == at
    assert reading["windows"][0]["percent"] is None
    assert reading["native_overage"]["state"] == "unknown"
    backend.quota_guard(None, role="worker", settings=SETTINGS, records=[frame(at=at, reset=reset, percent=99)],
                        now=NOW, account=ACCOUNT, credential_binding=BINDING)


def test_only_account_wide_native_windows_and_supplied_five_hour(offline, frame):
    scoped = frame(scope="model", model="fable", status="rejected", utilization=.91, resetsAt=RESET, unifiedWindows={})
    paid = frame(isUsingOverage=True, utilization=.91, resetsAt=RESET, unifiedWindows={})
    disagrees = frame(utilization=.91, resetsAt=RESET)
    for row in (scoped, paid, disagrees):
        snap = backend.quota_snapshot([row], NOW, account=ACCOUNT, credential_binding=BINDING)
        assert snap["windows"] == {} and not snap["exhausted"]
    supplied = frame(unifiedWindows={"five_hour": {"utilization": .2, "resetsAt": RESET},
                                    "seven_day": {"utilization": .44, "resetsAt": RESET},
                                    "seven_day_fable": {"utilization": .11, "resetsAt": RESET}})
    reading, _ = usage.account_usage("third", now=NOW, rows=[supplied])
    assert [(w["kind"], w["percent"]) for w in reading["windows"]] == [("seven_day", 44), ("five_hour", 20)]


def monthly_reading(at=NOW - 35):
    return {"ok": True, "account": dict(STAMP), "observed_at": at, "age_seconds": 0,
            "windows": [{"label": "weekly", "kind": "weekly_all", "percent": 46, "resets_at": RESET},
                        {"label": "Fable weekly", "kind": "weekly_scoped", "percent": 13, "resets_at": RESET}],
            "extra_usage": {"is_enabled": True, "used_credits": 450, "monthly_limit": 1000, "currency": "USD",
                            "decimal_places": 2, "monthly_remaining": 550},
            "extra_usage_enabled": True, "reset_credits": [{"count": 1, "expires_at": RESET, "clears": ["seven_day"]}],
            "reset_credits_observed_at": at - 30, "reset_credits_age_seconds": NOW - at + 30}


def test_current_monthly_priority_preserves_all_monthly_fields_and_native_clock(offline, frame, monkeypatch):
    original = monthly_reading()
    monkeypatch.setattr(accounts, "login_rows", lambda **kw: [{
        **ACCOUNT, "auth": {}, "login": {**LAPSED, "state": "ready", "usable_for_new_work": True}}])
    monkeypatch.setattr(backend, "account_for_label", lambda _: ACCOUNT)
    monkeypatch.setattr(usage, "claude_usage", lambda **kw: original)
    raw, _ = usage.account_usage("third", now=NOW, rows=[frame(overageStatus="rejected")])
    norm = subscriptions.normalize_claude(THIRD, raw, subscriptions.Context(now=NOW))
    assert raw["observed_at"] == norm["observed_at"] == NOW - 35
    assert raw["age_seconds"] == norm["age_seconds"] == 35
    assert [w["percent_used"] for w in norm["windows"]] == [46, 13]
    assert raw["extra_usage"] == original["extra_usage"] and "monthly" not in raw
    assert norm["balances"][0]["remaining"] == 5.5 and norm["banked_resets"][0]["count"] == 1
    assert norm["provider_data"]["reset_credits_observed_at"] == NOW - 65
    assert norm["provider_data"]["native_overage"]["observed_at"] == NOW - 6
    assert norm["provider_data"]["native_overage"]["state"] == "rejected"
    # A rejected paid route is not a rejection of in-allotment weekly work.
    backend.quota_guard(None, role="worker", settings=SETTINGS, records=[frame(overageStatus="rejected")],
                        now=NOW, account=ACCOUNT, credential_binding=BINDING)


def test_retained_monthly_details_do_not_inherit_the_frame_clock(offline, frame, monkeypatch, tmp_path):
    monkeypatch.setattr(accounts, "login_rows", lambda **kw: [{**ACCOUNT, "email": "fixture@example.invalid",
                                                             "login": LAPSED, "auth": {"loggedIn": False}}])
    old = monthly_reading(NOW - 200)
    key = usage.hashlib.sha256(ACCOUNT["identity"].encode()).hexdigest()
    (tmp_path / f"{key}.json").write_text(json.dumps({"identity": ACCOUNT["identity"], "last_good": old,
                                                      "banked_at": old["reset_credits_observed_at"]}))
    raw, _ = usage.account_usage("third", now=NOW, rows=[frame()])
    prior = raw["monthly"]
    assert raw["ok"] and raw["observed_at"] == NOW - 6 and raw["age_seconds"] == 6
    assert prior["stale"] is True and prior["observed_at"] == NOW - 200 and prior["age_seconds"] == 200
    assert prior["extra_usage"]["used_credits"] == 450 and prior["windows"][0]["percent"] == 13
    assert prior["reset_credits_observed_at"] == NOW - 230 and prior["reset_credits_stale"] is True
    assert raw["extra_usage"] is raw["reset_credits"] is None
    lines = "\n".join(usage.render(raw, None))
    assert "monthly details: STALE" in lines and "Fable weekly: 13%" in lines


@pytest.mark.parametrize(("percent", "overage", "using", "follow_up", "refused"), [
    (96.99, None, None, False, False),
    (97, None, None, False, True),
    (97, None, True, False, True),
    (97, None, None, True, False),
    (97, "allowed", False, False, False),
    (97, "rejected", True, True, True),
    (42, "rejected", True, False, True),
    (42, "rejected", None, False, False),
])
def test_annual_guard_weekly_boundary_paid_rejection_and_follow_up(offline, frame, percent, overage, using, follow_up,
                                                               refused):
    row = frame(percent=percent, overageStatus=overage, isUsingOverage=using)
    args = dict(role="worker", settings=SETTINGS, records=[row], now=NOW, account=ACCOUNT,
                credential_binding=BINDING, follow_up=follow_up)
    if refused:
        with pytest.raises(backend.SeatError) as problem:
            backend.quota_guard(None, **args)
        assert problem.value.exit_code == backend.EXIT_QUOTA
    else:
        backend.quota_guard(None, **args)


def test_explicit_provider_rejection_is_not_cleared_by_allowance_and_cap_is_same(offline, frame):
    row = frame(status="rejected", overageStatus="allowed", percent=32)
    args = dict(role="worker", settings=SETTINGS, now=NOW, account=ACCOUNT, credential_binding=BINDING)
    with pytest.raises(backend.SeatError, match="Max quota exhausted"):
        backend.quota_guard(None, records=[row], **args)
    busy = {"execution_id": "cc-busy", "role": "worker", "owner": "host", "state": "launching"}
    with pytest.raises(backend.SeatError) as problem:
        backend.quota_guard(None, records=[busy] * SETTINGS["claude_max_seats"], **args)
    assert problem.value.exit_code == backend.EXIT_CAP


def test_preflight_uses_exact_admission_reply_and_releases_the_ticket(offline, frame, monkeypatch):
    class Host:
        health = {"account_admission": True}

        def __init__(self):
            self.binding = BINDING
            self.warning = None
            self.calls = []

        def call(self, method, **params):
            self.calls.append(method)
            if method == "admit_account":
                assert set(params) == {"execution_id"}
                return {"account": ACCOUNT, "credential_binding": self.binding, "admission_id": "inert-ticket",
                        "admission_warning": self.warning}
            assert method == "release_account_admission" and params == {"admission_id": "inert-ticket"}

    monkeypatch.setattr(backend, "_quota_usage", lambda *a: {"ok": False})
    inert = Host()
    row = frame(percent=98)
    with pytest.raises(backend.SeatError, match="Max quota high"):
        backend.quota_guard(inert, role="worker", settings=SETTINGS, records=[row], now=NOW)
    assert inert.calls == ["admit_account", "release_account_admission"]
    inert.binding = {**BINDING, "mode": "stored_oauth", "revision": None}
    inert.warning = "Using the monthly login for this launch"
    lines = []
    result = backend.quota_guard(inert, role="worker", settings=SETTINGS, records=[row], now=NOW, out=lines.append)
    assert not result["quota"]["known"]  # Actual stored fallback cannot use an annual frame.
    assert lines[0] == "⚠️ " + inert.warning


@pytest.mark.parametrize("phase", ["start", "resume", "live"])
def test_cli_guard_owns_binding_from_exact_ticket_or_live_generation(offline, monkeypatch, tmp_path, phase):
    eid = "cc-01234567-89ab-cdef-0123-456789abcdef"
    expected = (BINDING if phase != "resume" else {**BINDING, "revision": "b" * 32})
    row = {"execution_id": eid, "native_uuid": eid[3:], "role": "worker", "generation": 2,
           "account": ACCOUNT, "initialized": True, "credential_binding": BINDING,
           "owner": "gone" if phase == "resume" else "host", "state": "exited" if phase == "resume" else "ready"}
    events = []

    class InertHost:
        socket_path = tmp_path / "inert.sock"
        health = {"account_admission": True}

        def call(self, method, **params):
            events.append(method)
            if method == "state":
                return row
            if method == "admit_account":
                assert params["execution_id"] == eid
                return {"account": ACCOUNT, "credential_binding": expected, "admission_id": "one"}
            if method in ("launch", "resume"):
                assert params["admission_id"] == "one"
                return {**row, "owner": "host", "state": "ready", "credential_binding": expected}
            assert method == "release_account_admission"

    def guard(_host, **kwargs):
        events.append("guard")
        assert kwargs["credential_binding"] == expected and kwargs["account"] == ACCOUNT

    monkeypatch.setattr(oc_claude, "quota_guard", guard)
    monkeypatch.setattr(oc_claude, "wait_ready", lambda *a, **k: {**row, "owner": "host", "state": "ready"})
    monkeypatch.setattr(oc_claude, "deliver", lambda *a, **k: {"message_uuid": "inert", "acknowledged": True})
    inert = InertHost()
    if phase == "start":
        oc_claude.start(model="haiku", effort="low", system_prompt="fixture", prompt="job", role="worker",
                        cwd=str(tmp_path), execution_id=eid, host=inert, settings=SETTINGS, out=lambda _: None)
        assert events == ["admit_account", "guard", "launch", "release_account_admission"]
    else:
        oc_claude.follow_up(eid, "job", host=inert, settings=SETTINGS, check_context=False, out=lambda _: None)
        after_state = [event for event in events if event != "state"]
        assert after_state == (["guard"] if phase == "live" else
                               ["admit_account", "guard", "resume", "release_account_admission"])


def test_cli_snapshot_and_allocator_read_the_same_payload(offline, frame, monkeypatch, capsys):
    from allocator_windows import build_windows
    from oc_allocator import meter_pools
    import usage_db_quota

    records = [frame(percent=41, overageStatus="allowed")]
    observed_calls = []

    def rows():
        observed_calls.append("one host batch")
        return records

    monkeypatch.setattr(usage, "_claude_host_rows", rows)
    monkeypatch.setattr(accounts, "account_labels", lambda: ["third"])
    monkeypatch.setattr(backend, "selected_account", lambda: ACCOUNT)
    monkeypatch.setattr(accounts, "selected_account", lambda: ACCOUNT)
    registry = subscriptions.Registry([THIRD], "fixture", "/inert", None, [])
    monkeypatch.setattr(subscriptions, "_current_registry", lambda *a, **k: registry)
    # Use a fixed observation clock without replacing the real time module.
    monkeypatch.setattr(usage, "time", SimpleNamespace(time=lambda: NOW, localtime=usage.time.localtime,
                                                      strftime=usage.time.strftime))
    assert usage.main(["--account", "third", "--json"]) == 0
    focused = json.loads(capsys.readouterr().out)
    assert len(observed_calls) == 1
    assert usage.main(["--provider", "claude", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    normalized = payload["subscriptions"]["accounts"][0]
    snapshot = subscriptions.snapshot("claude")["accounts"][0]
    assert focused["subscription"] == normalized == snapshot
    assert payload["claude"]["observed_at"] == focused["claude"]["observed_at"] == normalized["observed_at"]
    assert payload["claude_accounts"][0]["status"] == "ok"
    assert usage.main(["--account", "third"]) == 0
    assert "native overage: allowed" in capsys.readouterr().out
    assert len(observed_calls) == 4

    [weekly] = build_windows(payload, now=NOW)
    assert weekly["observed_at"] == NOW - 6 and weekly["percent_used"] == 41
    assert weekly["credential_binding"] == BINDING
    pools, meters, _ = meter_pools(payload, NOW, {"claude": ("anthropic/",)}, ledger={})
    assert len(pools) == 1 and pools[0]["used"] == 41 and "budget" not in pools[0]
    assert meters["claude:third"]["reading"]["provider_data"]["native_overage"]["state"] == "allowed"
    [expired] = build_windows(payload, now=NOW + 120)
    assert expired["basis"] == "stale" and expired["used"] is None and expired["remaining"] is None
    assert not meter_pools(payload, NOW + 120, {"claude": ("anthropic/",)}, ledger={})[0]

    def launcher(argv, **kwargs):
        assert argv[-2:] == ["usage", "--json"]
        return SimpleNamespace(stdout=json.dumps(payload), stderr="", returncode=0)

    monkeypatch.setattr(usage_db_quota, "subprocess", SimpleNamespace(run=launcher, DEVNULL=None))
    monkeypatch.setattr(usage_db_quota, "time", SimpleNamespace(time=lambda: NOW + 10))
    with sqlite3.connect(":memory:") as db:
        assert usage_db_quota.sample(db, "fixture")["inserted"] == 1
        row = db.execute("SELECT observed_at, sampled_at, raw FROM quota_readings").fetchone()
        assert row[:2] == (NOW - 6, NOW + 10)
        assert json.loads(row[2])["credential_binding"] == BINDING
        assert usage_db_quota.pace_report(db, now=NOW)[0]["native_quota"]["cursor"] == "fixture:1"


def test_pane_named_cache_cannot_read_annual_payload_after_monthly_lookup_fails(offline, frame, monkeypatch):
    """Exercise the actual read-only pane consumer without touching its files or a socket."""
    from pathlib import Path
    import sys

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "transcription-pane"))
    import server

    raw, frame_line = usage.account_usage("third", now=NOW, rows=[frame(percent=41)])
    invoked = []

    def resolve():
        from claude_headless.errors import NATIVE_LOGIN_MISSING, coded
        raise coded(ValueError("no enrolled native Max login currently holds third"), NATIVE_LOGIN_MISSING)

    def run():
        invoked.append("ran")
        return {"claude": deepcopy(raw), "claude_frame_line": frame_line}

    cache = server.AccountUsage(run, resolve, view_account="third", clock=lambda: NOW)
    cache._refresh()
    assert not invoked and not cache.reading and "needs login" in cache.error
