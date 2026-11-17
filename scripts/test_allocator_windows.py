"""Offline windows contract; provider readings are fixtures, never live accounts."""
from __future__ import annotations

import copy
import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

NOW = 1_794_830_400.0
DAY = 86400


def module():
    return importlib.import_module("allocator_windows")


def window(wid="weekly", *, kind="weekly", unit="percent", size=100, used=20, reset=None,
           scope="account", model=None, seconds=None, pace=None):
    return {"id": wid, "label": wid, "kind": kind, "unit": unit, "limit": size, "used": used,
            "resets_at": NOW + 3 * DAY if reset is None else reset, "seconds": seconds,
            "scope": scope, "model": model, "pace": pace}


def account(provider, label="main", *, windows=None, balances=(), **extra):
    return {"id": f"{provider}:{label}", "provider": provider, "account": {"label": label, "active": False},
            "ok": True, "status": "ok", "observed_at": NOW, "windows": windows or [window()],
            "balances": list(balances), **extra}


@pytest.fixture
def usage():
    rows = [account("claude", label, windows=[
        window(), window("weekly:fable", scope="model", model="Fable")])
        for label in ("personal", "work", "third")]
    rows += [account("chatgpt", label) for label in ("personal", "work")]
    rows += [account("kimi", windows=[
        window("5h", kind="rolling_5h", used=47, seconds=18000, reset=0),
        window("monthly", kind="monthly", used=12.34),
        window("monthly:code", kind="monthly", scope="product", used=12.34)],
        balances=[{"id": "wallet", "kind": "wallet", "currency": "usd", "total": 100,
                   "used": 0, "remaining": 100, "enabled": True}])]
    rows += [account("zai", windows=[
        window("5h", kind="rolling_5h", unit="credits", size=28000, used=1000, reset=0, seconds=18000),
        window(unit="credits", size=140000, used=2000)]),
        account("grok", status="stale", ok=False, stale=True)]
    rows += [account("ledger", "go", windows=[
        window("5h", kind="rolling_5h", seconds=18000, reset=0, used=5),
        window("weekly", seconds=604800, reset=0, used=4.7),
        window("monthly", kind="monthly", used=2.35)],
        provider_data={"opencode_providers": ["opencode-go"],
                       "spend_usd": {"5h": {"deepseek-v4.1-flash": 2},
                                     "weekly": {"deepseek-v4.1-flash": 4.7},
                                     "monthly": {"deepseek-v4.1-flash": 4.7}}})]
    rows += [account("openrouter", windows=[], balances=[
        {"id": "credits", "kind": "prepaid", "currency": "usd", "total": 500, "used": 95,
         "remaining": 405, "period": "lifetime", "pace": {"burn_per_day": {"d1": {"rate": 12}}}}])]
    rows[-1]["windows"] = []
    return {"subscriptions": {"accounts": rows}}


@pytest.fixture
def ledger():
    return {"ledger:go": {"providers": ["opencode-go"], "limits": {"deepseek-v4.1-flash": 200},
                          "windows": [{"id": "5h", "seconds": 18000, "share": .2},
                                      {"id": "weekly", "seconds": 604800, "share": .5},
                                      {"id": "monthly", "share": 1, "anchor": "2026-11-10T00:00:00Z"}]}}


def build(usage, ledger, **kwargs):
    return module().build_windows(usage, now=NOW, ledger_settings=ledger, **kwargs)


def test_every_account_and_real_window_survives(usage, ledger):
    rows = build(usage, ledger)
    assert len({r["account"] for r in rows}) == 10
    assert {"kimi:main/5h", "ledger:go/weekly", "claude:work/weekly:fable"} <= {r["id"] for r in rows}
    assert {r["kind"] for r in rows} >= {"weekly", "monthly", "five_hour", "model_allowance", "product", "cash"}
    for row in rows:
        assert {"kind", "scope", "unit", "size", "used", "reset", "width", "opens_at_first_use",
                "basis", "conversion", "peak", "pace"} <= row.keys()


def test_go_has_three_separate_list_price_dollar_windows(usage, ledger):
    rows = {r["source_id"]: r for r in build(usage, ledger) if r["account"] == "ledger:go"}
    assert set(rows) == {"5h", "weekly", "monthly"}
    assert [rows[w]["size"] for w in ("5h", "weekly", "monthly")] == [40, 100, 200]
    assert [rows[w]["used"] for w in ("5h", "weekly", "monthly")] == pytest.approx([2, 4.7, 4.7])
    assert all(r["unit"] == "usd" and r["basis"] == "estimate" for r in rows.values())
    assert rows["weekly"]["width"] == 604800
    assert rows["weekly"]["reset"] is None


def test_mixed_go_allowances_keep_the_shared_fraction_in_points(usage, ledger):
    ledger["ledger:go"]["limits"]["mimo-v2.6-flash"] = 120
    acc = next(a for a in usage["subscriptions"]["accounts"] if a["provider"] == "ledger")
    acc["provider_data"]["spend_usd"]["monthly"]["mimo-v2.6-flash"] = 1.2
    rows = build(usage, ledger)
    monthly = next(r for r in rows if r["id"] == "ledger:go/monthly")
    assert monthly["unit"] == "points"
    assert monthly["model_limits_usd"]["mimo-v2.6-flash"] == 120
    assert monthly["size"] == 100


def test_kimi_conversion_has_an_explicit_direction(usage, ledger):
    five = next(r for r in build(usage, ledger) if r["id"] == "kimi:main/5h")
    assert five["conversion"]["parent"] == "kimi:main/monthly"
    assert five["conversion"]["ratio"] == 16.3
    assert five["conversion"]["direction"] == "window_points_per_parent_point"


def test_an_unfitted_kimi_conversion_is_watched_only(usage, ledger):
    data = copy.deepcopy(importlib.import_module("allocator_providers").load_provider_data())
    data["conversions"]["kimi"]["five_hour_to_monthly"] = None
    five = next(r for r in build(usage, ledger, provider_data=data) if r["id"] == "kimi:main/5h")
    assert five["conversion"] is None
    assert five["paced_room"] is None


def test_fable_is_its_own_allowance_with_half_week_conversion(usage, ledger):
    fable = next(r for r in build(usage, ledger) if r["id"] == "claude:work/weekly:fable")
    assert fable["kind"] == "model_allowance"
    assert fable["scope"] == "model:Fable"
    assert fable["size"] == 100
    assert fable["conversion"]["ratio"] == 2
    assert fable["conversion"]["parent"] == "claude:work/weekly"


def test_units_are_never_summed_and_input_is_not_mutated(usage, ledger):
    before = copy.deepcopy(usage)
    rows = build(usage, ledger)
    assert {r["unit"] for r in rows} == {"points", "credits", "usd"}
    assert next(r for r in rows if r["id"] == "zai:main/weekly")["size"] == 140000
    assert usage == before


def test_reserve_is_ten_points_across_claude_not_per_login(usage, ledger):
    rows = build(usage, ledger, reserve_weights={"personal": 3, "work": 1}, reserve_account="work")
    weekly = [r for r in rows if r["provider"] == "claude" and r["scope"] == "account"]
    assert sum(r["reserve_per_day"] for r in weekly) == 10
    assert {r["account"]: r["reserve_per_day"] for r in weekly} == {
        "claude:personal": 0, "claude:work": 10, "claude:third": 0}
    assert all(r["reserve_per_day"] == 0 for r in rows if r["kind"] == "model_allowance")


@pytest.mark.parametrize("selected", ["personal", "work", "third"])
def test_overflow_reserve_ignores_last_weeks_spend_and_names_selected_login(usage, ledger, selected):
    rows = build(usage, ledger, reserve_weights={"third": 999}, reserve_account=selected)
    weekly = [r for r in rows if r["provider"] == "claude" and r["scope"] == "account"]
    assert {r["account"]: r["reserve_per_day"] for r in weekly} == {
        f"claude:{label}": 10 if label == selected else 0 for label in ("personal", "work", "third")}
    chosen = next(r for r in weekly if r["reserve_per_day"])
    assert f"claude:{selected}" in chosen["reserve_basis"]


def test_reserve_without_history_uses_new_work_login(usage, ledger):
    weekly = [r for r in build(usage, ledger, reserve_account="third")
              if r["provider"] == "claude" and r["scope"] == "account"]
    assert [r["reserve_per_day"] for r in weekly if r["account"] == "claude:third"] == [10]
    assert sum(r["reserve_per_day"] for r in weekly) == 10


def test_five_hour_is_a_limit_with_used_and_no_paced_room(usage, ledger):
    for row in build(usage, ledger):
        if row["kind"] == "five_hour":
            assert row["paced_room"] is None
            assert module().paced_room(row, NOW + 3600, now=NOW) is None
    assert next(r for r in build(usage, ledger) if r["id"] == "kimi:main/5h")["used"] == 47


def test_zai_opens_at_first_use_and_reset_is_not_invented(usage, ledger):
    row = next(r for r in build(usage, ledger) if r["id"] == "zai:main/5h")
    assert row["opens_at_first_use"] is True
    assert row["reset"] is None
    assert row["width"] == 18000


def test_paced_room_uses_one_editable_aim_and_reserve_before_share(usage, ledger):
    data = copy.deepcopy(importlib.import_module("allocator_providers").load_provider_data())
    data["defaults"]["landing_aim"] = .95
    row = next(r for r in build(usage, ledger, provider_data=data, reserve_account="work")
               if r["id"] == "claude:work/weekly")
    assert row["reserve"] == 30
    assert row["paced_room"] == 45
    assert module().paced_room(row, NOW + DAY, now=NOW) == 15
    data["defaults"]["landing_aim"] = .9
    changed = next(r for r in build(usage, ledger, provider_data=data, reserve_account="work")
                   if r["id"] == row["id"])
    assert changed["paced_room"] == 40


def test_estimated_calls_are_replaced_when_meter_includes_them(usage, ledger):
    acc = next(a for a in usage["subscriptions"]["accounts"] if a["provider"] == "grok")
    acc["observed_at"] = NOW - 100
    estimates = [{"window": "grok:main/weekly", "at": NOW - 50, "amount": 3, "unit": "points"}]
    old = next(r for r in build(usage, ledger, estimated_calls=estimates) if r["id"] == "grok:main/weekly")
    assert old["used"] == 23
    acc.update(observed_at=NOW, status="ok", ok=True, stale=False)
    acc["windows"][0]["used"] = 23
    new = next(r for r in build(usage, ledger, estimated_calls=estimates) if r["id"] == old["id"])
    assert new["used"] == 23


def test_attached_stale_estimate_replaces_instead_of_adding(usage, ledger):
    acc = next(a for a in usage["subscriptions"]["accounts"] if a["provider"] == "grok")
    acc["windows"][0]["pace"] = {"estimated": True, "estimated_percent_used": 23}
    row = next(r for r in build(usage, ledger) if r["account"] == "grok:main")
    assert row["used"] == 23
    assert row["meter_used"] == 20
    assert row["basis"] == "stale"


def test_calls_before_a_reset_never_debit_the_new_period(usage, ledger):
    acc = next(a for a in usage["subscriptions"]["accounts"] if a["id"] == "chatgpt:work")
    acc["observed_at"] = NOW
    acc["windows"][0].update(used=0, resets_at=NOW + 7 * DAY)
    estimates = [{"window": "chatgpt:work/weekly", "at": NOW - 5, "amount": 90, "unit": "points"}]
    row = next(r for r in build(usage, ledger, estimated_calls=estimates) if r["account"] == "chatgpt:work")
    assert row["used"] == 0
    assert module().paced_room(row, NOW + 8 * DAY, now=NOW) == row["paced_room"]


def test_cash_follows_daily_line_and_balance_not_the_landing_aim(usage, ledger):
    rows = [r for r in build(usage, ledger, cash_spend={"openrouter:main": 8})
            if r["provider"] == "openrouter"]
    daily = next(r for r in rows if r["period"] == "daily")
    balance = next(r for r in rows if r["period"] == "lifetime")
    assert daily["size"] == 20 and daily["used"] == 8 and daily["paced_room"] == 12
    assert daily["aim"] == 1
    assert balance["remaining"] == 405
    assert balance["paced_room"] is None


def test_wallets_are_visible_but_never_counted_as_room(usage, ledger):
    rows = build(usage, ledger)
    wallet = next(r for r in rows if r["id"] == "kimi:main/balance:wallet")
    assert wallet["enabled"] is False
    assert wallet["provider_enabled"] is True
    assert wallet["counts_as_room"] is False
    assert wallet["paced_room"] is None


def test_returning_claude_and_chatgpt_five_hour_windows_are_shown(usage, ledger):
    for acc in usage["subscriptions"]["accounts"]:
        if acc["provider"] in {"claude", "chatgpt"}:
            acc["windows"].append(window("5h", kind="rolling_5h", seconds=18000))
    rows = build(usage, ledger)
    assert sum(r["kind"] == "five_hour" for r in rows) == 8


def test_unavailable_values_are_not_turned_into_zero_or_hidden(usage, ledger):
    acc = usage["subscriptions"]["accounts"][0]
    acc.update(ok=False, status="unavailable")
    acc["windows"][0].update(used=None, limit=None)
    rows = build(usage, ledger)
    row = next(r for r in rows if r["id"] == "claude:personal/weekly")
    assert row["used"] is None and row["size"] is None and row["paced_room"] is None


def test_extra_usage_login_has_an_explicit_subscription_ceiling(usage, ledger):
    acc = next(a for a in usage["subscriptions"]["accounts"] if a["id"] == "claude:third")
    acc["balances"] = [{"id": "extra_usage", "kind": "spend_cap", "currency": "usd",
                        "total": 250, "used": 155.72, "remaining": 94.28, "enabled": True}]
    row = next(r for r in build(usage, ledger) if r["id"] == "claude:third/weekly")
    assert row["subscription_ceiling"] == 100
