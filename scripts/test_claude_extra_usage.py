"""Paid subscription credits: provider fixtures only, no live Claude or OAuth requests."""
import asyncio
import copy
import time

import pytest

import oc_backend as B
import oc_usage as U
import oc_view_summary as V
from test_oc_usage import CLAUDE_PAYLOAD, NOW, _files


ACCOUNT = {"label": "third", "epoch": 9, "identity": "third-login"}
RAW_EXTRA = {"is_enabled": True, "monthly_limit": 4000, "used_credits": 0.0,
             "utilization": None, "currency": "USD", "decimal_places": 2,
             "disabled_reason": None, "user_disabled": False, "spend_limit_reached": False,
             "credits_ever_enabled": True, "daily": None, "weekly": None}


def reading(**extra):
    return {"ok": True, "stale": False, "account": ACCOUNT, "observed_at": NOW - 10,
            "extra_usage": U._claude_extra_usage({"extra_usage": {**RAW_EXTRA, **extra}})}


def record(at=NOW - 5, **info):
    return {"execution_id": "cc-fixture", "account": ACCOUNT, "last_rate_limit_at": at,
            "last_rate_limit_info": {"status": "rejected", "rateLimitType": "seven_day",
                "resetsAt": NOW + 3600, "isUsingOverage": False,
                "unifiedWindows": {"seven_day": {"utilization": 1.01, "resetsAt": NOW + 3600}}, **info}}


def guard(monkeypatch, rows=None, usage=None, follow_up=False):
    monkeypatch.setattr(B, "_quota_usage", lambda account, now: usage if usage is not None else reading())
    return B.quota_guard(None, role="worker", records=rows or [record()], account=ACCOUNT,
                         settings=B.load_settings({}, {}), now=NOW, out=lambda _: None, follow_up=follow_up)


def test_primary_reader_keeps_spend_cap_separate_from_missing_prepaid_balance(tmp_path):
    path, _ = _files(tmp_path, NOW + 3600)
    payload = copy.deepcopy(CLAUDE_PAYLOAD)
    payload["extra_usage"] = RAW_EXTRA
    payload["spend"] = {"balance": None, "limit": {"amount_minor": 4000, "currency": "USD", "exponent": 2}}
    payload["limits"][0]["percent"] = 101
    result = U.claude_usage(lambda *_: payload, path, now=NOW, account=ACCOUNT)
    assert result["ok"] and result["extra_usage_enabled"]
    extra = result["extra_usage"]
    assert extra["monthly_limit"] == 4000 and extra["used_credits"] == 0
    assert extra["monthly_remaining"] == 4000 and extra["prepaid_balance"] is None
    assert extra["utilization"] is None and result["windows"][0]["percent"] == 101
    text = "\n".join(U.render(result, None))
    assert "extra usage: on" in text and "headroom USD 40.00" in text
    assert "used USD 0.00 of USD 40.00" in text and "prepaid balance unknown" in text


def test_rolling_enabled_only_cache_retains_entitlement_without_inventing_money(monkeypatch):
    old = {"ok": True, "extra_usage_enabled": True, "observed_at": NOW - 10}
    cached = U._claude_cached_snapshot({"latest": old, "last_good": old}, ACCOUNT, NOW)
    assert cached["extra_usage"] == {"is_enabled": True}
    assert "headroom unknown" in B.extra_usage_line(cached["extra_usage"])
    assert guard(monkeypatch, usage=cached)["quota"]["extra_usage_available"]


@pytest.mark.parametrize("overage,follow_up", [(False, False), (True, False), (True, True), (False, True)])
def test_enabled_monthly_room_admits_after_weekly_limit(monkeypatch, overage, follow_up):
    result = guard(monkeypatch, [record(isUsingOverage=overage)], follow_up=follow_up)
    assert result["quota"]["extra_usage_available"]


@pytest.mark.parametrize("follow_up", [False, True])
@pytest.mark.parametrize("overage", [False, True])
def test_report_support_never_uses_enabled_paid_room(monkeypatch, follow_up, overage):
    monkeypatch.setattr(B, "_quota_usage", lambda account, now: reading())
    with pytest.raises(B.SeatError) as error:
        B.quota_guard(None, role="worker", records=[record(isUsingOverage=overage)], account=ACCOUNT,
                      labels={"row": "RESEARCH.explain"}, settings=B.load_settings({}, {}), now=NOW,
                      out=lambda _: None, follow_up=follow_up)
    assert error.value.exit_code == B.EXIT_QUOTA


def test_manager_paid_admission_and_support_subscription_room_are_unchanged(monkeypatch):
    monkeypatch.setattr(B, "_quota_usage", lambda account, now: reading())
    common = dict(account=ACCOUNT, labels={"row": "RESEARCH.explain"}, settings=B.load_settings({}, {}),
                  now=NOW, out=lambda _: None)
    assert B.quota_guard(None, role="manager", records=[record()], **common)["quota"]["extra_usage_available"]
    roomy = record(status="allowed", unifiedWindows={"seven_day": {"utilization": .5, "resetsAt": NOW + 3600}})
    B.quota_guard(None, role="worker", records=[roomy], **common)


def test_report_support_does_not_spend_extra_when_only_the_five_hour_window_is_full(monkeypatch):
    monkeypatch.setattr(B, "_quota_usage", lambda account, now: reading())
    full = record(status="allowed", unifiedWindows={
        "seven_day": {"utilization": .5, "resetsAt": NOW + 3600},
        "five_hour": {"utilization": 1.0, "resetsAt": NOW + 100},
    })
    with pytest.raises(B.SeatError, match="five-hour subscription room"):
        B.quota_guard(None, role="worker", records=[full], account=ACCOUNT, labels={"row": "RESEARCH.explain"},
                      settings=B.load_settings({}, {}), now=NOW, out=lambda _: None)


@pytest.mark.parametrize("kind", ["weekly_all", "five_hour"])
def test_report_support_sees_a_full_selected_login_meter_without_a_native_frame(monkeypatch, kind):
    usage = {**reading(), "windows": [{"kind": kind, "percent": 100, "resets_at": NOW + 3600}]}
    monkeypatch.setattr(B, "_quota_usage", lambda account, now: usage)
    with pytest.raises(B.SeatError, match="selected login.*current usage meter"):
        B.quota_guard(None, role="worker", records=[], account=ACCOUNT, labels={"row": "RESEARCH.explain"},
                      settings=B.load_settings({}, {}), now=NOW, out=lambda _: None)


@pytest.mark.parametrize("change", [
    {"observed_at": NOW - U.CLAUDE_TTL - 1}, {"account": {"label": "another", "identity": "another-login"}},
    {"windows": [{"kind": "weekly_scoped", "percent": 100, "resets_at": NOW + 3600}]},
    {"windows": [{"kind": "weekly_all", "percent": 100, "resets_at": NOW - 1}]},
])
def test_report_support_does_not_turn_old_other_login_or_scoped_meter_data_into_a_wall(monkeypatch, change):
    usage = {**reading(), "windows": [{"kind": "weekly_all", "percent": 100, "resets_at": NOW + 3600}], **change}
    monkeypatch.setattr(B, "_quota_usage", lambda account, now: usage)
    B.quota_guard(None, role="worker", records=[], account=ACCOUNT, labels={"row": "RESEARCH.explain"},
                  settings=B.load_settings({}, {}), now=NOW, out=lambda _: None)


@pytest.mark.parametrize("extra", [
    {"is_enabled": False}, {"user_disabled": True}, {"spend_limit_reached": True},
    {"used_credits": 4000}, {"used_credits": 4500}, {"disabled_reason": "out_of_credits"},
])
@pytest.mark.parametrize("follow_up", [False, True])
def test_known_unavailable_paid_usage_refuses_both(monkeypatch, extra, follow_up):
    with pytest.raises(B.SeatError, match="extra usage unavailable") as error:
        guard(monkeypatch, [record(isUsingOverage=True)], reading(**extra), follow_up)
    assert error.value.exit_code == B.EXIT_QUOTA


def test_no_near_balance_reserve_and_no_limit_is_not_zero(monkeypatch):
    guard(monkeypatch, usage=reading(used_credits=3999.99))
    guard(monkeypatch, usage=reading(monthly_limit=None))


def test_newest_native_allowed_supersedes_pre_purchase_credit_rejection(monkeypatch):
    old = record(NOW - 30, overageStatus="rejected", overageDisabledReason="out_of_credits")
    old["last_rate_limit_cursor"] = "old:9999"
    new = record(NOW - 5, overageStatus="allowed")
    new["execution_id"], new["last_rate_limit_cursor"] = "cc-new", "new:1"
    result = guard(monkeypatch, [old, new])
    assert result["quota"]["source"] == "cc-new"
    assert result["quota"]["extra_usage_available"]


def test_fresh_provider_credit_exhaustion_beats_enabled_monthly_cap(monkeypatch):
    denied = record(NOW - 2, overageStatus="rejected", overageDisabledReason="out_of_credits")
    for follow_up in (False, True):
        with pytest.raises(B.SeatError, match="out_of_credits"):
            guard(monkeypatch, [denied], follow_up=follow_up)


def test_newer_native_disable_refuses_but_newer_endpoint_enable_supersedes_it(monkeypatch):
    disabled = record(NOW - 2, overageStatus="rejected", overageDisabledReason="org_level_disabled")
    with pytest.raises(B.SeatError, match="org_level_disabled"):
        guard(monkeypatch, [disabled])
    guard(monkeypatch, [disabled], {**reading(), "observed_at": NOW})


@pytest.mark.parametrize("at", [None, NOW - U.CLAUDE_TTL - 1])
def test_old_or_unordered_rejection_does_not_block_enabled_entitlement(monkeypatch, at):
    guard(monkeypatch, [record(at, overageStatus="rejected", overageDisabledReason="out_of_credits")])


def test_newer_allowed_frame_supersedes_older_disabled_endpoint(monkeypatch):
    result = guard(monkeypatch, [record(overageStatus="allowed")], reading(is_enabled=False))
    assert result["quota"]["extra_usage_available"]


@pytest.mark.parametrize("change", [{"stale": True}, {"ok": False}, {"account": {"identity": "other"}}])
def test_stale_failed_or_wrong_account_endpoint_cannot_supply_paid_room(monkeypatch, change):
    with pytest.raises(B.SeatError):
        guard(monkeypatch, usage={**reading(), **change})


def test_other_accounts_native_credit_refusal_never_overrides_this_login(monkeypatch):
    foreign = record(NOW, overageStatus="rejected", overageDisabledReason="out_of_credits")
    foreign["account"] = {"identity": "other"}
    guard(monkeypatch, [foreign, record(overageStatus="allowed")])


def test_subscription_room_still_works_with_extra_usage_disabled(monkeypatch):
    guard(monkeypatch, [record(status="allowed", unifiedWindows={
        "seven_day": {"utilization": .2, "resetsAt": NOW + 3600}})], reading(is_enabled=False))


def test_extra_usage_does_not_bypass_global_seat_cap(monkeypatch):
    rows = [record()]
    rows.extend({"execution_id": f"cc-busy-{i}", "role": "worker", "owner": "host", "state": "ready",
                 "native_session_state": "running"} for i in range(5))
    with pytest.raises(B.SeatError) as error:
        guard(monkeypatch, rows)
    assert error.value.exit_code == B.EXIT_CAP


def test_extra_usage_does_not_bypass_unrelated_native_limits(monkeypatch):
    with pytest.raises(B.SeatError, match="concurrency"):
        guard(monkeypatch, [record(rateLimitType="concurrency")])


def test_verbose_summary_uses_same_entitlement_without_calling_a_model(monkeypatch):
    class Host:
        def call(self, *_args, **_kwargs):
            return [record(time.time(), isUsingOverage=True)]
    monkeypatch.setattr(B, "connect", lambda **kw: Host())
    monkeypatch.setattr(B, "selected_account", lambda: ACCOUNT)
    monkeypatch.setattr(B, "_quota_usage", lambda *args: reading())
    why, line = V.quota_check()
    assert why is None and "extra usage: on" in line
    monkeypatch.setattr(B, "_quota_usage", lambda *args: reading(spend_limit_reached=True))
    why, _ = V.quota_check()
    assert "no summary sent" in why


def test_host_paid_overage_keeps_ready_and_accepts_follow_up(tmp_path):
    from test_claude_headless_supervision import setup, cleanup, frame, held
    async def scenario():
        host, session, _ = await setup(tmp_path, role="worker")
        try:
            frame(session, {"type": "rate_limit_event", "rate_limit_info": {
                "status": "allowed", "isUsingOverage": True, "overageStatus": "allowed"}})
            assert session.record["state"] == "ready"
            assert not session.record.get("financial_route_attention")
            assert not [r for r in host.store.incidents()["incidents"] if r["category"] == "financial_entitlement"]
            await held(session)  # real local fixture stdin and native echo, no live model
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def test_host_api_key_route_remains_blocked(tmp_path):
    from test_claude_headless_supervision import setup, cleanup, frame
    async def scenario():
        host, session, _ = await setup(tmp_path, role="worker")
        try:
            frame(session, {"type": "system", "subtype": "init", "apiKeySource": "api_key"})
            assert session.record["state"] == "launch_blocked"
            assert session.record["financial_route_attention"]
        finally:
            await cleanup(host)
    asyncio.run(scenario())
