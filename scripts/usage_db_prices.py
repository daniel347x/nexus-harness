"""Published token-class prices and direct read of OpenCode's declared v2 model catalog.

GLM credits are exact arithmetic; dollars are proxies.
No snapshot TTL, no process memo, no file-time cache, no per-call timeout, and no silent fallback.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
import time
import urllib.request
from zoneinfo import ZoneInfo

from allocator_providers import load_provider_data

GLM = {"glm-5.3": (6.9, 1.7, 24.0), "glm-5.3-flash": (2.3, 0.56, 8.0)}
FAST_MULTIPLIER = 2.5  # Subscription-use proxy, not a published token weighting.
GPT62_FAST_MULTIPLIER = 2.0  # Published API Fast price, not a measured subscription-point multiplier.
GPT62_SOURCE = (
    "https://developers.openai.com/api/docs/pricing; "
    "https://developers.openai.com/api/docs/models/gpt-6.2-sol; "
    "https://developers.openai.com/api/docs/models/gpt-6.2-astra "
    "(reviewed 2026-11-19; Standard, 30-minute cache write; above 272K input all input/cache "
    "rates double and output is 1.5 times; Fast API is 2 times, subscription points unmeasured)"
)
GPT62_PRICES = {
    "gpt-6.2-sol": {"input": 2.0, "cache_read": 0.10, "cache_write": 2.5, "output": 10.0},
    "gpt-6.2-astra": {"input": 8.0, "cache_read": 0.40, "cache_write": 10.0, "output": 40.0},
}
KIMI_SOURCE = "https://platform.kimi.ai/docs/pricing/chat; https://www.kimi.ai/resources/kimi-k3-1-pro-pricing"
GO_SOURCE = (
    "https://opencode.ai/docs/console/go/ (off-peak; double during DeepSeek's peak, 01:00-04:00 and "
    "06:00-10:00 UTC on weekdays, applied per call by price_calls)"
)
FABLE_52_SOURCE = "https://platform.claude.com/docs/en/models/fable-5-2/overview (cache write: the 5-minute rate)"
CLAUDE_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing (reviewed 2026-11-17; base context and 5-minute cache write)"
OPENROUTER_DS41_SOURCE = "https://openrouter.ai/api/v1/models (reviewed 2026-11-17; exact -1017 listing, not the routed invoice)"
OPENROUTER_DS41_1214_SOURCE = "https://openrouter.ai/api/v1/models (reviewed 2026-12-16; exact -1214 listing, not the routed invoice)"
OLLAMA_SOURCE = (
    "https://ollama.com/pricing (reviewed 2026-11-18; stored at the full peak rate, double weekdays "
    "12:00-18:00 UTC, so off-peak estimates err high; no cache-write price published, charged at the "
    "input rate)"
)
CMDCODE_SOURCE = (
    "https://commandcode.ai/models/deepseek-v4-1-flash (reviewed 2026-11-18; stored at the full peak "
    "rate, input, cache read and output doubling weekdays 01:00-04:00 and 06:00-10:00 UTC, so off-peak "
    "estimates err high)"
)
CMDCODE_FAST_SOURCE = (
    "https://commandcode.ai/models/deepseek-v4-1-flash (reviewed 2026-11-18; stored at the full "
    "peak rate, input and output doubling weekdays 01:00-04:00 and 06:00-10:00 UTC, so off-peak "
    "estimates err high; cache read retained at the documented 0.016, separate peak rate unknown)"
)
OPENDESIGN_SOURCE = (
    "https://go.open-design.ai/models/deepseek-v4-1-flash/ $0.30/$0.006/$1.20 all day, times the 0.5 "
    "Coding Plan multiplier (https://open-design.ai/model-credits/): the rate its credits drain at "
    "(reviewed 2026-11-18)"
)
FLASH_FULL = {"input": 0.30, "cache_read": 0.006, "cache_write": 0.30, "output": 1.20}
LIST_PRICES = {
    ("antigravity", "gemini-4-neon"): (
        {"input": 3, "cache_read": 0.15, "cache_write": 3, "output": 15},
        "https://ai.google.dev/gemini-api/docs/pricing; API-value proxy, not subscription quota or a bill",
    ),
    ("kimi-code-plan-global", "k3.1-pro"): ({"input": 2, "cache_read": 0.2, "cache_write": 2, "output": 10}, KIMI_SOURCE),
    ("kimi-code-plan-global", "k3.1-pro-highspeed"): (
        {"input": 4, "cache_read": 0.2, "cache_write": 4, "output": 20}, KIMI_SOURCE
    ),
    ("opencode-go", "deepseek-v4.1-flash"): ({"input": 0.15, "cache_read": 0.003, "cache_write": 0.15, "output": 0.6}, GO_SOURCE),
    ("opencode-go", "deepseek-v4-pro"): ({"input": 0.66, "cache_read": 0.022, "cache_write": 0.66, "output": 1.98}, GO_SOURCE),
    ("ollama-cloud", "deepseek-v4.1-flash"): (dict(FLASH_FULL), OLLAMA_SOURCE),
    ("ollama-cloud", "deepseek-v4.1-flash:1017"): (dict(FLASH_FULL), OLLAMA_SOURCE),
    ("ollama-cloud", "deepseek-v4.1-flash:1214"): (dict(FLASH_FULL), OLLAMA_SOURCE),
    ("commandcode", "deepseek/deepseek-v4.1-flash"): (dict(FLASH_FULL), CMDCODE_SOURCE),
    ("commandcode", "deepseek/deepseek-v4.1-flash-fast"): (
        {"input": 0.32, "cache_read": 0.016, "cache_write": 0.32, "output": 1.16}, CMDCODE_FAST_SOURCE
    ),
    ("opendesign", "deepseek-v4.1-flash"): (
        {"input": 0.15, "cache_read": 0.003, "cache_write": 0.15, "output": 0.60}, OPENDESIGN_SOURCE
    ),
    ("opendesign", "deepseek-v4.1-flash-1214"): (
        {"input": 0.15, "cache_read": 0.003, "cache_write": 0.15, "output": 0.60}, OPENDESIGN_SOURCE
    ),
    ("openrouter", "deepseek/deepseek-v4.1-flash-1214"): (
        {"input": 0.036, "cache_read": 0.010, "cache_write": 0.036, "output": 0.50}, OPENROUTER_DS41_1214_SOURCE
    ),
    ("openrouter", "deepseek/deepseek-v4.1-flash-1017"): (
        {"input": 0.036, "cache_read": 0.010, "cache_write": 0.036, "output": 0.50}, OPENROUTER_DS41_SOURCE
    ),
    ("anthropic", "claude-haiku-5-5"): (
        {"input": 0.10, "cache_read": 0.01, "cache_write": 0.125, "output": 0.50}, CLAUDE_SOURCE
    ),
    ("anthropic", "claude-sonnet-5-5"): (
        {"input": 2, "cache_read": 0.10, "cache_write": 2.5, "output": 10}, CLAUDE_SOURCE
    ),
    ("anthropic", "claude-fable-5-2"): (
        {"input": 8, "cache_read": 0.2, "cache_write": 10, "output": 40}, FABLE_52_SOURCE
    ),
}
for _model, _short in GPT62_PRICES.items():
    _cost = {
        **_short,
        "tiers": [
            {
                "tier": {"type": "context", "size": 272000},
                **{key: value * (1.5 if key == "output" else 2) for key, value in _short.items()},
            }
        ],
    }
    LIST_PRICES[("openai", _model)] = (_cost, GPT62_SOURCE)
    LIST_PRICES[("openrouter", "openai/" + _model)] = (_cost, GPT62_SOURCE)
    if _model.endswith("-sol"):
        LIST_PRICES[("openai", _model + "-fast")] = (
            {**_cost, "priority_multiplier": GPT62_FAST_MULTIPLIER},
            GPT62_SOURCE,
        )

_PROVIDERS = load_provider_data()
PEAK_CLOCKS = {
    provider: {
        "tz": timezone.utc if clock["tz"] == "UTC" else ZoneInfo(clock["tz"]),
        "windows": tuple(tuple(pair) for pair in clock["windows"]),
        "multiplier": clock["multiplier"],
        "label": clock["label"],
        "days": tuple(clock["days"]),
    }
    for provider, clock in _PROVIDERS["peak_clocks"].items()
}
GO_PEAK_MODELS = frozenset(_PROVIDERS["go_peak_models"])

CATALOG_URL = "https://models.opencode.ai/experimental/v2.0/api.json"


class CatalogLoadError(RuntimeError):
    """Raised loudly when the declared OpenCode v2 model catalog cannot be read or decoded."""

    code = "catalog_load_failed"


class Catalog(dict):
    """A provider -> models catalog with its declared source."""

    def __init__(self, data: dict | None = None, *, source: str = ""):
        super().__init__(data or {})
        self.source = source
        self.degraded = False


def _flat_cost(cost) -> dict:
    """One model's cost in the flat shape callers read: v1's keys or v2's cost.text."""
    if not isinstance(cost, dict):
        return {}
    text = cost.get("text")
    if not isinstance(text, dict):
        return dict(cost)
    fresh, output = text.get("input") or {}, text.get("output") or {}
    cache = fresh.get("cache") or {}
    flat = {
        "input": fresh.get("price"),
        "cache_read": cache.get("read"),
        "cache_write": cache.get("write", fresh.get("price")),
        "output": output.get("price"),
    }
    return {key: value for key, value in flat.items() if value is not None}


def _provider_endpoint(models: dict) -> tuple[str | None, str | None]:
    """Modal chat-completions package and endpoint across a v2 provider's models."""
    for kinds in (("chat-completions",), ("chat-completions", "messages", "responses")):
        counts = Counter()
        for item in models.values():
            apis = item.get("api") if isinstance(item.get("api"), dict) else {}
            for kind in kinds:
                block = apis.get(kind)
                if isinstance(block, dict) and block.get("base_url"):
                    counts[(block["base_url"], (block.get("sdk") or {}).get("aisdk"))] += 1
                    break
        if counts:
            url, package = counts.most_common(1)[0][0]
            return url, package
    return None, None


def normalize_catalog(raw) -> dict:
    """Project a v1 or v2 catalog payload onto the flat shape callers read."""
    if isinstance(raw, dict) and isinstance(raw.get("catalog"), dict):
        raw = raw["catalog"]
    if not isinstance(raw, dict):
        return {}
    catalog: dict = {}
    for provider, entry in raw.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("models"), dict):
            continue
        npm, api, models = entry.get("npm"), entry.get("api"), {}
        for model, item in entry["models"].items():
            if not isinstance(item, dict):
                continue
            models[model] = {**item, "cost": _flat_cost(item.get("cost"))}
        derived = entry.get("api_derived")
        if derived is None:
            if npm is None and api is None:
                api, npm = _provider_endpoint(models)
                derived = bool(api or npm)
            else:
                derived = False
        catalog[provider] = {**entry, "npm": npm, "api": api, "api_derived": bool(derived), "models": models}
    return catalog


def _fetch_catalog(url: str):
    """Fetch the live declared v2 model catalog directly with zero client-side timeout."""
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "User-Agent": "opencode-companion-catalog/1.0",
        },
    )
    with urllib.request.urlopen(request) as response:
        body = response.read()
        if (response.headers.get("Content-Encoding") or "").lower() == "gzip":
            body = gzip.decompress(body)
    return json.loads(body.decode("utf-8"))


# @beacon[
#   id=usage-db-prices@load_catalog,
#   slice_labels=opc-basic,opc-usage-store,opc-provider-billing,
#   kind=ast,
#   comment=Reads OpenCode's declared v2 model catalog (or explicit file path) once directly with zero snapshot cache, process memo, file-time check, timeout, or fallback; fails loudly with CatalogLoadError.,
# ]
def load_catalog(path=None, *, url: str | None = None, fetcher=None) -> Catalog:
    """Read the declared model catalog once directly; raise CatalogLoadError on any read or decode failure."""
    if path is not None:
        target = Path(path)
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise CatalogLoadError(f"catalog_load_failed: {target}: {type(exc).__name__}: {exc}") from exc
        catalog = normalize_catalog(payload)
        if not catalog:
            raise CatalogLoadError(f"catalog_load_failed: {target}: catalog carried no providers")
        return Catalog(catalog, source=str(target))

    target_url = url or CATALOG_URL
    fetch = _fetch_catalog if fetcher is None else fetcher
    try:
        payload = fetch(target_url)
    except CatalogLoadError:
        raise
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise CatalogLoadError(f"catalog_load_failed: {target_url}: {type(exc).__name__}: {exc}") from exc
    catalog = normalize_catalog(payload)
    if not catalog:
        raise CatalogLoadError(f"catalog_load_failed: {target_url}: catalog carried no providers")
    return Catalog(catalog, source=f"OpenCode v2 catalog {target_url}")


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
#   slice_labels=opc-basic,opc-usage-store,opc-provider-billing,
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

    current = next(((start, end) for start, end in windows if weekday(0) and start <= local.hour < end), None)
    if current is not None:
        following = next(
            (at(day, start) for day in range(0, 15) for start, _ in windows if weekday(day) and at(day, start) >= at(0, current[1])),
            None,
        )
        if following is None:
            return None
        return {
            "now": True,
            "next_start": following.timestamp(),
            "next_end": at(0, current[1]).timestamp(),
            "multiplier": clock["multiplier"],
        }
    upcoming = next(
        (
            (at(day, start), at(day, end))
            for day in range(0, 15)
            for start, end in windows
            if weekday(day) and at(day, start).timestamp() > stamp
        ),
        None,
    )
    if upcoming is None:
        return None
    return {
        "now": False,
        "next_start": upcoming[0].timestamp(),
        "next_end": upcoming[1].timestamp(),
        "multiplier": clock["multiplier"],
    }


def glm_cost(row, model="glm-5.3-flash", peak=True):
    rates = GLM[model]
    return (
        (row.get("input_uncached") or 0) * rates[0]
        + ((row.get("cache_read") or 0) + (row.get("cache_write") or 0)) * rates[1]
        + ((row.get("output") or 0) + (row.get("reasoning") or 0)) * rates[2]
    ) / 10000 * (1 if peak else 1 / PEAK_CLOCKS["zai"]["multiplier"])


# @beacon[
#   id=usage-db-prices@gpt62_cost,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=One GPT-6.2 API-price calculation for the ledger and allocator priors including cached input long context and priority; returns no price for another provider or model and claims no subscription weighting.,
# ]
def gpt62_cost(provider, model, tokens, *, priority=False):
    """Published API-equivalent dollars for these tokens; None outside the two GPT-6.2 routes."""
    if provider not in ("openai", "openrouter"):
        return None
    from allocator_providers import model_service_tier, strip_model_variant

    base, _ = strip_model_variant(str(model).removeprefix("openai/"))
    rates = GPT62_PRICES.get(base)
    if rates is None:
        return None
    long = sum(tokens.get(k) or 0 for k in ("input_uncached", "cache_read", "cache_write")) > 272000
    total = sum(
        (tokens.get(token) or 0) * rates[key] * ((1.5 if key == "output" else 2) if long else 1)
        for token, key in (
            ("input_uncached", "input"),
            ("cache_read", "cache_read"),
            ("cache_write", "cache_write"),
            ("output", "output"),
            ("reasoning", "output"),
        )
    )
    if provider == "openai" and model_service_tier(model, service_tier="priority" if priority else None) == "priority":
        total *= GPT62_FAST_MULTIPLIER
    return total / 1e6


# @beacon[
#   id=usage-db-prices@seed_prices,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Stores sourced GLM and public API prices from the caller-provided or freshly loaded declared catalog with explicit LIST_PRICES overrides winning; raises CatalogLoadError loudly when catalog load fails.,
# ]
def seed_prices(db, catalog=None, *, fetcher=None):
    """Seed published rates from the declared catalog and explicit LIST_PRICES overrides."""
    models = catalog if isinstance(catalog, dict) else load_catalog(catalog, fetcher=fetcher)
    now = time.time()

    def add(provider, model, token, period, minimum, unit, per, rate, source):
        if isinstance(rate, dict):
            numbers = [value for value in rate.values() if isinstance(value, (int, float))]
            rate = min(numbers) if numbers else None
        if rate is not None:
            db.execute(
                "INSERT INTO prices VALUES (?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(provider,model,token_class,period,context_min) DO UPDATE SET "
                "rate=excluded.rate,source=excluded.source,observed_at=excluded.observed_at",
                (provider, model, token, period, minimum, unit, per, rate, source, now),
            )

    for model, (fresh, read, out) in GLM.items():
        for period, multiplier in (("peak", 1), ("off-peak", 1 / PEAK_CLOCKS["zai"]["multiplier"])):
            for token, rate in (
                ("input_uncached", fresh),
                ("cache_read", read),
                ("cache_write", read),
                ("output", out),
                ("reasoning", out),
            ):
                add(
                    "zai-coding-plan",
                    model,
                    token,
                    period,
                    0,
                    "credits",
                    10000,
                    rate * multiplier,
                    "https://docs.z.ai/devpack/overview; [ap:JJS65Y]. Cache-write price is a cached-input proxy; observed writes are zero.",
                )
    from allocator_providers import resolve_catalog_cost

    for provider, model in db.execute(
        "SELECT DISTINCT provider,model FROM calls WHERE provider IS NOT NULL AND model IS NOT NULL"
    ):
        cost, proxy_note = resolve_catalog_cost(provider, model, models)
        source = "OpenCode model catalog · " + (getattr(models, "source", "") or CATALOG_URL)
        if proxy_note:
            source += proxy_note
        if (provider, model) in LIST_PRICES:
            cost, source = dict(LIST_PRICES[(provider, model)][0]), LIST_PRICES[(provider, model)][1]
        if not cost or not any(cost.get(k) for k in ("input", "output", "cache_read")):
            continue
        mapping = {
            "input_uncached": "input",
            "cache_read": "cache_read",
            "cache_write": "cache_write",
            "output": "output",
            "reasoning": "output",
        }
        for token, key in mapping.items():
            add(provider, model, token, "standard", 0, "USD", 1000000, cost.get(key), source)
        for tier in cost.get("tiers", []):
            minimum = (tier.get("tier") or {}).get("size")
            if minimum:
                for token, key in mapping.items():
                    add(provider, model, token, "standard", minimum, "USD", 1000000, tier.get(key), source)


# @beacon[
#   id=usage-db-prices@price_calls,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Prices GLM and Go by their native clocks and GPT-6.2 at published API rates including long-context cache reads and Fast at two times; unpriced calls keep NULL api_proxy_usd.,
# ]
def price_calls(db):
    db.create_function("usage_peak", 1, is_peak, deterministic=True)
    db.execute("UPDATE calls SET peak=usage_peak(timestamp)")
    for model, (fresh, read, out) in GLM.items():
        expression = "(input_uncached*? + (cache_read+cache_write)*? + (output+coalesce(reasoning,0))*?)/10000.0"
        db.execute(
            f"UPDATE calls SET glm_peak_credits={expression}, glm_offpeak_credits=({expression})/? "
            "WHERE provider='zai-coding-plan' AND model=? AND usage_known=1",
            (fresh, read, out, fresh, read, out, PEAK_CLOCKS["zai"]["multiplier"], model),
        )
    db.execute(
        "UPDATE calls SET glm_credits=CASE WHEN peak=1 THEN glm_peak_credits ELSE glm_offpeak_credits END "
        "WHERE provider='zai-coding-plan'"
    )
    rates = {}
    for p in db.execute("SELECT * FROM prices WHERE unit='USD' AND context_min=0"):
        rates.setdefault((p["provider"], p["model"]), {})[p["token_class"]] = p["rate"] / p["per_tokens"]
    updates = []
    for row in db.execute("SELECT * FROM calls WHERE usage_known=1"):
        values = dict(row)
        published = gpt62_cost(row["provider"], row["model"], values, priority=row["service_tier"] == "priority")
        if published is not None:
            updates.append((published, row["id"]))
            continue
        price = rates.get((row["provider"], row["model"]))
        if not price:
            continue
        if any(
            values.get(k) and k not in price
            for k in ("input_uncached", "cache_read", "cache_write", "output", "reasoning")
        ):
            continue
        total = sum((values.get(k) or 0) * rate for k, rate in price.items())
        if row["provider"] == "openai" and row["service_tier"] == "priority":
            total *= FAST_MULTIPLIER
        if row["provider"] == "opencode-go" and row["model"] in GO_PEAK_MODELS and is_go_peak(row["timestamp"]):
            total *= PEAK_CLOCKS["opencode-go"]["multiplier"]
        updates.append((total, row["id"]))
    db.executemany("UPDATE calls SET api_proxy_usd=? WHERE id=?", updates)
