"""Published token-class prices; GLM credits are exact arithmetic, dollars are proxies."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time
from zoneinfo import ZoneInfo

from allocator_providers import load_provider_data

GLM = {"glm-5.3": (6.9, 1.7, 24.0), "glm-5.3-flash": (2.3, 0.56, 8.0)}
FAST_MULTIPLIER = 2.5  # Subscription-use proxy, not a published token weighting.
KIMI_SOURCE = "https://platform.kimi.ai/docs/pricing/chat; https://www.kimi.ai/resources/kimi-k3-1-pro-pricing"
GO_SOURCE = ("https://opencode.ai/docs/console/go/ (off-peak; double during DeepSeek's peak, 01:00-04:00 and "
             "06:00-10:00 UTC on weekdays, applied per call by price_calls)")
FABLE_52_SOURCE = "https://platform.claude.com/docs/en/models/fable-5-2/overview (cache write: the 5-minute rate)"
CLAUDE_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing (reviewed 2026-11-17; base context and 5-minute cache write)"
OPENROUTER_DS41_SOURCE = "https://openrouter.ai/api/v1/models (reviewed 2026-11-17; exact -1017 listing, not the routed invoice)"
# Published USD per million tokens for a (provider, model) the models.dev catalog lacks or prices wrongly for the
# plan; a row here wins over the catalog. A new subscription's rows go here (docs/subscription-providers.md, step 5).
LIST_PRICES = {
    ("kimi-code-plan-global", "k3.1-pro"): ({"input": 2, "cache_read": 0.2, "cache_write": 2, "output": 10}, KIMI_SOURCE),
    ("kimi-code-plan-global", "k3.1-pro-highspeed"): (
        {"input": 4, "cache_read": 0.2, "cache_write": 4, "output": 20}, KIMI_SOURCE),
    ("opencode-go", "deepseek-v4.1-flash"): ({"input": 0.15, "cache_read": 0.003, "cache_write": 0.15, "output": 0.6}, GO_SOURCE),
    ("opencode-go", "deepseek-v4-pro"): ({"input": 0.66, "cache_read": 0.022, "cache_write": 0.66, "output": 1.98}, GO_SOURCE),
    ("openrouter", "deepseek/deepseek-v4.1-flash-1017"): (
        {"input": 0.036, "cache_read": 0.010, "cache_write": 0.036, "output": 0.50}, OPENROUTER_DS41_SOURCE),
    ("anthropic", "claude-haiku-5-5"): (
        {"input": 0.10, "cache_read": 0.01, "cache_write": 0.125, "output": 0.50}, CLAUDE_SOURCE),
    ("anthropic", "claude-sonnet-5-5"): (
        {"input": 2, "cache_read": 0.10, "cache_write": 2.5, "output": 10}, CLAUDE_SOURCE),
    # Not in the catalog yet; without this row its "-2" reads as a date suffix and it would be priced as Fable 5.
    ("anthropic", "claude-fable-5-2"): (
        {"input": 8, "cache_read": 0.2, "cache_write": 10, "output": 40}, FABLE_52_SOURCE),
}


# The peak clocks, read from the one provider data file (config/allocator-providers.json, through
# allocator_providers): the hours each pool bills double. `windows` are (start_hour, end_hour) pairs in the clock's
# own zone, weekdays only, the same schedule `price_calls` applies per call. `peak_clock` turns a pool's row into the
# reading-level `peak` object (usage_db_quota.peak_for_reading maps pools to rows).
_PROVIDERS = load_provider_data()
PEAK_CLOCKS = {
    provider: {"tz": timezone.utc if clock["tz"] == "UTC" else ZoneInfo(clock["tz"]),
               "windows": tuple(tuple(pair) for pair in clock["windows"]),
               "multiplier": clock["multiplier"], "label": clock["label"], "days": tuple(clock["days"])}
    for provider, clock in _PROVIDERS["peak_clocks"].items()
}
# OpenCode Go's DeepSeek models cost double their stored (off-peak) price in DeepSeek's peak hours.
GO_PEAK_MODELS = frozenset(_PROVIDERS["go_peak_models"])


def _clock_local(clock, stamp):
    return datetime.fromtimestamp(stamp, clock["tz"])


def _hour_in(local, windows):
    return any(start <= local.hour < end for start, end in windows)


def is_peak(stamp):
    local = _clock_local(PEAK_CLOCKS["zai"], stamp)
    return int(local.weekday() in PEAK_CLOCKS["zai"]["days"] and _hour_in(local, PEAK_CLOCKS["zai"]["windows"]))


def is_go_peak(stamp):
    """DeepSeek's peak on OpenCode Go, from the provider data's OpenCode Go clock (weekdays, its own hours)."""
    utc = _clock_local(PEAK_CLOCKS["opencode-go"], stamp)
    return utc.weekday() in PEAK_CLOCKS["opencode-go"]["days"] and _hour_in(utc, PEAK_CLOCKS["opencode-go"]["windows"])


# @beacon[
#   id=usage-db-prices@peak_clock,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Projects the provider data's peak days hours timezone and multiplier into the current or next peak window with its next edges; the same data drives per-call pricing.,
# ]
def peak_clock(provider, now=None):
    """The pool's peak schedule around `now`: in-peak flag plus the current-or-next window's bounds, or None."""
    clock = PEAK_CLOCKS.get(provider)
    if clock is None:
        return None
    stamp = time.time() if now is None else now
    local = _clock_local(clock, stamp)
    windows = clock["windows"]

    def weekday(day):
        return (local + timedelta(days=day)).weekday() in clock["days"]

    def at(day, hour):
        return (local + timedelta(days=day)).replace(hour=hour, minute=0, second=0, microsecond=0)

    current = next(((start, end) for start, end in windows
                    if weekday(0) and start <= local.hour < end), None)
    if current is not None:
        following = next((at(day, start) for day in range(0, 15) for start, _ in windows
                          if weekday(day) and at(day, start) >= at(0, current[1])), None)
        if following is None:
            return None
        return {"now": True, "next_start": following.timestamp(), "next_end": at(0, current[1]).timestamp(),
                "multiplier": clock["multiplier"]}
    upcoming = next(((at(day, start), at(day, end)) for day in range(0, 15) for start, end in windows
                     if weekday(day) and at(day, start).timestamp() > stamp), None)
    if upcoming is None:
        return None
    return {"now": False, "next_start": upcoming[0].timestamp(), "next_end": upcoming[1].timestamp(),
            "multiplier": clock["multiplier"]}


def glm_cost(row, model="glm-5.3-flash", peak=True):
    rates = GLM[model]
    return ((row.get("input_uncached") or 0) * rates[0] +
            ((row.get("cache_read") or 0) + (row.get("cache_write") or 0)) * rates[1] +
            ((row.get("output") or 0) + (row.get("reasoning") or 0)) * rates[2]) / 10000 * (
                1 if peak else 1 / PEAK_CLOCKS["zai"]["multiplier"])


# @beacon[
#   id=usage-db-prices@seed_prices,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Stores sourced GLM peak rates and off-peak rates using the provider data's multiplier plus public API list prices with LIST_PRICES winning over the catalog; never fabricates a zero-dollar subscription price.,
# ]
def seed_prices(db, catalog=None):
    catalog = catalog or Path.home() / ".cache/opencode/models.json"
    try:
        models = json.loads(catalog.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        models = {}
    now = time.time()
    def add(provider, model, token, period, minimum, unit, per, rate, source):
        if rate is not None:
            db.execute("INSERT INTO prices VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(provider,model,token_class,period,context_min) DO UPDATE SET rate=excluded.rate,source=excluded.source,observed_at=excluded.observed_at",
                       (provider, model, token, period, minimum, unit, per, rate, source, now))
    for model, (fresh, read, out) in GLM.items():
        for period, multiplier in (("peak", 1), ("off-peak", 1 / PEAK_CLOCKS["zai"]["multiplier"])):
            for token, rate in (("input_uncached", fresh), ("cache_read", read), ("cache_write", read), ("output", out), ("reasoning", out)):
                add("zai-coding-plan", model, token, period, 0, "credits", 10000, rate * multiplier,
                    "https://docs.z.ai/devpack/overview; [ap:JJS65Y]. Cache-write price is a cached-input proxy; observed writes are zero.")
    for provider, model in db.execute("SELECT DISTINCT provider,model FROM calls WHERE provider IS NOT NULL AND model IS NOT NULL"):
        base = model.removesuffix("-fast")
        catalog_models = models.get(provider, {}).get("models", {})
        cost = catalog_models.get(base, {}).get("cost") or {}
        source = "https://models.dev/api.json via local OpenCode catalog"
        if not cost and base.rsplit("-", 1)[-1].isdigit():
            family = base.rsplit("-", 1)[0]
            cost = catalog_models.get(family, {}).get("cost") or {}
            if cost:
                source += "; dated model uses its undated family as a proxy"
        if (provider, model) in LIST_PRICES:
            cost, source = dict(LIST_PRICES[(provider, model)][0]), LIST_PRICES[(provider, model)][1]
        # Native Claude transcripts sometimes use a dated model suffix.
        if provider == "anthropic" and not cost:
            for name, item in models.get("anthropic", {}).get("models", {}).items():
                if base.startswith(name):
                    cost = item.get("cost") or {}
                    break
        if not cost or not any(cost.get(k) for k in ("input", "output", "cache_read")):
            continue
        mapping = {"input_uncached": "input", "cache_read": "cache_read", "cache_write": "cache_write", "output": "output", "reasoning": "output"}
        for token, key in mapping.items():
            add(provider, model, token, "standard", 0, "USD", 1000000, cost.get(key), source)
        for tier in cost.get("tiers", []):
            minimum = (tier.get("tier") or {}).get("size")
            if minimum:
                for token, key in mapping.items():
                    add(provider, model, token, "standard", minimum, "USD", 1000000, tier.get(key), source)


# @beacon[
#   id=usage-db-prices@price_calls,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Prices actual GLM credits and Go list dollars at call time using the provider data's peak days hours and billing multipliers; retains the explicit GPT priority proxy and public no-long-context API prices.,
# ]
def price_calls(db):
    db.create_function("usage_peak", 1, is_peak, deterministic=True)
    db.execute("UPDATE calls SET peak=usage_peak(timestamp)")
    for model, (fresh, read, out) in GLM.items():
        expression = "(input_uncached*? + (cache_read+cache_write)*? + (output+coalesce(reasoning,0))*?)/10000.0"
        db.execute(f"UPDATE calls SET glm_peak_credits={expression}, glm_offpeak_credits=({expression})/? WHERE provider='zai-coding-plan' AND model=? AND usage_known=1",
                   (fresh, read, out, fresh, read, out, PEAK_CLOCKS["zai"]["multiplier"], model))
    db.execute("UPDATE calls SET glm_credits=CASE WHEN peak=1 THEN glm_peak_credits ELSE glm_offpeak_credits END WHERE provider='zai-coding-plan'")
    rates = {}
    for p in db.execute("SELECT * FROM prices WHERE unit='USD' AND context_min=0"):
        rates.setdefault((p["provider"], p["model"]), {})[p["token_class"]] = p["rate"] / p["per_tokens"]
    updates = []
    for row in db.execute("SELECT * FROM calls WHERE usage_known=1"):
        price = rates.get((row["provider"], row["model"]))
        if not price:
            continue
        values = dict(row)
        if any(values.get(k) and k not in price for k in ("input_uncached", "cache_read", "cache_write", "output", "reasoning")):
            continue
        total = sum((values.get(k) or 0) * rate for k, rate in price.items())
        if row["provider"] == "openai" and row["service_tier"] == "priority":
            total *= FAST_MULTIPLIER
        if row["provider"] == "opencode-go" and row["model"] in GO_PEAK_MODELS and is_go_peak(row["timestamp"]):
            total *= PEAK_CLOCKS["opencode-go"]["multiplier"]
        updates.append((total, row["id"]))
    db.executemany("UPDATE calls SET api_proxy_usd=? WHERE id=?", updates)
